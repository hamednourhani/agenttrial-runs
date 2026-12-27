from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Mapping, Sequence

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
from .replenishment import PoLine, ReplenishmentService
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

_EMPTY_STORES: Mapping[str, int] = MappingProxyType({})


@dataclass(frozen=True)
class Lot:
    """One batch of a SKU tracked across its full lifecycle, by expiry date."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int
    in_transit_each: int = 0
    quarantined_each: int = 0
    status: str = LOT_STATUS_ACTIVE
    store_balances: Mapping[str, int] = field(default_factory=lambda: _EMPTY_STORES)

    @property
    def store_on_hand_each(self) -> int:
        return sum(self.store_balances.values())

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

    def trace_dict(self) -> dict[str, Any]:
        """Full location breakdown used by `get_lot_trace`."""
        return {
            **self.to_dict(),
            "status": self.status,
            "in_transit_each": self.in_transit_each,
            "quarantined_each": self.quarantined_each,
            "store_on_hand_each": self.store_on_hand_each,
            "store_breakdown": [
                {"store_id": store_id, "quantity_each": quantity}
                for store_id, quantity in sorted(self.store_balances.items())
                if quantity > 0
            ],
        }

    # --- location transitions (single rule per move) -------------------

    def _with(
        self,
        *,
        available: int | None = None,
        reserved: int | None = None,
        expired: int | None = None,
        in_transit: int | None = None,
        quarantined: int | None = None,
        status: str | None = None,
        store_balances: Mapping[str, int] | None = None,
    ) -> Lot:
        return replace(
            self,
            available_each=self.available_each if available is None else available,
            reserved_each=self.reserved_each if reserved is None else reserved,
            expired_each=self.expired_each if expired is None else expired,
            in_transit_each=self.in_transit_each if in_transit is None else in_transit,
            quarantined_each=(
                self.quarantined_each if quarantined is None else quarantined
            ),
            status=self.status if status is None else status,
            store_balances=(
                self.store_balances if store_balances is None else store_balances
            ),
        )

    def with_available_to_reserved(self, quantity_each: int) -> Lot:
        self._require_at_most("available", self.available_each, quantity_each)
        return self._with(
            available=self.available_each - quantity_each,
            reserved=self.reserved_each + quantity_each,
        )

    def with_reserved_to_available(self, quantity_each: int) -> Lot:
        self._require_at_most("reserved", self.reserved_each, quantity_each)
        return self._with(
            available=self.available_each + quantity_each,
            reserved=self.reserved_each - quantity_each,
        )

    def with_available_to_expired(self, quantity_each: int) -> Lot:
        self._require_at_most("available", self.available_each, quantity_each)
        return self._with(
            available=self.available_each - quantity_each,
            expired=self.expired_each + quantity_each,
        )

    def with_reserved_to_in_transit(self, quantity_each: int) -> Lot:
        self._require_at_most("reserved", self.reserved_each, quantity_each)
        return self._with(
            reserved=self.reserved_each - quantity_each,
            in_transit=self.in_transit_each + quantity_each,
        )

    def with_in_transit_to_store(self, store_id: str, quantity_each: int) -> Lot:
        self._require_at_most("in_transit", self.in_transit_each, quantity_each)
        balances = dict(self.store_balances)
        balances[store_id] = balances.get(store_id, 0) + quantity_each
        return self._with(
            in_transit=self.in_transit_each - quantity_each,
            store_balances=MappingProxyType(balances),
        )

    def with_available_to_quarantine(self, quantity_each: int) -> Lot:
        self._require_at_most("available", self.available_each, quantity_each)
        return self._with(
            available=self.available_each - quantity_each,
            quarantined=self.quarantined_each + quantity_each,
        )

    def with_reserved_to_quarantine(self, quantity_each: int) -> Lot:
        self._require_at_most("reserved", self.reserved_each, quantity_each)
        return self._with(
            reserved=self.reserved_each - quantity_each,
            quarantined=self.quarantined_each + quantity_each,
        )

    def with_store_to_quarantine(self, store_id: str, quantity_each: int) -> Lot:
        held = self.store_balances.get(store_id, 0)
        self._require_at_most(f"store '{store_id}'", held, quantity_each)
        balances = dict(self.store_balances)
        remaining = held - quantity_each
        if remaining > 0:
            balances[store_id] = remaining
        else:
            balances.pop(store_id, None)
        return self._with(
            quarantined=self.quarantined_each + quantity_each,
            store_balances=MappingProxyType(balances),
        )

    def with_status(self, status: str) -> Lot:
        return self._with(status=status)

    def _require_at_most(self, location: str, held: int, quantity_each: int) -> None:
        if quantity_each > held:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Lot '{self.lot_id}' holds {held} {location} each, "
                f"cannot move {quantity_each}.",
            )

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


def select_available_lots(
    lots: Sequence[Lot],
    dc_id: str,
    sku_id: str,
    as_of_date: str | None = None,
) -> tuple[Lot, ...]:
    """The single eligible-lot rule: ACTIVE, same `(dc_id, sku_id)`, stock on hand.

    When `as_of_date` is given, lots already expired on that date are omitted.
    Results are in FEFO order (`expiry_date`, then `lot_id`).
    """
    return tuple(
        sorted(
            (
                lot
                for lot in lots
                if lot.dc_id == dc_id
                and lot.sku_id == sku_id
                and lot.status == LOT_STATUS_ACTIVE
                and lot.available_each > 0
                and (as_of_date is None or lot.is_eligible_on(as_of_date))
            ),
            key=lambda lot: (lot.expiry_date, lot.lot_id),
        )
    )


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
        """Eligible lots with stock on hand, in FEFO order (`expiry_date`, `lot_id`).

        When `as_of_date` is given, lots already expired on that date are omitted.
        """
        return select_available_lots(
            self.lots_at(dc_id, sku_id), dc_id, sku_id, as_of_date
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

    def all_lots(self) -> tuple[Lot, ...]:
        """Every tracked lot (immutable snapshots), insertion-ordered."""
        return tuple(self._lots.values())

    def require_lot(self, lot_id: str) -> Lot:
        return self._require(lot_id)

    def replace_lot(self, lot: Lot) -> Lot:
        """Overwrite one tracked lot with its updated immutable snapshot."""
        self._require(lot.lot_id)
        self._lots[lot.lot_id] = lot
        return lot

    def reserve_from(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from available to reserved on one lot."""
        lot = self._require(lot_id)
        updated = lot.with_available_to_reserved(quantity_each)
        self._lots[lot_id] = updated
        return updated

    def expire_from(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from available to expired on one lot."""
        lot = self._require(lot_id)
        updated = lot.with_available_to_expired(quantity_each)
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
        updated = lot.with_reserved_to_available(quantity_each)
        self._lots[lot_id] = updated
        return updated

    def dispatch_po_allocations(self, po_id: str) -> int:
        """Move a dispatched FEFO PO's lot allocations reserved -> in-transit."""
        allocations = self._po_allocations.get(po_id, ())
        if not allocations:
            return 0
        for allocation in allocations:
            lot = self._require(allocation.lot_id)
            lot.with_reserved_to_in_transit(allocation.quantity_each)
        moved = 0
        for allocation in allocations:
            lot = self._require(allocation.lot_id)
            self._lots[lot.lot_id] = lot.with_reserved_to_in_transit(
                allocation.quantity_each
            )
            moved += allocation.quantity_each
        return moved

    def deliver_po_allocations(self, po_id: str, store_id: str) -> int:
        """Move a delivered FEFO PO's lot allocations in-transit -> store on-hand."""
        allocations = self._po_allocations.get(po_id, ())
        if not allocations:
            return 0
        for allocation in allocations:
            lot = self._require(allocation.lot_id)
            lot.with_in_transit_to_store(store_id, allocation.quantity_each)
        delivered = 0
        for allocation in allocations:
            lot = self._require(allocation.lot_id)
            self._lots[lot.lot_id] = lot.with_in_transit_to_store(
                store_id, allocation.quantity_each
            )
            delivered += allocation.quantity_each
        self._po_allocations.pop(po_id, None)
        return delivered

    # --- lot allocations owned by one PO -------------------------------

    def po_allocations(self, po_id: str) -> tuple[LotAllocation, ...]:
        """The lot allocations currently remembered for `po_id`."""
        return self._po_allocations.get(po_id, ())

    def po_allocation_for_lot(self, po_id: str, lot_id: str) -> int:
        """Quantity `po_id` holds from `lot_id` (`0` when it holds none)."""
        return sum(
            allocation.quantity_each
            for allocation in self._po_allocations.get(po_id, ())
            if allocation.lot_id == lot_id
        )

    def set_po_allocations(
        self, po_id: str, allocations: Sequence[LotAllocation]
    ) -> None:
        """Replace `po_id`'s lot allocations (dropping the entry when empty)."""
        if allocations:
            self._po_allocations[po_id] = tuple(allocations)
        else:
            self._po_allocations.pop(po_id, None)

    def clear_po_allocations(self, po_id: str) -> None:
        """Forget `po_id`'s lot allocations without touching any lot balance."""
        self._po_allocations.pop(po_id, None)

    def record_po_allocations(
        self, po_id: str, allocations: Sequence[LotAllocation]
    ) -> None:
        """Remember which lots (and quantities) a FEFO PO reserved."""
        self.set_po_allocations(po_id, allocations)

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
        resolved_price = self._replenishment.resolve_unit_price(
            store_id=store_id,
            sku_id=sku.sku_id,
            supplier_id=resolved_supplier_id,
            explicit_unit_price=unit_price,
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
        line = PoLine.single(
            sku.sku_id, resolved_supplier_id, quantity_each, resolved_price
        )
        quote = self._replenishment.quote_order(
            store_id=store_id, lines=(line,), unit_price=resolved_price
        )
        self._credit.require_available(
            store_id,
            resolved_supplier_id,
            quote.base_costs.get(resolved_supplier_id, 0),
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
            unit_price=resolved_price,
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

    def get_lot_trace(self, *, lot_id: str) -> dict[str, Any]:
        """Current location breakdown of one lot across its whole lifecycle."""
        return self._lots.require_lot(lot_id).trace_dict()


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
    return service.get_lot_trace(lot_id=require_lot_id(request.get("lot_id")))


def require_lot_id(raw: Any) -> str:
    """Resolve a lot-lookup id: absent/blank ids are simply unknown lots."""
    if type(raw) is not str or not raw.strip():
        raise DomainError(ERROR_NOT_FOUND, f"Lot '{raw}' does not exist.")
    return raw.strip()


def handlers(service: LotService) -> dict[str, Handler]:
    return {
        "receive_lot": lambda request: _receive_lot(service, request),
        "reserve_fefo_po": lambda request: _reserve_fefo_po(service, request),
        "quarantine_expired_lots": lambda request: _quarantine_expired_lots(service, request),
        "get_lot_trace": lambda request: _get_lot_trace(service, request),
    }
