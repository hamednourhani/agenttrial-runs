from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any, Sequence

from .clock import BusinessClock, expires_at_from_ttl, resolve_as_of_date
from .contract import (
    ERROR_CONFLICT,
    ERROR_INSUFFICIENT_STOCK,
    ERROR_NOT_FOUND,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .dates import is_expired_on, optional_iso_date, require_iso_date
from .fx import CurrencyService
from .ledger import (
    EXTERNAL_VENDOR,
    LOSS_EXPIRED,
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import MasterData
from .order_rules import OrderRules
from .reconciliation import FreezeRegistry
from .regions import RegionPolicy, allow_cross_region
from .replenishment import PoLine, ReplenishmentService, supplier_charges
from .sku_lifecycle import SkuLifecycleRegistry
from .uom import require_unit
from .validation import (
    optional_non_negative_int,
    optional_positive_int,
    optional_text,
    require_positive_int,
    require_text,
)


LOT_STATUS_ACTIVE = "ACTIVE"
LOT_STATUS_RECALLED = "RECALLED"


@dataclass(frozen=True)
class StoreHolding:
    """A quantity of one lot sitting on hand at a store."""

    store_id: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "quantity_each": self.quantity_each}


@dataclass(frozen=True)
class Lot:
    """One batch of a SKU, tracked across its whole DC-to-store lifecycle."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int
    status: str = LOT_STATUS_ACTIVE
    in_transit_each: int = 0
    quarantined_each: int = 0
    # In-transit units captured by a recall; they still land at the store.
    flagged_in_transit_each: int = 0
    # Stores holding this lot, kept sorted by `store_id` and always positive.
    store_holdings: tuple[StoreHolding, ...] = ()

    @property
    def is_recalled(self) -> bool:
        return self.status == LOT_STATUS_RECALLED

    @property
    def store_on_hand_each(self) -> int:
        """Units of this lot on hand across every store."""
        return sum(holding.quantity_each for holding in self.store_holdings)

    def is_expired_on(self, as_of_date: str) -> bool:
        return is_expired_on(self.expiry_date, as_of_date)

    def is_eligible_on(self, as_of_date: str) -> bool:
        """A lot is reservable on `as_of_date` iff it is not yet expired."""
        return not self.is_expired_on(as_of_date)

    def store_breakdown(self) -> list[dict[str, Any]]:
        """Per-store on-hand quantities, sorted by `store_id`, positives only."""
        return [
            holding.to_dict()
            for holding in self.store_holdings
            if holding.quantity_each > 0
        ]

    def to_dict(self) -> dict[str, Any]:
        """The legacy `receive_lot` payload (recall state lives in `trace_dict`)."""
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "expired_each": self.expired_each,
        }

    def trace_dict(self) -> dict[str, Any]:
        """The `get_lot_trace` payload: the lot's whole location breakdown."""
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "status": self.status,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "in_transit_each": self.in_transit_each,
            "store_on_hand_each": self.store_on_hand_each,
            "quarantined_each": self.quarantined_each,
            "expired_each": self.expired_each,
            "store_breakdown": self.store_breakdown(),
        }

    def summary(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
        }


@dataclass(frozen=True)
class LotAllocation:
    """The quantity taken from one lot to satisfy a reservation."""

    lot_id: str
    expiry_date: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "quantity_each": self.quantity_each,
        }


def allocate_fefo(lots: Sequence[Lot], requested_each: int) -> list[LotAllocation]:
    """Consume `lots` (already in FEFO order) up to `requested_each` whole EACH units."""
    allocations: list[LotAllocation] = []
    remaining = requested_each
    for lot in lots:
        if remaining <= 0:
            break
        take = min(lot.available_each, remaining)
        if take <= 0:
            continue
        allocations.append(
            LotAllocation(lot_id=lot.lot_id, expiry_date=lot.expiry_date, quantity_each=take)
        )
        remaining -= take
    return allocations


def _totals_by_lot(allocations: Sequence[LotAllocation]) -> dict[str, int]:
    """Aggregate lot allocations per lot id (one PO may reference a lot twice)."""
    totals: dict[str, int] = {}
    for allocation in allocations:
        totals[allocation.lot_id] = (
            totals.get(allocation.lot_id, 0) + allocation.quantity_each
        )
    return totals


class LotRegistry:
    """Lot-level expiry state for DC inventory, keyed by globally unique `lot_id`."""

    def __init__(self) -> None:
        self._lots: dict[str, Lot] = {}
        # Lot allocations of FEFO POs that still hold the units reserved.
        self._po_allocations: dict[str, tuple[LotAllocation, ...]] = {}
        # Lot allocations of dispatched FEFO POs whose units are in transit.
        self._shipped_allocations: dict[str, tuple[LotAllocation, ...]] = {}

    def reject_existing(self, lot_id: str) -> None:
        if lot_id in self._lots:
            raise DomainError(ERROR_CONFLICT, f"Lot '{lot_id}' already exists.")

    def add(self, lot: Lot) -> Lot:
        self.reject_existing(lot.lot_id)
        self._lots[lot.lot_id] = lot
        return lot

    def require_lot(self, lot_id: str) -> Lot:
        """Return lot `lot_id`, rejecting unknown ids as `NOT_FOUND`."""
        return self._require(lot_id)

    def all_lots(self) -> tuple[Lot, ...]:
        """Every tracked lot, ordered by `lot_id`."""
        return tuple(sorted(self._lots.values(), key=lambda lot: lot.lot_id))

    def lots_at(self, dc_id: str, sku_id: str) -> tuple[Lot, ...]:
        """Every lot tracked at `(dc_id, sku_id)`."""
        return tuple(
            lot
            for lot in self._lots.values()
            if lot.dc_id == dc_id and lot.sku_id == sku_id
        )

    def available_lots(
        self, dc_id: str, sku_id: str, as_of_date: str | None = None
    ) -> tuple[Lot, ...]:
        """Lots with stock on hand, in FEFO order (`expiry_date`, then `lot_id`).

        When `as_of_date` is given, lots already expired on that date are omitted.
        Recalled lots are never allocatable, so they are never listed.
        """
        return tuple(
            sorted(
                (
                    lot
                    for lot in self.lots_at(dc_id, sku_id)
                    if lot.available_each > 0
                    and not lot.is_recalled
                    and (as_of_date is None or lot.is_eligible_on(as_of_date))
                ),
                key=lambda lot: (lot.expiry_date, lot.lot_id),
            )
        )

    def expired_available_lots(
        self, dc_id: str, sku_id: str, as_of_date: str
    ) -> tuple[Lot, ...]:
        """Lots expired on `as_of_date` that still hold stock, ordered by `lot_id`."""
        return tuple(
            sorted(
                (
                    lot
                    for lot in self.lots_at(dc_id, sku_id)
                    if lot.available_each > 0
                    and not lot.is_recalled
                    and lot.is_expired_on(as_of_date)
                ),
                key=lambda lot: lot.lot_id,
            )
        )

    def expired_available_each(self, dc_id: str, sku_id: str, as_of_date: str) -> int:
        """Units still sitting in lots already expired on `as_of_date`."""
        return sum(
            lot.available_each
            for lot in self.lots_at(dc_id, sku_id)
            if not lot.is_recalled and lot.is_expired_on(as_of_date)
        )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every lot and both PO lot-allocation registries."""
        return copy.deepcopy(
            {
                "lots": self._lots,
                "po_allocations": self._po_allocations,
                "shipped_allocations": self._shipped_allocations,
            }
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace every lot registry with a fresh deep copy of `snapshot`."""
        state = copy.deepcopy(snapshot)
        self._lots = state["lots"]
        self._po_allocations = state["po_allocations"]
        self._shipped_allocations = state["shipped_allocations"]

    def reserve_from(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from available to reserved on one lot."""
        lot = self._require(lot_id)
        taken = self._require_takeable(lot, quantity_each)
        updated = replace(
            lot,
            available_each=lot.available_each - taken,
            reserved_each=lot.reserved_each + taken,
        )
        self._lots[lot_id] = updated
        return updated

    def expire_from(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from available to expired on one lot."""
        lot = self._require(lot_id)
        taken = self._require_takeable(lot, quantity_each)
        updated = replace(
            lot,
            available_each=lot.available_each - taken,
            expired_each=lot.expired_each + taken,
        )
        self._lots[lot_id] = updated
        return updated

    def remove_available(self, lot_id: str, quantity_each: int) -> Lot:
        """Drop `quantity_each` available units from one lot (physical shrinkage)."""
        lot = self._require(lot_id)
        if quantity_each > lot.available_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.available_each} available each, "
                f"cannot remove {quantity_each}.",
            )
        updated = replace(lot, available_each=lot.available_each - quantity_each)
        self._lots[lot_id] = updated
        return updated

    def remove_reserved(self, lot_id: str, quantity_each: int) -> Lot:
        """Drop `quantity_each` reserved units from one lot (physical shrinkage)."""
        lot = self._require(lot_id)
        if quantity_each > lot.reserved_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                f"cannot remove {quantity_each}.",
            )
        updated = replace(lot, reserved_each=lot.reserved_each - quantity_each)
        self._lots[lot_id] = updated
        return updated

    def write_off_available(self, dc_id: str, sku_id: str, quantity_each: int) -> int:
        """Shrink available lots at `(dc_id, sku_id)` nearest-expiry first.

        Consumes up to `quantity_each` across the FEFO-ordered lots with stock on
        hand and returns the units actually removed.
        """
        remaining = quantity_each
        removed = 0
        for lot in self.available_lots(dc_id, sku_id):
            if remaining <= 0:
                break
            taken = min(lot.available_each, remaining)
            self.remove_available(lot.lot_id, taken)
            removed += taken
            remaining -= taken
        return removed

    def release_reserved(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from reserved back to available on one lot."""
        lot = self._require(lot_id)
        if quantity_each > lot.reserved_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                f"cannot release {quantity_each}.",
            )
        updated = replace(
            lot,
            available_each=lot.available_each + quantity_each,
            reserved_each=lot.reserved_each - quantity_each,
        )
        self._lots[lot_id] = updated
        return updated

    # --- recall and echelon transitions --------------------------------

    def mark_recalled(self, lot_id: str) -> Lot:
        """Flag a lot as `RECALLED`, remembering its in-transit quantity."""
        lot = self._require(lot_id)
        updated = replace(
            lot,
            status=LOT_STATUS_RECALLED,
            flagged_in_transit_each=lot.in_transit_each,
        )
        self._lots[lot_id] = updated
        return updated

    def quarantine_available(self, lot_id: str) -> int:
        """Move a lot's whole `available_each` into quarantine; returns the quantity."""
        lot = self._require(lot_id)
        moved = lot.available_each
        if moved <= 0:
            return 0
        self._lots[lot_id] = replace(
            lot, available_each=0, quarantined_each=lot.quarantined_each + moved
        )
        return moved

    def quarantine_reserved(self, lot_id: str, quantity_each: int) -> int:
        """Move `quantity_each` of a lot's reserved stock into quarantine."""
        lot = self._require(lot_id)
        if quantity_each > lot.reserved_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                f"cannot quarantine {quantity_each}.",
            )
        self._lots[lot_id] = replace(
            lot,
            reserved_each=lot.reserved_each - quantity_each,
            quarantined_each=lot.quarantined_each + quantity_each,
        )
        return quantity_each

    def quarantine_store_holding(self, lot_id: str, store_id: str) -> int:
        """Move one store's whole holding of a lot into quarantine."""
        lot = self._require(lot_id)
        moved = sum(
            holding.quantity_each
            for holding in lot.store_holdings
            if holding.store_id == store_id
        )
        if moved <= 0:
            return 0
        self._lots[lot_id] = replace(
            lot,
            store_holdings=self._with_store_delta(lot, store_id, -moved),
            quarantined_each=lot.quarantined_each + moved,
        )
        return moved

    def dispatch_po_allocations(
        self, po_id: str, *, delivered_store_id: str | None = None
    ) -> int:
        """Move a FEFO PO's lot allocations out of `reserved`.

        A normal WMS dispatch leaves the units `in_transit`; when
        `delivered_store_id` is given (an out-of-order receipt already landed),
        they go straight to that store's on-hand instead.
        """
        allocations = self._po_allocations.get(po_id, ())
        if not allocations:
            return 0
        totals = _totals_by_lot(allocations)
        for lot_id, quantity_each in totals.items():
            lot = self._require(lot_id)
            if quantity_each > lot.reserved_each:
                raise DomainError(
                    ERROR_INSUFFICIENT_STOCK,
                    f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                    f"cannot dispatch {quantity_each}.",
                )
        for lot_id, quantity_each in totals.items():
            lot = self._require(lot_id)
            if delivered_store_id is None:
                self._lots[lot_id] = replace(
                    lot,
                    reserved_each=lot.reserved_each - quantity_each,
                    in_transit_each=lot.in_transit_each + quantity_each,
                )
            else:
                self._lots[lot_id] = replace(
                    lot,
                    reserved_each=lot.reserved_each - quantity_each,
                    store_holdings=self._with_store_delta(
                        lot, delivered_store_id, quantity_each
                    ),
                )
        self._po_allocations.pop(po_id, None)
        if delivered_store_id is None:
            self._shipped_allocations[po_id] = allocations
        return sum(totals.values())

    def receive_po_allocations(self, po_id: str, *, store_id: str) -> int:
        """Land a dispatched FEFO PO's in-transit lots on hand at `store_id`."""
        allocations = self._shipped_allocations.get(po_id, ())
        if not allocations:
            return 0
        totals = _totals_by_lot(allocations)
        for lot_id, quantity_each in totals.items():
            lot = self._require(lot_id)
            if quantity_each > lot.in_transit_each:
                raise DomainError(
                    ERROR_INSUFFICIENT_STOCK,
                    f"Lot '{lot.lot_id}' holds {lot.in_transit_each} in-transit each, "
                    f"cannot receive {quantity_each}.",
                )
        for lot_id, quantity_each in totals.items():
            lot = self._require(lot_id)
            self._lots[lot_id] = replace(
                lot,
                in_transit_each=lot.in_transit_each - quantity_each,
                store_holdings=self._with_store_delta(lot, store_id, quantity_each),
            )
        self._shipped_allocations.pop(po_id, None)
        return sum(totals.values())

    # --- lot allocations owned by one PO -------------------------------

    def record_po_allocations(
        self, po_id: str, allocations: Sequence[LotAllocation]
    ) -> None:
        """Remember which lots (and quantities) a FEFO PO reserved."""
        self.replace_po_allocations(po_id, allocations)

    def replace_po_allocations(
        self, po_id: str, allocations: Sequence[LotAllocation]
    ) -> None:
        """Overwrite (or clear) the reserved lot allocations a FEFO PO holds."""
        kept = tuple(allocations)
        if kept:
            self._po_allocations[po_id] = kept
        else:
            self._po_allocations.pop(po_id, None)

    def po_allocations(self, po_id: str) -> tuple[LotAllocation, ...]:
        """The lot allocations `po_id` currently holds reserved."""
        return self._po_allocations.get(po_id, ())

    def po_ids_holding_lot(self, lot_id: str) -> tuple[str, ...]:
        """`po_id`s whose reserved lot allocations include `lot_id`, sorted."""
        return tuple(
            sorted(
                po_id
                for po_id, allocations in self._po_allocations.items()
                if any(allocation.lot_id == lot_id for allocation in allocations)
            )
        )

    def allocated_each(self, po_id: str, lot_id: str) -> int:
        """How much of `lot_id` `po_id` currently holds reserved."""
        return sum(
            allocation.quantity_each
            for allocation in self._po_allocations.get(po_id, ())
            if allocation.lot_id == lot_id
        )

    def has_po_allocations(self, po_id: str) -> bool:
        """Whether `po_id` is a FEFO PO holding lot-level allocations."""
        return bool(self._po_allocations.get(po_id))

    def require_po_allocations_releasable(self, po_id: str) -> None:
        """Validate every lot allocation of `po_id` can still be released."""
        for allocation in self._po_allocations.get(po_id, ()):
            lot = self._require(allocation.lot_id)
            if allocation.quantity_each > lot.reserved_each:
                raise DomainError(
                    ERROR_INSUFFICIENT_STOCK,
                    f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                    f"cannot release {allocation.quantity_each}.",
                )

    def release_po_allocations(self, po_id: str) -> int:
        """Restore every lot allocation of `po_id` (`reserved -> available`)."""
        allocations = self._po_allocations.pop(po_id, ())
        released = 0
        for allocation in allocations:
            self.release_reserved(allocation.lot_id, allocation.quantity_each)
            released += allocation.quantity_each
        return released

    def short_pick_po_allocations(self, po_id: str, quantity_each: int) -> int:
        """Drop `quantity_each` reserved units from a FEFO PO, newest lot first.

        Allocations are cut from the last one backwards (the reverse of the FEFO
        consumption order), so the remembered allocations keep matching the PO's
        shortened line. Every lot is validated before any is reduced.
        """
        allocations = self._po_allocations.get(po_id, ())
        if not allocations or quantity_each <= 0:
            return 0
        remaining = quantity_each
        planned: list[tuple[int, int]] = []
        for index in range(len(allocations) - 1, -1, -1):
            if remaining <= 0:
                break
            take = min(allocations[index].quantity_each, remaining)
            if take <= 0:
                continue
            planned.append((index, take))
            remaining -= take
        for index, take in planned:
            lot = self._require(allocations[index].lot_id)
            if take > lot.reserved_each:
                raise DomainError(
                    ERROR_INSUFFICIENT_STOCK,
                    f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                    f"cannot remove {take}.",
                )
        taken_by_index = dict(planned)
        for index, take in planned:
            self.remove_reserved(allocations[index].lot_id, take)
        kept = tuple(
            replace(
                allocation,
                quantity_each=allocation.quantity_each - taken_by_index.get(index, 0),
            )
            for index, allocation in enumerate(allocations)
            if allocation.quantity_each > taken_by_index.get(index, 0)
        )
        if kept:
            self._po_allocations[po_id] = kept
        else:
            self._po_allocations.pop(po_id, None)
        return sum(taken_by_index.values())

    def _require(self, lot_id: str) -> Lot:
        lot = self._lots.get(lot_id)
        if lot is None:
            raise DomainError(ERROR_NOT_FOUND, f"Lot '{lot_id}' does not exist.")
        return lot

    def _with_store_delta(
        self, lot: Lot, store_id: str, delta_each: int
    ) -> tuple[StoreHolding, ...]:
        """Rebuild a lot's sorted store holdings after adding `delta_each` at one store."""
        totals: dict[str, int] = {
            holding.store_id: holding.quantity_each for holding in lot.store_holdings
        }
        totals[store_id] = totals.get(store_id, 0) + delta_each
        return tuple(
            StoreHolding(store_id=holding_store_id, quantity_each=quantity)
            for holding_store_id, quantity in sorted(totals.items())
            if quantity > 0
        )

    def _require_takeable(self, lot: Lot, quantity_each: int) -> int:
        if quantity_each > lot.available_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.available_each} available each, "
                f"cannot move {quantity_each}.",
            )
        return quantity_each


class LotService:
    """Lot receipt, FEFO reservation, and expiry quarantine for DC inventory."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        replenishment: ReplenishmentService,
        lots: LotRegistry,
        order_rules: OrderRules,
        clock: BusinessClock,
        credit: CreditRegistry,
        regions: RegionPolicy,
        lifecycle: SkuLifecycleRegistry,
        currency: CurrencyService,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._replenishment = replenishment
        self._lots = lots
        self._order_rules = order_rules
        self._clock = clock
        self._credit = credit
        self._regions = regions
        self._lifecycle = lifecycle
        self._currency = currency

    def get_lot_trace(self, *, lot_id: str) -> dict[str, Any]:
        """Current location breakdown of one lot, conserving its received quantity."""
        return self._lots.require_lot(lot_id).trace_dict()

    def receive_lot(
        self,
        *,
        lot_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        expiry_date: str,
        supplier_id: str | None = None,
    ) -> dict[str, Any]:
        self._lots.reject_existing(lot_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        pack = self._master.resolve_pack(sku.sku_id, supplier_id)
        self._freezes.require_unfrozen(dc_id, (sku.sku_id,))
        quantity_each = pack.to_each(quantity, unit)

        self._ledger.record(
            MovementRequest(
                movement_id=f"LOT:{lot_id}:RECEIPT",
                from_bucket=EXTERNAL_VENDOR,
                to_bucket=dc_available_bucket(dc_id),
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                cause_id=lot_id,
            )
        )
        lot = self._lots.add(
            Lot(
                lot_id=lot_id,
                dc_id=dc_id,
                sku_id=sku.sku_id,
                expiry_date=expiry_date,
                available_each=quantity_each,
                reserved_each=0,
                expired_each=0,
            )
        )
        return lot.to_dict()

    def reserve_fefo_po(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        unit_price: int | None,
        as_of_date: str | None = None,
        ttl_days: int | None = None,
        supplier_id: str | None = None,
        allow_cross_region: bool = False,
    ) -> dict[str, Any]:
        expires_at = expires_at_from_ttl(self._clock, ttl_days)
        resolved_as_of = resolve_as_of_date(as_of_date, self._clock, "as_of_date")
        self._replenishment.require_new_po_id(po_id)
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        self._regions.require_dc_permitted(
            store_id=store_id, dc_id=dc_id, allow_cross_region=allow_cross_region
        )
        sku = self._master.require_sku(sku_id)
        self._lifecycle.require_orderable((sku.sku_id,))
        resolved_supplier_id = self._master.line_supplier_id(sku.sku_id, supplier_id)
        self._freezes.require_unfrozen(dc_id, (sku.sku_id,))
        quantity_each = sku.to_each(quantity, unit)
        self._order_rules.require_order_multiple(sku.sku_id, quantity_each)
        # The order's currency, its effective rate, and its unit price (explicit
        # else price list) are resolved before any state changes.
        quote = self._currency.quote(store_id)
        resolved_price = self._currency.unit_price(
            sku_id=sku.sku_id,
            supplier_id=resolved_supplier_id,
            currency=quote.currency,
            explicit=unit_price,
        )
        line = PoLine.single(
            sku.sku_id, resolved_supplier_id, quantity_each, resolved_price
        )

        allocations = allocate_fefo(
            self._lots.available_lots(dc_id, sku.sku_id, resolved_as_of), quantity_each
        )
        allocated_each = sum(allocation.quantity_each for allocation in allocations)
        if allocated_each < quantity_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Eligible lot stock for SKU '{sku.sku_id}' at distribution center "
                f"'{dc_id}' is {allocated_each} each on {resolved_as_of}, cannot reserve "
                f"{quantity_each}.",
            )
        self._credit.require_available_for(
            store_id, quote.base_costs(supplier_charges((line,)))
        )

        # record_many validates every movement (including available-bucket
        # coverage) before applying any, so a rejected reservation leaves zero
        # ledger, lot, credit, or PO state behind.
        self._ledger.record_many(
            [
                MovementRequest(
                    movement_id=f"PO:{po_id}:{index}",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=dc_reserved_bucket(dc_id),
                    sku_id=sku.sku_id,
                    quantity_each=allocation.quantity_each,
                    cause_id=po_id,
                )
                for index, allocation in enumerate(allocations)
            ]
        )
        for allocation in allocations:
            self._lots.reserve_from(allocation.lot_id, allocation.quantity_each)
        self._lots.record_po_allocations(po_id, allocations)
        order = self._replenishment.record_reserved_order(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            quote=quote,
            lines=(line,),
            expires_at=expires_at,
        )
        return {
            "po_id": order.po_id,
            "store_id": order.store_id,
            "dc_id": order.dc_id,
            "sku_id": sku.sku_id,
            "status": order.status,
            "total_cost": order.total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": [allocation.to_dict() for allocation in allocations],
        }

    def quarantine_expired_lots(
        self, *, dc_id: str, sku_id: str, as_of_date: str | None = None
    ) -> dict[str, Any]:
        resolved_as_of = resolve_as_of_date(as_of_date, self._clock, "as_of_date")
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        expired = self._lots.expired_available_lots(dc_id, sku.sku_id, resolved_as_of)
        # record_many is all-or-nothing, so a rejected quarantine moves nothing.
        self._ledger.record_many(
            [
                MovementRequest(
                    movement_id=f"LOT:{lot.lot_id}:QUARANTINE",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=LOSS_EXPIRED,
                    sku_id=sku.sku_id,
                    quantity_each=lot.available_each,
                    cause_id=lot.lot_id,
                )
                for lot in expired
            ]
        )
        quarantined: list[dict[str, Any]] = []
        for lot in expired:
            quarantined_each = lot.available_each
            self._lots.expire_from(lot.lot_id, quarantined_each)
            quarantined.append(
                {"lot_id": lot.lot_id, "quarantined_each": quarantined_each}
            )
        return {
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "as_of_date": resolved_as_of,
            "quarantined_each": sum(entry["quarantined_each"] for entry in quarantined),
            "lots": quarantined,
        }


# --- operation handlers ---------------------------------------------------


def _receive_lot(service: LotService, request: Request) -> dict[str, Any]:
    return service.receive_lot(
        lot_id=require_text(request.get("lot_id"), "lot_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
        expiry_date=require_iso_date(request.get("expiry_date"), "expiry_date"),
        supplier_id=optional_text(request, "supplier_id"),
    )


def reserve_fefo_from_request(service: LotService, request: Request) -> dict[str, Any]:
    """Parse a FEFO reservation request and reserve through `LotService`.

    Shared by `reserve_fefo_po` and by `place_order` under `FEFO_STRICT`, so both
    read the same fields with the same validation.
    """
    return service.reserve_fefo_po(
        po_id=require_text(request.get("po_id"), "po_id"),
        store_id=require_text(request.get("store_id"), "store_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
        unit_price=optional_non_negative_int(request, "unit_price"),
        as_of_date=optional_iso_date(request, "as_of_date"),
        ttl_days=optional_positive_int(request, "ttl_days"),
        supplier_id=optional_text(request, "supplier_id"),
        allow_cross_region=allow_cross_region(request),
    )


def _reserve_fefo_po(service: LotService, request: Request) -> dict[str, Any]:
    return reserve_fefo_from_request(service, request)


def _quarantine_expired_lots(service: LotService, request: Request) -> dict[str, Any]:
    return service.quarantine_expired_lots(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _get_lot_trace(service: LotService, request: Request) -> dict[str, Any]:
    return service.get_lot_trace(
        lot_id=require_text(request.get("lot_id"), "lot_id"),
    )


def handlers(service: LotService) -> dict[str, Handler]:
    return {
        "receive_lot": lambda request: _receive_lot(service, request),
        "reserve_fefo_po": lambda request: _reserve_fefo_po(service, request),
        "quarantine_expired_lots": lambda request: _quarantine_expired_lots(service, request),
        "get_lot_trace": lambda request: _get_lot_trace(service, request),
    }
