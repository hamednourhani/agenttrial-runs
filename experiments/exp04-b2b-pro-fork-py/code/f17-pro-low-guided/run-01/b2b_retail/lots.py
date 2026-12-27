from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Sequence

from .clock import BusinessClock, expires_at_from_ttl, resolve_as_of_date
from .contract import (
    ERROR_CONFLICT,
    ERROR_INSUFFICIENT_STOCK,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .dates import is_expired_on, optional_iso_date, require_iso_date
from .ledger import (
    EXTERNAL_VENDOR,
    LOSS_EXPIRED,
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import EVENT_LOT_RECALLED, EventOutbox
from .pricing import BASE_CURRENCY, PricingService, convert_amount
from .reconciliation import FreezeRegistry
from .regions import RegionPolicy, allow_cross_region
from .replenishment import (
    PO_STATUS_RESERVED,
    PoLine,
    ReplenishmentService,
    base_supplier_charges,
)
from .rma import RmaService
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
class Lot:
    """One batch of a SKU at a DC, tracked by expiry date across its lifecycle."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int
    status: str = LOT_STATUS_ACTIVE
    in_transit_each: int = 0
    store_on_hand_each: int = 0
    quarantined_each: int = 0
    # Per-store on-hand breakdown; only positive quantities are retained.
    store_breakdown: Mapping[str, int] = field(default_factory=dict)

    def is_expired_on(self, as_of_date: str) -> bool:
        return is_expired_on(self.expiry_date, as_of_date)

    def is_eligible_on(self, as_of_date: str) -> bool:
        """A lot is reservable on `as_of_date` iff it is not yet expired."""
        return not self.is_expired_on(as_of_date)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "expired_each": self.expired_each,
        }

    def summary(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
        }

    def trace(self) -> dict[str, Any]:
        """The full end-to-end location breakdown of one lot."""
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
            "store_breakdown": [
                {"store_id": store_id, "quantity_each": quantity_each}
                for store_id, quantity_each in sorted(self.store_breakdown.items())
                if quantity_each > 0
            ],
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


class LotRegistry:
    """Lot-level expiry state for DC inventory, keyed by globally unique `lot_id`."""

    def __init__(self) -> None:
        self._lots: dict[str, Lot] = {}
        self._po_allocations: dict[str, tuple[LotAllocation, ...]] = {}

    def reject_existing(self, lot_id: str) -> None:
        if lot_id in self._lots:
            raise DomainError(ERROR_CONFLICT, f"Lot '{lot_id}' already exists.")

    def add(self, lot: Lot) -> Lot:
        self.reject_existing(lot.lot_id)
        self._lots[lot.lot_id] = lot
        return lot

    def require(self, lot_id: str) -> Lot:
        return self._require(lot_id)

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
        """Active lots with stock on hand, in FEFO order (`expiry_date`, then `lot_id`).

        Recalled lots are never eligible. When `as_of_date` is given, lots already
        expired on that date are omitted.
        """
        return tuple(
            sorted(
                (
                    lot
                    for lot in self.lots_at(dc_id, sku_id)
                    if lot.status == LOT_STATUS_ACTIVE
                    and lot.available_each > 0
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
                    if lot.status == LOT_STATUS_ACTIVE
                    and lot.available_each > 0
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
            if lot.status == LOT_STATUS_ACTIVE and lot.is_expired_on(as_of_date)
        )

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

    # --- lifecycle transitions -------------------------------------------

    def mark_recalled(self, lot_id: str) -> Lot:
        """Mark a lot `RECALLED` (its counters are moved separately)."""
        lot = self._require(lot_id)
        updated = replace(lot, status=LOT_STATUS_RECALLED)
        self._lots[lot_id] = updated
        return updated

    def quarantine_available(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from available to quarantined on one lot."""
        lot = self._require(lot_id)
        if quantity_each > lot.available_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.available_each} available each, "
                f"cannot quarantine {quantity_each}.",
            )
        updated = replace(
            lot,
            available_each=lot.available_each - quantity_each,
            quarantined_each=lot.quarantined_each + quantity_each,
        )
        self._lots[lot_id] = updated
        return updated

    def quarantine_reserved(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from reserved to quarantined on one lot."""
        lot = self._require(lot_id)
        if quantity_each > lot.reserved_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                f"cannot quarantine {quantity_each}.",
            )
        updated = replace(
            lot,
            reserved_each=lot.reserved_each - quantity_each,
            quarantined_each=lot.quarantined_each + quantity_each,
        )
        self._lots[lot_id] = updated
        return updated

    def quarantine_store(self, lot_id: str, quantity_each: int, store_id: str) -> Lot:
        """Move `quantity_each` from one store's on-hand to quarantined on a lot."""
        lot = self._require(lot_id)
        held = lot.store_breakdown.get(store_id, 0)
        if quantity_each > held:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {held} each at store '{store_id}', "
                f"cannot quarantine {quantity_each}.",
            )
        updated = replace(
            lot,
            store_on_hand_each=lot.store_on_hand_each - quantity_each,
            quarantined_each=lot.quarantined_each + quantity_each,
            store_breakdown=_adjust_store_breakdown(
                lot.store_breakdown, store_id, -quantity_each
            ),
        )
        self._lots[lot_id] = updated
        return updated

    def move_reserved_to_in_transit(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from reserved to in-transit on one lot."""
        lot = self._require(lot_id)
        if quantity_each > lot.reserved_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                f"cannot dispatch {quantity_each}.",
            )
        updated = replace(
            lot,
            reserved_each=lot.reserved_each - quantity_each,
            in_transit_each=lot.in_transit_each + quantity_each,
        )
        self._lots[lot_id] = updated
        return updated

    def move_in_transit_to_store(
        self, lot_id: str, quantity_each: int, store_id: str
    ) -> Lot:
        """Move `quantity_each` from in-transit to one store's on-hand on a lot."""
        lot = self._require(lot_id)
        if quantity_each > lot.in_transit_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.in_transit_each} in-transit each, "
                f"cannot receive {quantity_each}.",
            )
        updated = replace(
            lot,
            in_transit_each=lot.in_transit_each - quantity_each,
            store_on_hand_each=lot.store_on_hand_each + quantity_each,
            store_breakdown=_adjust_store_breakdown(
                lot.store_breakdown, store_id, quantity_each
            ),
        )
        self._lots[lot_id] = updated
        return updated

    def move_reserved_to_store(
        self, lot_id: str, quantity_each: int, store_id: str
    ) -> Lot:
        """Move `quantity_each` from reserved directly to a store's on-hand (out-of-order)."""
        lot = self._require(lot_id)
        if quantity_each > lot.reserved_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.reserved_each} reserved each, "
                f"cannot deliver {quantity_each}.",
            )
        updated = replace(
            lot,
            reserved_each=lot.reserved_each - quantity_each,
            store_on_hand_each=lot.store_on_hand_each + quantity_each,
            store_breakdown=_adjust_store_breakdown(
                lot.store_breakdown, store_id, quantity_each
            ),
        )
        self._lots[lot_id] = updated
        return updated

    # --- lot allocations owned by one PO -------------------------------

    def record_po_allocations(
        self, po_id: str, allocations: Sequence[LotAllocation]
    ) -> None:
        """Remember which lots (and quantities) a FEFO PO reserved."""
        self._po_allocations[po_id] = tuple(allocations)

    def has_po_allocations(self, po_id: str) -> bool:
        """Whether `po_id` is a FEFO PO holding lot-level allocations."""
        return bool(self._po_allocations.get(po_id))

    def remove_po_allocations(self, po_id: str) -> None:
        """Drop a PO's lot allocation bookkeeping without restoring any lots."""
        self._po_allocations.pop(po_id, None)

    def reserved_pos_for_lot(
        self, lot_id: str
    ) -> tuple[tuple[str, int, tuple[LotAllocation, ...]], ...]:
        """`(po_id, recalled_qty, other_allocations)` for POs reserving `lot_id`.

        Ordered by `po_id`; `other_allocations` are that PO's allocations on lots
        other than the recalled one.
        """
        result: list[tuple[str, int, tuple[LotAllocation, ...]]] = []
        for po_id in sorted(self._po_allocations):
            allocations = self._po_allocations[po_id]
            recalled_qty = 0
            others: list[LotAllocation] = []
            for allocation in allocations:
                if allocation.lot_id == lot_id:
                    recalled_qty += allocation.quantity_each
                else:
                    others.append(allocation)
            if recalled_qty > 0:
                result.append((po_id, recalled_qty, tuple(others)))
        return tuple(result)

    def dispatch_po_allocations(self, po_id: str) -> None:
        """Move every lot allocation of `po_id` from reserved to in-transit."""
        for allocation in self._po_allocations.get(po_id, ()):
            self.move_reserved_to_in_transit(
                allocation.lot_id, allocation.quantity_each
            )

    def deliver_po_allocations(self, po_id: str, store_id: str) -> None:
        """Move every lot allocation of `po_id` from in-transit to `store_id` on-hand."""
        for allocation in self._po_allocations.get(po_id, ()):
            self.move_in_transit_to_store(
                allocation.lot_id, allocation.quantity_each, store_id
            )

    def deliver_po_allocations_direct(self, po_id: str, store_id: str) -> None:
        """Move every lot allocation of `po_id` from reserved to `store_id` on-hand."""
        for allocation in self._po_allocations.get(po_id, ()):
            self.move_reserved_to_store(
                allocation.lot_id, allocation.quantity_each, store_id
            )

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

    def _require_takeable(self, lot: Lot, quantity_each: int) -> int:
        if quantity_each > lot.available_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{lot.lot_id}' holds {lot.available_each} available each, "
                f"cannot move {quantity_each}.",
            )
        return quantity_each


def _adjust_store_breakdown(
    breakdown: Mapping[str, int], store_id: str, delta: int
) -> dict[str, int]:
    """Return a copy of `breakdown` with `store_id` shifted by `delta` (drop at zero)."""
    updated = dict(breakdown)
    new_value = updated.get(store_id, 0) + delta
    if new_value <= 0:
        updated.pop(store_id, None)
    else:
        updated[store_id] = new_value
    return updated


class LotService:
    """Lot receipt, FEFO reservation, expiry quarantine, tracing, and recall."""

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
        outbox: EventOutbox,
        rma: RmaService,
        pricing: PricingService,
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
        self._outbox = outbox
        self._rma = rma
        self._pricing = pricing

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
        store = self._master.require_store(store_id)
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
        resolved_unit_price = self._resolve_fefo_unit_price(
            sku.sku_id, resolved_supplier_id, store.currency, unit_price
        )
        fx_rate_ppm = self._pricing.effective_rate(store.currency, BASE_CURRENCY)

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
        self._credit.require_available(
            store_id,
            resolved_supplier_id,
            convert_amount(quantity_each * resolved_unit_price, fx_rate_ppm),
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
            lines=(
                PoLine.single(
                    sku.sku_id,
                    resolved_supplier_id,
                    quantity_each,
                    resolved_unit_price,
                ),
            ),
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

    def _resolve_fefo_unit_price(
        self,
        sku_id: str,
        supplier_id: str,
        currency: str,
        explicit_unit_price: int | None,
    ) -> int:
        """Explicit `unit_price` wins; otherwise the registered price list, else NOT_FOUND."""
        if explicit_unit_price is not None:
            return explicit_unit_price
        price = self._pricing.price_for(sku_id, supplier_id, currency)
        if price is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No price list entry for SKU '{sku_id}', supplier '{supplier_id}', "
                f"and currency '{currency}'.",
            )
        return price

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

    def get_lot_trace(self, *, lot_id: str) -> dict[str, Any]:
        """The current location breakdown of one lot."""
        return self._lots.require(lot_id).trace()

    def recall_lot(self, *, lot_id: str, reason: str) -> dict[str, Any]:
        """Recall one lot end-to-end, quarantining every unit still in the chain."""
        lot = self._lots.require(lot_id)
        if lot.status != LOT_STATUS_ACTIVE:
            raise DomainError(
                ERROR_INVALID_STATE, f"Lot '{lot_id}' is already recalled."
            )

        dc_id = lot.dc_id
        sku_id = lot.sku_id
        available_qty = lot.available_each
        in_transit_qty = lot.in_transit_each

        # Eligible re-pick pool: other ACTIVE, non-expired (against active clock)
        # lots of the same (dc, sku), earliest expiry first.
        eligible_lots = tuple(
            candidate
            for candidate in self._lots.available_lots(dc_id, sku_id, self._clock.now)
            if candidate.lot_id != lot_id
        )
        pool = {candidate.lot_id: candidate.available_each for candidate in eligible_lots}
        pool_order = [candidate.lot_id for candidate in eligible_lots]
        pool_expiry = {candidate.lot_id: candidate.expiry_date for candidate in eligible_lots}

        movements: list[MovementRequest] = []
        if available_qty > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"RCL:{lot_id}:AVAILABLE",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=dc_quarantine_bucket(dc_id),
                    sku_id=sku_id,
                    quantity_each=available_qty,
                    cause_id=lot_id,
                )
            )

        # Plan the undispatched RESERVED FEFO PO handling before any mutation.
        repicked: list[tuple[str, tuple[LotAllocation, ...], list[LotAllocation]]] = []
        backordered: list[tuple[str, tuple[LotAllocation, ...], int]] = []
        quarantine_reserved_total = 0
        for po_id, recalled_qty, others in self._lots.reserved_pos_for_lot(lot_id):
            order = self._replenishment.require_order(po_id)
            if order.status != PO_STATUS_RESERVED:
                continue
            movements.append(
                MovementRequest(
                    movement_id=f"RCL:{lot_id}:{po_id}:RECALL",
                    from_bucket=dc_reserved_bucket(dc_id),
                    to_bucket=dc_quarantine_bucket(dc_id),
                    sku_id=sku_id,
                    quantity_each=recalled_qty,
                    cause_id=lot_id,
                )
            )
            quarantine_reserved_total += recalled_qty

            new_allocations, shortfall = _allocate_from_pool(
                pool, pool_order, pool_expiry, recalled_qty
            )
            if shortfall == 0:
                for allocation in new_allocations:
                    movements.append(
                        MovementRequest(
                            movement_id=f"RCL:{lot_id}:{po_id}:REPICK:{allocation.lot_id}",
                            from_bucket=dc_available_bucket(dc_id),
                            to_bucket=dc_reserved_bucket(dc_id),
                            sku_id=sku_id,
                            quantity_each=allocation.quantity_each,
                            cause_id=lot_id,
                        )
                    )
                repicked.append((po_id, others, new_allocations))
            else:
                for allocation in others:
                    movements.append(
                        MovementRequest(
                            movement_id=f"RCL:{lot_id}:{po_id}:RELEASE:{allocation.lot_id}",
                            from_bucket=dc_reserved_bucket(dc_id),
                            to_bucket=dc_available_bucket(dc_id),
                            sku_id=sku_id,
                            quantity_each=allocation.quantity_each,
                            cause_id=lot_id,
                        )
                    )
                backordered.append((po_id, others, recalled_qty))

        # Store on-hand: move to quarantine, one recall RMA per store.
        store_moves: list[tuple[str, int]] = [
            (store_id, quantity_each)
            for store_id, quantity_each in sorted(lot.store_breakdown.items())
            if quantity_each > 0
        ]
        for store_id, quantity_each in store_moves:
            movements.append(
                MovementRequest(
                    movement_id=f"RCL:{lot_id}:{store_id}:STORE",
                    from_bucket=store_on_hand_bucket(store_id),
                    to_bucket=dc_quarantine_bucket(dc_id),
                    sku_id=sku_id,
                    quantity_each=quantity_each,
                    cause_id=lot_id,
                )
            )

        # Atomic ledger leg; a rejection leaves lot/PO/credit state untouched.
        self._ledger.record_many(movements)

        # --- apply lot/PO/credit/RMA/outbox mutations ---------------------
        self._lots.mark_recalled(lot_id)
        if available_qty > 0:
            self._lots.quarantine_available(lot_id, available_qty)
        if quarantine_reserved_total > 0:
            self._lots.quarantine_reserved(lot_id, quarantine_reserved_total)

        repicked_pos: list[str] = []
        for po_id, others, new_allocations in repicked:
            for allocation in new_allocations:
                self._lots.reserve_from(allocation.lot_id, allocation.quantity_each)
            self._lots.record_po_allocations(po_id, others + tuple(new_allocations))
            repicked_pos.append(po_id)

        backordered_pos: list[str] = []
        for po_id, others, _recalled_qty in backordered:
            for allocation in others:
                self._lots.release_reserved(allocation.lot_id, allocation.quantity_each)
            self._lots.remove_po_allocations(po_id)
            order = self._replenishment.require_order(po_id)
            self._credit.reverse_for(
                order.store_id, base_supplier_charges(order.lines, order.fx_rate_ppm)
            )
            self._replenishment.mark_backordered(po_id)
            backordered_pos.append(po_id)

        quarantined_store_each = 0
        recall_rmas: list[str] = []
        for store_id, quantity_each in store_moves:
            self._lots.quarantine_store(lot_id, quantity_each, store_id)
            quarantined_store_each += quantity_each
            rma = self._rma.create_recall_rma(
                lot_id=lot_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=quantity_each,
                reason=reason,
            )
            recall_rmas.append(rma.rma_id)

        total_quarantined_now = (
            available_qty + quarantine_reserved_total + quarantined_store_each
        )
        self._outbox.append(
            event_type=EVENT_LOT_RECALLED,
            entity_id=lot_id,
            store_id=None,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=total_quarantined_now,
            amount=0,
        )

        return {
            "lot_id": lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": available_qty,
            "quarantined_reserved_each": quarantine_reserved_total,
            "quarantined_store_each": quarantined_store_each,
            "in_transit_flagged_each": in_transit_qty,
            "repicked_pos": repicked_pos,
            "backordered_pos": backordered_pos,
            "recall_rmas": recall_rmas,
        }


def _allocate_from_pool(
    pool: dict[str, int],
    order: Sequence[str],
    expiry: Mapping[str, str],
    requested_each: int,
) -> tuple[list[LotAllocation], int]:
    """Consume `requested_each` from `pool` (FEFO `order`), all-or-nothing.

    On insufficient pool stock nothing is consumed and the shortfall equals the
    full `requested_each`; otherwise `pool` is mutated and the shortfall is `0`.
    """
    if sum(pool.values()) < requested_each:
        return [], requested_each
    allocations: list[LotAllocation] = []
    remaining = requested_each
    for lot_id in order:
        if remaining <= 0:
            break
        available = pool.get(lot_id, 0)
        take = min(available, remaining)
        if take <= 0:
            continue
        allocations.append(
            LotAllocation(lot_id=lot_id, expiry_date=expiry[lot_id], quantity_each=take)
        )
        pool[lot_id] = available - take
        remaining -= take
    return allocations, remaining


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


def _recall_lot(service: LotService, request: Request) -> dict[str, Any]:
    return service.recall_lot(
        lot_id=require_text(request.get("lot_id"), "lot_id"),
        reason=require_text(request.get("reason"), "reason"),
    )


def handlers(service: LotService) -> dict[str, Handler]:
    return {
        "receive_lot": lambda request: _receive_lot(service, request),
        "reserve_fefo_po": lambda request: _reserve_fefo_po(service, request),
        "quarantine_expired_lots": lambda request: _quarantine_expired_lots(service, request),
        "get_lot_trace": lambda request: _get_lot_trace(service, request),
        "recall_lot": lambda request: _recall_lot(service, request),
    }
