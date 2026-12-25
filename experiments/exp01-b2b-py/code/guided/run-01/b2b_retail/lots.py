"""Lot-level identity tracking: receipts, FEFO reservation, expiry and recall.

A lot is received into a DC's available stock and then tracked across its whole
lifecycle: `available_each` -> `reserved_each` (FEFO reservation) ->
`in_transit_each` (WMS dispatch) -> per-store on-hand (store receipt), plus the
`quarantined_each` a recall moves stock into and the `expired_each` an expiry
quarantine writes off. Every transition conserves the lot's received quantity, so
`get_lot_trace` always reports where each EACH currently sits.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from b2b_retail.clock import BusinessClock, resolve_as_of_date
from b2b_retail.credit import CreditBook
from b2b_retail.currency import CurrencyService
from b2b_retail.errors import (
    duplicate_id,
    insufficient_stock,
    invalid_state,
    location_frozen,
    not_found,
)
from b2b_retail.ledger import (
    LOT_RECALL_MOVEMENT_PREFIX,
    MovementStamp,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from b2b_retail.lifecycle import LifecycleService
from b2b_retail.master_data import MasterData, Sku
from b2b_retail.order_rules import OrderRulesService, require_exact_multiple
from b2b_retail.outbox import (
    EVENT_LOT_RECALLED,
    EVENT_PO_RESERVED,
    EventOutbox,
)
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.regions import StoreRegionBook, require_store_region_access
from b2b_retail.replenishment import (
    PO_STATUS_BACKORDERED,
    PO_STATUS_RESERVED,
    PoLine,
    PurchaseOrder,
    PurchaseOrderBook,
    base_charges,
    supplier_charges,
)
from b2b_retail.rma import RMA_STATUS_IN_QUARANTINE, Rma, RmaBook
from b2b_retail.uom import convert_to_each, sku_pack
from b2b_retail.vendor_packs import VendorPackService

LOT_STATUS_ACTIVE = "ACTIVE"
LOT_STATUS_RECALLED = "RECALLED"

# Only an active lot can be recalled; a second recall is an invalid transition.
RECALLABLE_LOT_STATUSES: tuple[str, ...] = (LOT_STATUS_ACTIVE,)

# The id prefix of the RMA a recall auto-creates per store holding its stock.
RECALL_RMA_PREFIX = "RCL"


@dataclass(frozen=True)
class Lot:
    """An immutable lot of one SKU at one DC, tracked in EACH units.

    Every EACH received — `available_each`, `reserved_each`, `in_transit_each`,
    the per-store on-hand balances in `store_balances`, `quarantined_each` and
    `expired_each` — is tracked on the record itself, so the location breakdown
    always conserves the quantity received. `store_balances` is an immutable
    `(store_id, quantity_each)` tuple kept sorted by store and free of zeros.
    """

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int
    in_transit_each: int = 0
    quarantined_each: int = 0
    store_balances: tuple[tuple[str, int], ...] = ()
    status: str = LOT_STATUS_ACTIVE

    @property
    def store_on_hand_each(self) -> int:
        """Return the lot's total EACH currently on hand at stores."""
        return sum(quantity for _, quantity in self.store_balances)

    def store_quantity(self, store_id: str) -> int:
        """Return the lot's on-hand EACH at one store, zero when it holds none."""
        for candidate, quantity in self.store_balances:
            if candidate == store_id:
                return quantity
        return 0

    def with_store_quantity(self, store_id: str, quantity_each: int) -> Lot:
        """Return the lot with one store's balance replaced (zeros dropped)."""
        balances = {
            candidate: quantity
            for candidate, quantity in self.store_balances
            if candidate != store_id
        }
        if quantity_each > 0:
            balances[store_id] = quantity_each
        return replace(self, store_balances=tuple(sorted(balances.items())))

    def store_breakdown(self) -> tuple[tuple[str, int], ...]:
        """Return the positive per-store balances, sorted by store id."""
        return tuple(
            (store_id, quantity)
            for store_id, quantity in self.store_balances
            if quantity > 0
        )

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


@dataclass(frozen=True)
class LotReceiptDraft:
    """A shape-validated `receive_lot` request, before any business rule is applied."""

    lot_id: str
    dc_id: str
    sku_id: str
    quantity: int
    unit: str
    supplier_id: str | None
    expiry_date: str


@dataclass(frozen=True)
class FefoPoDraft:
    """A shape-validated `reserve_fefo_po` request, before any business rule.

    `as_of_date` is optional: when omitted the business clock supplies it.
    `unit_price` is optional too: when omitted, the SKU's price list entry in
    the store's currency prices the reservation.
    """

    po_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity: int
    unit: str
    unit_price: int | None
    as_of_date: str | None = None
    ttl_days: int | None = None
    allow_cross_region: bool = False


@dataclass(frozen=True)
class ExpiryQuarantineDraft:
    """A shape-validated `quarantine_expired_lots` request, before business rules.

    `as_of_date` is optional: when omitted the business clock supplies it.
    """

    dc_id: str
    sku_id: str
    as_of_date: str | None = None


@dataclass(frozen=True)
class LotAllocation:
    """How much of a FEFO reservation one lot contributes, in EACH units."""

    lot_id: str
    expiry_date: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "quantity_each": self.quantity_each,
        }


@dataclass(frozen=True)
class FefoReservation:
    """The immutable outcome of one FEFO reservation, its lots in FEFO order.

    `expires_at` is the date the reserved PO expires on, resolved from the
    requested `ttl_days` and the business clock; `None` means it never expires.
    It is kept on the record, and out of `to_dict`, exactly like the stored PO's.
    """

    po_id: str
    store_id: str
    dc_id: str
    sku_id: str
    status: str
    total_cost: int
    quantity_each: int
    lot_allocations: tuple[LotAllocation, ...]
    expires_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "quantity_each": self.quantity_each,
            "lot_allocations": [
                allocation.to_dict() for allocation in self.lot_allocations
            ],
        }


@dataclass(frozen=True)
class QuarantinedLot:
    """How much stock one expired lot lost to the expired-loss bucket."""

    lot_id: str
    quarantined_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "quarantined_each": self.quarantined_each,
        }


@dataclass(frozen=True)
class ExpiryQuarantine:
    """The immutable outcome of quarantining expired lots at one DC and SKU."""

    dc_id: str
    sku_id: str
    as_of_date: str
    quarantined_each: int
    lots: tuple[QuarantinedLot, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "quarantined_each": self.quarantined_each,
            "lots": [lot.to_dict() for lot in self.lots],
        }


@dataclass(frozen=True)
class LotTrace:
    """One lot's current location breakdown, conserving the quantity received."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    status: str
    available_each: int
    reserved_each: int
    in_transit_each: int
    store_on_hand_each: int
    quarantined_each: int
    expired_each: int
    store_balances: tuple[tuple[str, int], ...]

    def to_dict(self) -> dict[str, Any]:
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
                for store_id, quantity_each in self.store_balances
            ],
        }


@dataclass(frozen=True)
class LotRecallDraft:
    """A shape-validated `recall_lot` request, before any business rule."""

    lot_id: str
    reason: str


@dataclass(frozen=True)
class LotRecall:
    """The immutable outcome of recalling one lot across every echelon."""

    lot_id: str
    quarantined_available_each: int
    quarantined_reserved_each: int
    quarantined_store_each: int
    in_transit_flagged_each: int
    repicked_pos: tuple[str, ...]
    backordered_pos: tuple[str, ...]
    recall_rmas: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": self.quarantined_available_each,
            "quarantined_reserved_each": self.quarantined_reserved_each,
            "quarantined_store_each": self.quarantined_store_each,
            "in_transit_flagged_each": self.in_transit_flagged_each,
            "repicked_pos": list(self.repicked_pos),
            "backordered_pos": list(self.backordered_pos),
            "recall_rmas": list(self.recall_rmas),
        }


def is_expired(lot: Lot, as_of_date: str) -> bool:
    """Report whether the lot is expired as of `as_of_date` (expiry on or before it)."""
    return lot.expiry_date <= as_of_date


def is_eligible(lot: Lot, as_of_date: str) -> bool:
    """Report whether the lot may still be reserved as of `as_of_date`."""
    return lot.expiry_date > as_of_date


def is_allocatable(lot: Lot, as_of_date: str | None) -> bool:
    """Report whether a lot may be allocated: ACTIVE, in date and holding stock.

    A recalled lot never allocates again, and a lot with nothing available has
    nothing to give. `as_of_date` is optional: while the business clock is unset
    (and a re-pick carries no date of its own) the expiry boundary is not
    applied, exactly as `get_atp` stays unfiltered while the clock is unset.
    """
    if lot.status != LOT_STATUS_ACTIVE or lot.available_each <= 0:
        return False
    return as_of_date is None or is_eligible(lot, as_of_date)


def allocate_fefo(
    lots: Sequence[Lot], quantity_each: int
) -> tuple[LotAllocation, ...]:
    """Consume `quantity_each` from the earliest-expiring lots first.

    Lots are walked by `(expiry_date, lot_id)` and drained in whole EACH until
    the demand is met or the candidates run out. The allocations can total less
    than `quantity_each`; deciding whether that is acceptable belongs to the
    caller. This is the only implementation of the FEFO consumption order.
    """
    remaining = quantity_each
    allocations: list[LotAllocation] = []
    for lot in sorted(
        lots, key=lambda candidate: (candidate.expiry_date, candidate.lot_id)
    ):
        if remaining <= 0:
            break
        taken = min(lot.available_each, remaining)
        if taken <= 0:
            continue
        allocations.append(
            LotAllocation(
                lot_id=lot.lot_id,
                expiry_date=lot.expiry_date,
                quantity_each=taken,
            )
        )
        remaining -= taken
    return tuple(allocations)


class LotBook:
    """Owns lot records keyed by `lot_id`; one instance per system."""

    def __init__(self) -> None:
        self._lots: dict[str, Lot] = {}
        self._po_allocations: dict[str, tuple[LotAllocation, ...]] = {}

    def exists(self, lot_id: str) -> bool:
        return lot_id in self._lots

    def add(self, lot: Lot) -> Lot:
        if lot.lot_id in self._lots:
            raise duplicate_id("lot", lot.lot_id)
        self._lots[lot.lot_id] = lot
        return lot

    def replace(self, lot: Lot) -> Lot:
        """Store the next state of an existing lot."""
        if lot.lot_id not in self._lots:
            raise not_found("lot", lot.lot_id)
        self._lots[lot.lot_id] = lot
        return lot

    def require(self, lot_id: str) -> Lot:
        lot = self._lots.get(lot_id)
        if lot is None:
            raise not_found("lot", lot_id)
        return lot

    def all_lots(self) -> tuple[Lot, ...]:
        """Return every stored lot, in receipt order."""
        return tuple(self._lots.values())

    def lots_at(self, dc_id: str, sku_id: str) -> tuple[Lot, ...]:
        """Return every lot held for `(dc_id, sku_id)`, in receipt order."""
        return tuple(
            lot
            for lot in self._lots.values()
            if lot.dc_id == dc_id and lot.sku_id == sku_id
        )

    def remember_po_allocations(
        self, po_id: str, allocations: Sequence[LotAllocation]
    ) -> None:
        """Remember which lots a FEFO reservation consumed, for a later release."""
        self._po_allocations[po_id] = tuple(allocations)

    def has_po_allocations(self, po_id: str) -> bool:
        """Report whether `po_id` was reserved against lots (a FEFO PO)."""
        return bool(self._po_allocations.get(po_id))

    def po_allocations(self, po_id: str) -> tuple[LotAllocation, ...]:
        """Return the lot allocations currently remembered for `po_id`."""
        return self._po_allocations.get(po_id, ())

    def dispatch_po(self, po_id: str) -> None:
        """Move a dispatched FEFO PO's allocated EACH from reserved to in-transit.

        Every allocated lot keeps its identity: the remembered allocations are
        still needed when the store receipt lands, so they are not forgotten.
        A PO with no lot allocations (a plain stock reserve) is a no-op.
        """
        for allocation in self._po_allocations.get(po_id, ()):
            lot = self.require(allocation.lot_id)
            self.replace(
                replace(
                    lot,
                    reserved_each=lot.reserved_each - allocation.quantity_each,
                    in_transit_each=lot.in_transit_each + allocation.quantity_each,
                )
            )

    def receive_po(self, po_id: str, store_id: str) -> None:
        """Land a received FEFO PO's in-transit EACH on a store's on-hand balance.

        The PO's allocations are consumed here: once the stock sits at the store
        it can no longer be reserved, released or repicked.
        """
        allocations = self._po_allocations.pop(po_id, ())
        for allocation in allocations:
            lot = self.require(allocation.lot_id)
            landed = lot.with_store_quantity(
                store_id, lot.store_quantity(store_id) + allocation.quantity_each
            )
            self.replace(
                replace(
                    landed,
                    in_transit_each=lot.in_transit_each - allocation.quantity_each,
                )
            )

    def release_po_allocations(self, po_id: str) -> int:
        """Return every lot allocation of `po_id` from reserved to available.

        Returns the total EACH restored; a non-FEFO PO has no allocations, so
        the release is a no-op returning zero.
        """
        allocations = self._po_allocations.pop(po_id, ())
        restored = 0
        for allocation in allocations:
            lot = self.require(allocation.lot_id)
            self.replace(
                replace(
                    lot,
                    available_each=lot.available_each + allocation.quantity_each,
                    reserved_each=lot.reserved_each - allocation.quantity_each,
                )
            )
            restored += allocation.quantity_each
        return restored

    def short_pick_po_allocations(self, po_id: str, shorted_each: int) -> int:
        """Drop `shorted_each` of a FEFO PO's reserved lots, newest lot first.

        The remembered allocations are consumed in reverse lot order, shrinking
        each lot's `reserved_each` and its recorded allocation together, so a
        later release restores exactly what is still reserved. Returns the EACH
        actually dropped; a non-FEFO PO has no allocations, so the call is a
        no-op returning zero.
        """
        allocations = self._po_allocations.get(po_id, ())
        if not allocations:
            return 0
        remaining = shorted_each
        kept_newest_first: list[LotAllocation] = []
        for allocation in reversed(allocations):
            dropped = min(allocation.quantity_each, remaining)
            remaining -= dropped
            if dropped > 0:
                lot = self.require(allocation.lot_id)
                self.replace(
                    replace(lot, reserved_each=max(0, lot.reserved_each - dropped))
                )
            quantity_each = allocation.quantity_each - dropped
            if quantity_each > 0:
                kept_newest_first.append(
                    replace(allocation, quantity_each=quantity_each)
                )
        self._po_allocations[po_id] = tuple(reversed(kept_newest_first))
        return shorted_each - remaining


class LotService:
    """Receives lots, reserves them FEFO, quarantines expired stock and recalls lots."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        freezes: FreezeRegistry,
        lots: LotBook,
        vendor_packs: VendorPackService,
        order_rules: OrderRulesService,
        clock: BusinessClock,
        outbox: EventOutbox,
        regions: StoreRegionBook,
        lifecycle: LifecycleService,
        rmas: RmaBook,
        currency: CurrencyService,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._freezes = freezes
        self._lots = lots
        self._vendor_packs = vendor_packs
        self._order_rules = order_rules
        self._clock = clock
        self._outbox = outbox
        self._regions = regions
        self._lifecycle = lifecycle
        self._rmas = rmas
        self._currency = currency

    def receive(self, draft: LotReceiptDraft, *, stamp: MovementStamp) -> Lot:
        """Record a lot receipt and credit its EACH into the DC's available stock."""
        if self._lots.exists(draft.lot_id):
            raise duplicate_id("lot", draft.lot_id)
        dc_id, sku_id, sku = self._require_registered(draft.dc_id, draft.sku_id)
        self._require_unfrozen(dc_id, sku_id)
        pack = self._vendor_packs.resolve(sku, draft.supplier_id)
        quantity_each = convert_to_each(pack, draft.quantity, draft.unit)
        self._ledger.record_lot_receipt(
            dc_id, sku_id, quantity_each, meta=stamp.for_entity(draft.lot_id)
        )
        return self._lots.add(
            Lot(
                lot_id=draft.lot_id,
                dc_id=dc_id,
                sku_id=sku_id,
                expiry_date=draft.expiry_date,
                available_each=quantity_each,
                reserved_each=0,
                expired_each=0,
            )
        )

    def reserve_fefo_po(
        self, draft: FefoPoDraft, *, stamp: MovementStamp
    ) -> FefoReservation:
        """Reserve a single-line PO from the earliest-expiring eligible lots.

        Every rule (duplicate PO, registered entities, freeze, credit and eligible
        lot coverage) is checked before any lot, ledger, credit or PO state
        changes, so a rejection is atomic.
        """
        if self._orders.exists(draft.po_id):
            raise duplicate_id("po", draft.po_id)
        store = self._master_data.require_store(draft.store_id)
        dc_id, sku_id, sku = self._require_registered(draft.dc_id, draft.sku_id)
        self._lifecycle.require_active(sku_id)
        self._require_unfrozen(dc_id, sku_id)
        require_store_region_access(
            store.store_id,
            self._regions.region_of(store.store_id),
            self._dc_region(dc_id),
            allow_cross_region=draft.allow_cross_region,
        )
        # Both dates are resolved before anything is written: an omitted
        # `as_of_date` falls back to the business clock, and an omitted TTL
        # leaves the reservation with no expiry at all.
        as_of_date = resolve_as_of_date(self._clock, draft.as_of_date)
        expires_at = self._clock.expires_at(draft.ttl_days)
        quantity_each = convert_to_each(sku_pack(sku), draft.quantity, draft.unit)
        require_exact_multiple(
            quantity_each,
            self._order_rules.order_multiple_each(sku_id),
            "quantity_each",
        )
        # A FEFO reservation has no supplier dimension of its own, so its whole
        # cost is priced and charged against the SKU's registered supplier.
        money = self._currency.money_for(store.store_id, stamp.occurred_at)
        prices = self._currency.unit_prices(
            ((sku_id, sku.supplier_id),),
            currency=money.currency,
            explicit_unit_price=draft.unit_price,
        )
        unit_price = prices[(sku_id, sku.supplier_id)]
        lines = (
            PoLine(
                sku_id=sku_id,
                quantity_each=quantity_each,
                supplier_id=sku.supplier_id,
                unit_price=unit_price,
            ),
        )
        original_total_cost = quantity_each * unit_price
        total_cost = money.base_amount(original_total_cost)
        charges = base_charges(supplier_charges(lines), money.fx_rate_ppm)
        self._credit.require_charges(store, charges)
        allocations = self._allocate_fefo(
            dc_id, sku_id, quantity_each, as_of_date
        )
        self._ledger.record_reservations_by_line(
            dc_id,
            [(sku_id, allocation.quantity_each) for allocation in allocations],
            meta=stamp.for_entity(draft.po_id),
        )
        for allocation in allocations:
            self._reserve_lot(allocation)
        self._credit.charge_all(store.store_id, charges)
        self._orders.add(
            PurchaseOrder(
                po_id=draft.po_id,
                store_id=store.store_id,
                dc_id=dc_id,
                status=PO_STATUS_RESERVED,
                total_cost=total_cost,
                lines=lines,
                expires_at=expires_at,
                credit_charges=charges,
                money=money,
                original_total_cost=original_total_cost,
            )
        )
        self._lots.remember_po_allocations(draft.po_id, allocations)
        self._outbox.append(
            event_type=EVENT_PO_RESERVED,
            entity_id=draft.po_id,
            store_id=store.store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
        )
        return FefoReservation(
            po_id=draft.po_id,
            store_id=store.store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            status=PO_STATUS_RESERVED,
            total_cost=total_cost,
            quantity_each=quantity_each,
            lot_allocations=allocations,
            expires_at=expires_at,
        )

    def quarantine_expired_lots(
        self, draft: ExpiryQuarantineDraft, *, stamp: MovementStamp
    ) -> ExpiryQuarantine:
        """Write every expired lot's remaining stock off to `LOSS:EXPIRED`.

        Each lot's write-off is its own movement and carries its own lot id as
        its causal reference, so a quarantine stays traceable lot by lot.
        """
        dc_id, sku_id, _ = self._require_registered(draft.dc_id, draft.sku_id)
        as_of_date = resolve_as_of_date(self._clock, draft.as_of_date)
        expired = tuple(
            sorted(
                (
                    lot
                    for lot in self._lots.lots_at(dc_id, sku_id)
                    if is_expired(lot, as_of_date)
                    and lot.available_each > 0
                    and lot.status == LOT_STATUS_ACTIVE
                ),
                key=lambda lot: lot.lot_id,
            )
        )
        quarantined = tuple(
            QuarantinedLot(lot_id=lot.lot_id, quarantined_each=lot.available_each)
            for lot in expired
        )
        self._ledger.record_expiry_quarantine(
            dc_id,
            [(sku_id, entry.quarantined_each) for entry in quarantined],
            meta=[stamp.for_entity(entry.lot_id) for entry in quarantined],
        )
        for lot, entry in zip(expired, quarantined):
            self._lots.replace(
                replace(
                    lot,
                    available_each=0,
                    expired_each=lot.expired_each + entry.quarantined_each,
                )
            )
        return ExpiryQuarantine(
            dc_id=dc_id,
            sku_id=sku_id,
            as_of_date=as_of_date,
            quarantined_each=sum(entry.quarantined_each for entry in quarantined),
            lots=quarantined,
        )

    # -- lot identity & recall ---------------------------------------------
    def get_trace(self, lot_id: str) -> LotTrace:
        """Report one lot's current location breakdown, echelon by echelon."""
        lot = self._lots.require(lot_id)
        return LotTrace(
            lot_id=lot.lot_id,
            dc_id=lot.dc_id,
            sku_id=lot.sku_id,
            expiry_date=lot.expiry_date,
            status=lot.status,
            available_each=lot.available_each,
            reserved_each=lot.reserved_each,
            in_transit_each=lot.in_transit_each,
            store_on_hand_each=lot.store_on_hand_each,
            quarantined_each=lot.quarantined_each,
            expired_each=lot.expired_each,
            store_balances=lot.store_breakdown(),
        )

    def recall_lot(
        self, draft: LotRecallDraft, *, stamp: MovementStamp
    ) -> LotRecall:
        """Recall one lot: quarantine its stock and re-pick its reserved POs.

        Every echelon is handled in one pass: the lot's available stock and the
        reserved stock of every `RESERVED` FEFO PO holding it move into the DC's
        QUARANTINE bucket, each affected PO is either re-picked from other
        eligible ACTIVE lots or released and parked `BACKORDERED`, and every
        store holding the lot returns its on-hand into quarantine under a recall
        RMA. In-transit stock stays in transit (flagged in the outcome) until its
        store receipt lands, and one `LOT_RECALLED` event is published.
        """
        lot = self._lots.require(draft.lot_id)
        if lot.status not in RECALLABLE_LOT_STATUSES:
            raise invalid_state(
                "lot", lot.lot_id, lot.status, RECALLABLE_LOT_STATUSES
            )
        as_of_date = self._clock.now()
        holding_orders = self._reserved_orders_holding(lot)
        self._require_recall_coverage(lot, holding_orders)

        quarantined_available = lot.available_each
        if quarantined_available > 0:
            self._ledger.record_lot_available_quarantine(
                lot.dc_id,
                lot.sku_id,
                quarantined_available,
                meta=stamp.for_entity(lot.lot_id),
            )
            lot = self._lots.replace(
                replace(
                    lot,
                    available_each=0,
                    quarantined_each=lot.quarantined_each + quarantined_available,
                )
            )

        quarantined_reserved = 0
        repicked_pos: list[str] = []
        backordered_pos: list[str] = []
        for order, quantity_each in holding_orders:
            self._ledger.record_lot_reserved_quarantine(
                lot.dc_id,
                lot.sku_id,
                quantity_each,
                meta=stamp.for_entity(lot.lot_id),
            )
            lot = self._lots.replace(
                replace(
                    lot,
                    reserved_each=lot.reserved_each - quantity_each,
                    quarantined_each=lot.quarantined_each + quantity_each,
                )
            )
            quarantined_reserved += quantity_each
            remaining = tuple(
                allocation
                for allocation in self._lots.po_allocations(order.po_id)
                if allocation.lot_id != lot.lot_id
            )
            repicked = self._repick_allocations(
                order, lot, quantity_each, as_of_date, stamp
            )
            if repicked is not None:
                self._lots.remember_po_allocations(
                    order.po_id, _merge_allocations(remaining, repicked)
                )
                repicked_pos.append(order.po_id)
                continue
            self._release_to_available(order, lot, remaining, stamp)
            self._credit.refund_all(order.store_id, order.credit_charges)
            self._orders.replace(
                replace(
                    order,
                    status=PO_STATUS_BACKORDERED,
                    total_cost=0,
                    original_total_cost=0,
                    credit_charges=(),
                )
            )
            backordered_pos.append(order.po_id)

        quarantined_store = 0
        recall_rmas: list[str] = []
        for store_id, quantity_each in lot.store_breakdown():
            self._ledger.record_lot_store_quarantine(
                lot.dc_id,
                store_id,
                lot.sku_id,
                quantity_each,
                meta=stamp.for_entity(lot.lot_id),
            )
            lot = self._lots.replace(
                replace(
                    lot.with_store_quantity(store_id, 0),
                    quarantined_each=lot.quarantined_each + quantity_each,
                )
            )
            recall_rmas.append(
                self._add_recall_rma(lot, store_id, quantity_each, draft.reason)
            )
            quarantined_store += quantity_each

        in_transit_flagged = lot.in_transit_each
        lot = self._lots.replace(replace(lot, status=LOT_STATUS_RECALLED))
        quarantined_now = (
            quarantined_available + quarantined_reserved + quarantined_store
        )
        self._outbox.append(
            event_type=EVENT_LOT_RECALLED,
            entity_id=lot.lot_id,
            dc_id=lot.dc_id,
            sku_id=lot.sku_id,
            quantity_each=quarantined_now,
            amount=0,
        )
        return LotRecall(
            lot_id=lot.lot_id,
            quarantined_available_each=quarantined_available,
            quarantined_reserved_each=quarantined_reserved,
            quarantined_store_each=quarantined_store,
            in_transit_flagged_each=in_transit_flagged,
            repicked_pos=tuple(repicked_pos),
            backordered_pos=tuple(backordered_pos),
            recall_rmas=tuple(recall_rmas),
        )

    # -- internals ---------------------------------------------------------
    def _require_registered(self, dc_id: str, sku_id: str) -> tuple[str, str, Sku]:
        """Resolve a registered `(dc_id, sku_id)` location and its SKU record."""
        dc = self._master_data.require_dc(dc_id)
        sku = self._master_data.require_sku(sku_id)
        return dc.dc_id, sku.sku_id, sku

    def _require_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject a location that a pending reconciliation has frozen."""
        if self._freezes.is_frozen(dc_id, sku_id):
            raise location_frozen(dc_id, sku_id)

    def _dc_region(self, dc_id: str) -> str:
        """Return the registered region of `dc_id`, for the regional access rule."""
        return self._master_data.require_dc(dc_id).region

    def _reserved_orders_holding(
        self, lot: Lot
    ) -> tuple[tuple[PurchaseOrder, int], ...]:
        """List the `RESERVED` FEFO POs holding `lot`, with their EACH from it."""
        holdings: list[tuple[PurchaseOrder, int]] = []
        for order in self._orders.reserved_orders():
            quantity_each = sum(
                allocation.quantity_each
                for allocation in self._lots.po_allocations(order.po_id)
                if allocation.lot_id == lot.lot_id
            )
            if quantity_each > 0:
                holdings.append((order, quantity_each))
        return tuple(holdings)

    def _require_recall_coverage(
        self, lot: Lot, holding_orders: Sequence[tuple[PurchaseOrder, int]]
    ) -> None:
        """Fail unless every bucket the recall draws from covers its move."""
        self._require_bucket_coverage(
            dc_available_bucket(lot.dc_id), lot.sku_id, lot.available_each
        )
        self._require_bucket_coverage(
            dc_reserved_bucket(lot.dc_id),
            lot.sku_id,
            sum(quantity_each for _, quantity_each in holding_orders),
        )
        for store_id, quantity_each in lot.store_breakdown():
            self._require_bucket_coverage(
                store_on_hand_bucket(store_id), lot.sku_id, quantity_each
            )

    def _require_bucket_coverage(
        self, bucket: str, sku_id: str, quantity_each: int
    ) -> None:
        """Fail with `INSUFFICIENT_STOCK` unless `bucket` covers `quantity_each`."""
        available = self._ledger.balance(bucket, sku_id)
        if available < quantity_each:
            raise insufficient_stock(bucket, sku_id, available, quantity_each)

    def _repick_allocations(
        self,
        order: PurchaseOrder,
        recalled: Lot,
        quantity_each: int,
        as_of_date: str | None,
        stamp: MovementStamp,
    ) -> tuple[LotAllocation, ...] | None:
        """Re-pick `quantity_each` from other eligible ACTIVE lots, or report short.

        Nothing is written unless the other lots cover the whole quantity, so an
        insufficient re-pick leaves the PO to its caller's backorder path.
        """
        candidates = tuple(
            candidate
            for candidate in self._lots.lots_at(order.dc_id, recalled.sku_id)
            if candidate.lot_id != recalled.lot_id
            and is_allocatable(candidate, as_of_date)
        )
        allocations = allocate_fefo(candidates, quantity_each)
        if sum(allocation.quantity_each for allocation in allocations) < quantity_each:
            return None
        self._ledger.record_reservations_by_line(
            order.dc_id,
            [(recalled.sku_id, allocation.quantity_each) for allocation in allocations],
            meta=stamp.for_entity(order.po_id),
        )
        for allocation in allocations:
            self._reserve_lot(allocation)
        return allocations

    def _release_to_available(
        self,
        order: PurchaseOrder,
        recalled: Lot,
        allocations: Sequence[LotAllocation],
        stamp: MovementStamp,
    ) -> None:
        """Release a PO's remaining non-recalled lot allocations back to AVAILABLE."""
        released_each = sum(allocation.quantity_each for allocation in allocations)
        if released_each > 0:
            self._ledger.record_reservation_release(
                order.dc_id,
                [(recalled.sku_id, released_each)],
                LOT_RECALL_MOVEMENT_PREFIX,
                meta=stamp.for_entity(order.po_id),
            )
        self._lots.remember_po_allocations(order.po_id, allocations)
        self._lots.release_po_allocations(order.po_id)

    def _add_recall_rma(
        self, lot: Lot, store_id: str, quantity_each: int, reason: str
    ) -> str:
        """Create the recall RMA one store's quarantined lot stock is parked under."""
        rma = self._rmas.add(
            Rma(
                rma_id=f"{RECALL_RMA_PREFIX}-{lot.lot_id}-{store_id}",
                store_id=store_id,
                dc_id=lot.dc_id,
                sku_id=lot.sku_id,
                quantity_each=quantity_each,
                total_credit=0,
                reason=reason,
                status=RMA_STATUS_IN_QUARANTINE,
            )
        )
        return rma.rma_id

    def _allocate_fefo(
        self, dc_id: str, sku_id: str, quantity_each: int, as_of_date: str
    ) -> tuple[LotAllocation, ...]:
        """Plan the FEFO allocations, failing when eligible lot stock is short."""
        eligible = tuple(
            lot
            for lot in self._lots.lots_at(dc_id, sku_id)
            if is_allocatable(lot, as_of_date)
        )
        allocations = allocate_fefo(eligible, quantity_each)
        allocated_each = sum(allocation.quantity_each for allocation in allocations)
        if allocated_each < quantity_each:
            raise insufficient_stock(
                dc_available_bucket(dc_id), sku_id, allocated_each, quantity_each
            )
        return allocations

    def _reserve_lot(self, allocation: LotAllocation) -> None:
        """Move one allocation out of a lot's available stock into its reserved."""
        lot = self._lots.require(allocation.lot_id)
        self._lots.replace(
            replace(
                lot,
                available_each=lot.available_each - allocation.quantity_each,
                reserved_each=lot.reserved_each + allocation.quantity_each,
            )
        )


def _merge_allocations(
    remaining: Sequence[LotAllocation], repicked: Sequence[LotAllocation]
) -> tuple[LotAllocation, ...]:
    """Merge two allocation groups into one FEFO-ordered entry per lot."""
    totals: dict[str, LotAllocation] = {}
    for allocation in (*remaining, *repicked):
        existing = totals.get(allocation.lot_id)
        if existing is None:
            totals[allocation.lot_id] = allocation
        else:
            totals[allocation.lot_id] = replace(
                existing,
                quantity_each=existing.quantity_each + allocation.quantity_each,
            )
    return tuple(
        sorted(totals.values(), key=lambda entry: (entry.expiry_date, entry.lot_id))
    )
