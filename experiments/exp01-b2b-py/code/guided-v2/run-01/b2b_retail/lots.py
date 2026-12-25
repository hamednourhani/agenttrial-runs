"""Lot-level expiry tracking, FEFO reservation, and expired-stock quarantine.

DC stock may be tracked in lots carrying an ISO expiry date. A lot is **expired**
on an ``as_of_date`` when its expiry date is on or before that date; only a lot
with a strictly later expiry date is **eligible** to be reserved. ``receive_lot``
books a new lot into ``DC:<dc>:AVAILABLE``, ``reserve_fefo_po`` consumes eligible
lots earliest-expiry-first (ties by ``lot_id``) in one atomic transaction, and
``quarantine_expired_lots`` writes expired on-hand stock off to ``LOSS:EXPIRED``.

A lot also carries its whole lifecycle: every EACH it received is in exactly one
of ``available_each``, ``reserved_each``, ``in_transit_each``, the per-store
``store_balances``, ``quarantined_each`` or ``expired_each``, so a dispatch,
store receipt or recall only ever moves quantity between those locations.
Recalled lots (``status == "RECALLED"``) are never eligible for allocation again.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from .business_clock import BusinessClock, parse_ttl_days, ttl_expires_at
from .credit import CreditBook, CreditCharge
from .currency import base_charges
from .errors import DomainError
from .ledger import (
    EXTERNAL_VENDOR_BUCKET,
    LOSS_EXPIRED_BUCKET,
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef, Sku
from .order_rules import OrderRulesBook, assert_whole_multiple
from .outbox import EVENT_PO_RESERVED, EventOutbox
from .price_lists import PricingService
from .purchase_orders import (
    PO_STATUS_RESERVED,
    LotReservation,
    PurchaseOrder,
    PurchaseOrderBook,
    po_line,
    record_order_event,
)
from .reconciliation import FreezeBook
from .regions import (
    StoreRegionBook,
    assert_dc_in_store_region,
    parse_allow_cross_region,
)
from .sku_lifecycle import SkuLifecycleBook
from .uom import UOM_UNITS, convert_to_each
from .vendor_packs import VendorPackBook, request_supplier_id
from .validation import (
    optional_int,
    optional_iso_date,
    require_choice,
    require_int,
    require_iso_date,
    require_non_empty_str,
)


def is_expired(expiry_date: str, as_of_date: str) -> bool:
    """Return True when a lot expiring on ``expiry_date`` is expired as of ``as_of_date``.

    Both dates are validated strict ``YYYY-MM-DD`` strings, so lexicographic
    order is identical to calendar order.
    """
    return expiry_date <= as_of_date


LOT_STATUS_ACTIVE = "ACTIVE"
LOT_STATUS_RECALLED = "RECALLED"


def lot_receive_movement_id(lot_id: str) -> str:
    """Return the deterministic ledger movement id of a lot receipt."""
    return f"LOT:{lot_id}:RECEIVE"


def lot_quarantine_movement_id(lot_id: str) -> str:
    """Return the deterministic ledger movement id of a lot quarantine."""
    return f"LOT:{lot_id}:QUARANTINE"


def fefo_movement_id(po_id: str, lot_index: int) -> str:
    """Return the deterministic, per-consumed-lot ledger movement id of a FEFO PO."""
    return f"FEFO:{po_id}:{lot_index}"


@dataclass(frozen=True)
class LotStoreBalance:
    """The EACH quantity of one lot sitting on-hand at one store."""

    store_id: str
    quantity_each: int


def _store_balances_shifted(
    balances: Sequence[LotStoreBalance], store_id: str, delta: int
) -> tuple[LotStoreBalance, ...]:
    """Return ``balances`` with ``delta`` applied to ``store_id``.

    The breakdown is always sorted by ``store_id`` and never carries a zero
    balance, which makes the serialized ``store_breakdown`` a direct projection
    of it.
    """
    totals: dict[str, int] = {
        balance.store_id: balance.quantity_each for balance in balances
    }
    totals[store_id] = totals.get(store_id, 0) + delta
    return tuple(
        LotStoreBalance(store_id=key, quantity_each=quantity_each)
        for key, quantity_each in sorted(totals.items())
        if quantity_each > 0
    )


@dataclass(frozen=True)
class Lot:
    """An immutable lot of one SKU at one DC, all quantities denominated in EACH.

    Every EACH received into the lot is always in exactly one of its locations:
    ``available_each``, ``reserved_each``, ``in_transit_each``, the summed
    ``store_balances`` (``store_on_hand_each``), ``quarantined_each`` or
    ``expired_each``. ``status`` is ``ACTIVE`` until ``recall_lot`` marks the
    lot ``RECALLED``, after which it is never allocated again.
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
    store_balances: tuple[LotStoreBalance, ...] = ()
    status: str = LOT_STATUS_ACTIVE

    @property
    def store_on_hand_each(self) -> int:
        """Return the total EACH of this lot held on-hand across every store."""
        return sum(balance.quantity_each for balance in self.store_balances)

    @property
    def is_recalled(self) -> bool:
        """Return True once ``recall_lot`` has recalled this lot."""
        return self.status == LOT_STATUS_RECALLED

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "expired_each": self.expired_each,
        }

    def with_reserved(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from available to reserved."""
        return replace(
            self,
            available_each=self.available_each - quantity_each,
            reserved_each=self.reserved_each + quantity_each,
        )

    def with_released(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from reserved back to available."""
        return replace(
            self,
            available_each=self.available_each + quantity_each,
            reserved_each=self.reserved_each - quantity_each,
        )

    def with_quarantined(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from available to expired."""
        return replace(
            self,
            available_each=self.available_each - quantity_each,
            expired_each=self.expired_each + quantity_each,
        )

    def with_dispatched(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from reserved to in-transit."""
        return replace(
            self,
            reserved_each=self.reserved_each - quantity_each,
            in_transit_each=self.in_transit_each + quantity_each,
        )

    def with_store_received(self, store_id: str, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from in-transit into ``store_id``."""
        return replace(
            self,
            in_transit_each=self.in_transit_each - quantity_each,
            store_balances=_store_balances_shifted(
                self.store_balances, store_id, quantity_each
            ),
        )

    def with_available_quarantined(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from available to quarantine."""
        return replace(
            self,
            available_each=self.available_each - quantity_each,
            quarantined_each=self.quarantined_each + quantity_each,
        )

    def with_reserved_quarantined(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from reserved to quarantine."""
        return replace(
            self,
            reserved_each=self.reserved_each - quantity_each,
            quarantined_each=self.quarantined_each + quantity_each,
        )

    def with_store_quarantined(self, store_id: str, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` moved from ``store_id`` into quarantine."""
        return replace(
            self,
            quarantined_each=self.quarantined_each + quantity_each,
            store_balances=_store_balances_shifted(
                self.store_balances, store_id, -quantity_each
            ),
        )

    def with_recalled(self) -> Lot:
        """Return a copy marked ``RECALLED``: never allocated again."""
        return replace(self, status=LOT_STATUS_RECALLED)

    def with_available_removed(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` of available stock written off."""
        return replace(self, available_each=self.available_each - quantity_each)

    def with_reserved_removed(self, quantity_each: int) -> Lot:
        """Return a copy with ``quantity_each`` of reserved stock written off."""
        return replace(self, reserved_each=self.reserved_each - quantity_each)


def fefo_order_key(lot: Lot) -> tuple[str, str]:
    """Return the FEFO consumption order key: earliest expiry, then ``lot_id``."""
    return (lot.expiry_date, lot.lot_id)


class LotBook:
    """Per-instance registry of lots, keyed by the globally unique ``lot_id``."""

    def __init__(self) -> None:
        self._lots: dict[str, Lot] = {}

    def has(self, lot_id: str) -> bool:
        return lot_id in self._lots

    def add(self, lot: Lot) -> Lot:
        if lot.lot_id in self._lots:
            raise DomainError("CONFLICT", f"Lot '{lot.lot_id}' already exists.")
        self._lots[lot.lot_id] = lot
        return lot

    def get(self, lot_id: str) -> Lot:
        lot = self._lots.get(lot_id)
        if lot is None:
            raise DomainError("NOT_FOUND", f"Unknown lot: '{lot_id}'.")
        return lot

    def replace(self, lot: Lot) -> None:
        """Store ``lot`` in place of the existing version with the same id."""
        if lot.lot_id not in self._lots:
            raise DomainError("NOT_FOUND", f"Unknown lot: '{lot.lot_id}'.")
        self._lots[lot.lot_id] = lot

    def all_lots(self) -> tuple[Lot, ...]:
        """Return every stored lot, in registration order."""
        return tuple(self._lots.values())

    def restored(self, reservations: Sequence[LotReservation]) -> tuple[Lot, ...]:
        """Return the lot versions that releasing ``reservations`` restores."""
        return tuple(
            self.get(reservation.lot_id).with_released(reservation.quantity_each)
            for reservation in reservations
        )

    def dispatched(self, reservations: Sequence[LotReservation]) -> tuple[Lot, ...]:
        """Return the lot versions that dispatching ``reservations`` puts in transit."""
        return tuple(
            self.get(lot_id).with_dispatched(quantity_each)
            for lot_id, quantity_each in _reservation_totals(reservations).items()
        )

    def stored(
        self, store_id: str, reservations: Sequence[LotReservation]
    ) -> tuple[Lot, ...]:
        """Return the lot versions receiving ``reservations`` into ``store_id``."""
        return tuple(
            self.get(lot_id).with_store_received(store_id, quantity_each)
            for lot_id, quantity_each in _reservation_totals(reservations).items()
        )

    def apply(self, lots: Sequence[Lot]) -> None:
        """Store each of ``lots`` in place of the version carrying its id."""
        for lot in lots:
            self.replace(lot)

    def lots_at(
        self, dc_id: str, sku_id: str, as_of_date: str | None = None
    ) -> tuple[Lot, ...]:
        """Return lots of ``(dc_id, sku_id)`` with stock on hand, in FEFO order.

        When ``as_of_date`` is given, lots already expired on that date are
        omitted; without it every lot holding stock is reported. Recalled lots
        are never reported: they may not be allocated again.
        """
        return tuple(
            sorted(
                (
                    lot
                    for lot in self._with_stock_at(dc_id, sku_id)
                    if as_of_date is None
                    or not is_expired(lot.expiry_date, as_of_date)
                ),
                key=fefo_order_key,
            )
        )

    def eligible_at(
        self, dc_id: str, sku_id: str, as_of_date: str
    ) -> tuple[Lot, ...]:
        """Return reserve-eligible lots of ``(dc_id, sku_id)`` in FEFO order."""
        return self.lots_at(dc_id, sku_id, as_of_date)

    def expired_at(
        self, dc_id: str, sku_id: str, as_of_date: str
    ) -> tuple[Lot, ...]:
        """Return expired lots of ``(dc_id, sku_id)`` with stock on hand, by ``lot_id``."""
        return tuple(
            sorted(
                (
                    lot
                    for lot in self._with_stock_at(dc_id, sku_id)
                    if is_expired(lot.expiry_date, as_of_date)
                ),
                key=lambda lot: lot.lot_id,
            )
        )

    def _with_stock_at(self, dc_id: str, sku_id: str) -> list[Lot]:
        """Return every allocatable lot of ``(dc_id, sku_id)`` with available stock."""
        return [
            lot
            for lot in self._lots.values()
            if lot.dc_id == dc_id
            and lot.sku_id == sku_id
            and not lot.is_recalled
            and lot.available_each > 0
        ]


def _reservation_totals(reservations: Sequence[LotReservation]) -> dict[str, int]:
    """Sum ``reservations`` per ``lot_id``, in first-seen order."""
    totals: dict[str, int] = {}
    for reservation in reservations:
        totals[reservation.lot_id] = (
            totals.get(reservation.lot_id, 0) + reservation.quantity_each
        )
    return totals


@dataclass(frozen=True)
class LotReceipt:
    """Validated ``receive_lot`` request, quantity converted to EACH.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    lot_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    expiry_date: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class FefoPoRequest:
    """Validated ``reserve_fefo_po`` request, quantity converted to EACH.

    ``as_of_date`` is ``None`` when the request omitted it, meaning "today"
    comes from the business clock; ``ttl_days`` is the optional reservation
    lifetime, measured from that same business date. ``occurred_at`` is the
    movement business date the request named, or ``None`` for the clock date.
    ``allow_cross_region`` lifts the region restriction of a store that has
    one assigned. ``unit_price`` is the optional explicit per-EACH price in the
    store's currency; without one the SKU's supplier price list prices the
    order.
    """

    po_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    unit_price: int | None
    as_of_date: str | None
    ttl_days: int | None = None
    occurred_at: str | None = None
    allow_cross_region: bool = False


@dataclass(frozen=True)
class QuarantineScope:
    """Validated ``quarantine_expired_lots`` request fields.

    ``as_of_date`` is ``None`` when the request omitted it, meaning the current
    business clock date is used. ``occurred_at`` is the movement business date
    the request named, or ``None`` for the clock date.
    """

    dc_id: str
    sku_id: str
    as_of_date: str | None
    occurred_at: str | None = None


@dataclass(frozen=True)
class LotAllocation:
    """The EACH quantity reserved from one consumed lot."""

    lot_id: str
    expiry_date: str
    quantity_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "quantity_each": self.quantity_each,
        }


@dataclass(frozen=True)
class FefoReservation:
    """An immutable outcome of a FEFO reservation, allocations in consumption order."""

    po_id: str
    store_id: str
    dc_id: str
    sku_id: str
    status: str
    total_cost: int
    quantity_each: int
    lot_allocations: tuple[LotAllocation, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "quantity_each": self.quantity_each,
            "lot_allocations": [
                allocation.as_dict() for allocation in self.lot_allocations
            ],
        }


@dataclass(frozen=True)
class QuarantinedLot:
    """The EACH quantity written off from one expired lot."""

    lot_id: str
    quarantined_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "quarantined_each": self.quarantined_each,
        }


@dataclass(frozen=True)
class QuarantineReport:
    """Outcome of quarantining the expired lots of one ``(dc_id, sku_id)`` pair."""

    dc_id: str
    sku_id: str
    as_of_date: str
    lots: tuple[QuarantinedLot, ...]

    @property
    def quarantined_each(self) -> int:
        """Return the total EACH quantity moved to ``LOSS:EXPIRED``."""
        return sum(lot.quarantined_each for lot in self.lots)

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "quarantined_each": self.quarantined_each,
            "lots": [lot.as_dict() for lot in self.lots],
        }


def parse_lot_receipt(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    request: dict[str, Any],
) -> LotReceipt:
    """Validate the fields of a ``receive_lot`` request (registration aside)."""
    lot_id = require_non_empty_str(request, "lot_id")
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    quantity = require_int(request, "quantity", minimum=1)
    unit = require_choice(request, "unit", UOM_UNITS)
    expiry_date = require_iso_date(request, "expiry_date")
    sku = catalog.get_sku(sku_id)
    pack = packs.resolve(sku, request_supplier_id(request))
    return LotReceipt(
        lot_id=lot_id,
        dc_id=dc_id,
        sku_id=sku.sku_id,
        quantity_each=convert_to_each(pack, quantity, unit),
        expiry_date=expiry_date,
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


def parse_fefo_po_request(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> FefoPoRequest:
    """Validate the fields of a ``reserve_fefo_po`` request (registration aside)."""
    po_id = require_non_empty_str(request, "po_id")
    store_id = require_non_empty_str(request, "store_id")
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    quantity = require_int(request, "quantity", minimum=1)
    unit = require_choice(request, "unit", UOM_UNITS)
    unit_price = optional_int(request, "unit_price", minimum=0)
    as_of_date = optional_iso_date(request, "as_of_date")
    sku = catalog.get_sku(sku_id)
    return FefoPoRequest(
        po_id=po_id,
        store_id=store_id,
        dc_id=dc_id,
        sku_id=sku.sku_id,
        quantity_each=convert_to_each(sku, quantity, unit),
        unit_price=unit_price,
        as_of_date=as_of_date,
        ttl_days=parse_ttl_days(request),
        occurred_at=optional_iso_date(request, "occurred_at"),
        allow_cross_region=parse_allow_cross_region(request),
    )


def parse_quarantine_scope(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> QuarantineScope:
    """Validate the fields of a ``quarantine_expired_lots`` request."""
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    as_of_date = optional_iso_date(request, "as_of_date")
    catalog.get_dc(dc_id)
    sku = catalog.get_sku(sku_id)
    return QuarantineScope(
        dc_id=dc_id,
        sku_id=sku.sku_id,
        as_of_date=as_of_date,
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


def _consume_fefo(
    lots: Sequence[Lot], quantity_each: int
) -> tuple[tuple[LotAllocation, ...], int]:
    """Greedily take ``quantity_each`` from ``lots`` in order.

    Returns the allocations made and the EACH quantity still uncovered (0 when
    the lots fully cover the request); the single FEFO consumption rule shared
    by ``allocate_fefo`` and the recall re-pick planner.
    """
    remaining = quantity_each
    allocations: list[LotAllocation] = []
    for lot in lots:
        if remaining == 0:
            break
        take = min(lot.available_each, remaining)
        if take <= 0:
            continue
        allocations.append(
            LotAllocation(
                lot_id=lot.lot_id,
                expiry_date=lot.expiry_date,
                quantity_each=take,
            )
        )
        remaining -= take
    return tuple(allocations), remaining


def plan_fefo(
    lots: Sequence[Lot], quantity_each: int
) -> tuple[LotAllocation, ...] | None:
    """Return the FEFO allocations covering ``quantity_each``, or ``None`` when short."""
    allocations, shortfall = _consume_fefo(lots, quantity_each)
    return None if shortfall > 0 else allocations


def allocate_fefo(
    lots: Sequence[Lot], quantity_each: int
) -> tuple[LotAllocation, ...]:
    """Allocate ``quantity_each`` from ``lots`` in the given (FEFO) order.

    Raises ``INSUFFICIENT_STOCK`` when the lots cannot cover the full quantity.
    """
    allocations, shortfall = _consume_fefo(lots, quantity_each)
    if shortfall > 0:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"Eligible lots cannot cover {quantity_each} EACH "
            f"({shortfall} EACH short).",
        )
    return allocations


class LotService:
    """Records lots, reserves them FEFO for POs, and quarantines expired stock."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        freezes: FreezeBook,
        lots: LotBook,
        regions: StoreRegionBook,
        rules: OrderRulesBook,
        lifecycle: SkuLifecycleBook,
        clock: BusinessClock,
        outbox: EventOutbox,
        pricing: PricingService,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._freezes = freezes
        self._lots = lots
        self._regions = regions
        self._rules = rules
        self._lifecycle = lifecycle
        self._clock = clock
        self._outbox = outbox
        self._pricing = pricing

    def receive(self, receipt: LotReceipt) -> Lot:
        """Book a new lot into ``DC:<dc>:AVAILABLE`` from the external vendor."""
        if self._lots.has(receipt.lot_id):
            raise DomainError(
                "CONFLICT", f"Lot '{receipt.lot_id}' already exists."
            )
        self._catalog.get_dc(receipt.dc_id)
        self._freezes.assert_not_frozen(receipt.dc_id, receipt.sku_id)
        self._ledger.record(
            movement_id=lot_receive_movement_id(receipt.lot_id),
            from_bucket=EXTERNAL_VENDOR_BUCKET,
            to_bucket=dc_available_bucket(receipt.dc_id),
            sku_id=receipt.sku_id,
            quantity_each=receipt.quantity_each,
            occurred_at=self._clock.date_or_clock(receipt.occurred_at),
            cause_ref=CauseRef(op="receive_lot", id=receipt.lot_id),
        )
        return self._lots.add(
            Lot(
                lot_id=receipt.lot_id,
                dc_id=receipt.dc_id,
                sku_id=receipt.sku_id,
                expiry_date=receipt.expiry_date,
                available_each=receipt.quantity_each,
                reserved_each=0,
                expired_each=0,
            )
        )

    def reserve_fefo(self, request: FefoPoRequest) -> FefoReservation:
        """Reserve one SKU for a store from eligible lots, all-or-nothing.

        ``quantity_each`` must be a whole multiple of the SKU's order multiple;
        the individual lots consumed to satisfy it need not be. The order is
        priced in the store's currency (explicit ``unit_price``, else the price
        list of the SKU's supplier) and charged in the base currency at the FX
        rate locked now.
        """
        if self._orders.has(request.po_id):
            raise DomainError(
                "CONFLICT",
                f"Purchase order '{request.po_id}' already exists.",
            )
        store = self._catalog.get_store(request.store_id)
        self._catalog.get_dc(request.dc_id)
        assert_dc_in_store_region(
            self._catalog,
            self._regions,
            store_id=request.store_id,
            dc_id=request.dc_id,
            allow_cross_region=request.allow_cross_region,
        )
        sku = self._catalog.get_sku(request.sku_id)
        self._lifecycle.assert_not_discontinued(sku.sku_id)
        as_of_date = self._clock.as_of_date(request.as_of_date)
        expires_at = ttl_expires_at(self._clock, request.ttl_days)
        assert_whole_multiple(
            request.quantity_each,
            self._rules.order_multiple_for(request.sku_id),
            label=f"Quantity of sku '{request.sku_id}'",
        )
        self._freezes.assert_not_frozen(request.dc_id, request.sku_id)
        unit_price = self._unit_price(request, sku)
        pricing = self._pricing.pricing_for(
            request.store_id,
            request.quantity_each * unit_price,
            request.occurred_at,
        )
        charges = base_charges(
            (
                CreditCharge(
                    supplier_id=sku.supplier_id,
                    amount=request.quantity_each * unit_price,
                ),
            ),
            pricing.fx_rate_ppm,
        )
        self._credit.assert_can_charge_all(store, charges)
        allocations = allocate_fefo(
            self._lots.eligible_at(request.dc_id, request.sku_id, as_of_date),
            request.quantity_each,
        )
        self._record_fefo_movements(
            request,
            allocations,
            self._clock.date_or_clock(request.occurred_at),
        )
        for allocation in allocations:
            lot = self._lots.get(allocation.lot_id)
            self._lots.replace(lot.with_reserved(allocation.quantity_each))
        self._credit.charge_all(store, charges)
        order = PurchaseOrder(
            po_id=request.po_id,
            store_id=request.store_id,
            dc_id=request.dc_id,
            status=PO_STATUS_RESERVED,
            pricing=pricing,
            lines=(
                po_line(
                    request.sku_id,
                    request.quantity_each,
                    sku.supplier_id,
                    unit_price,
                ),
            ),
            expires_at=expires_at,
            credit_charges=charges,
            lot_reservations=tuple(
                LotReservation(
                    lot_id=allocation.lot_id,
                    quantity_each=allocation.quantity_each,
                )
                for allocation in allocations
            ),
        )
        self._orders.add(order)
        record_order_event(
            self._outbox,
            EVENT_PO_RESERVED,
            order,
            quantity_each=request.quantity_each,
            amount=order.total_cost,
        )
        return FefoReservation(
            po_id=request.po_id,
            store_id=request.store_id,
            dc_id=request.dc_id,
            sku_id=request.sku_id,
            status=PO_STATUS_RESERVED,
            total_cost=order.total_cost,
            quantity_each=request.quantity_each,
            lot_allocations=allocations,
        )

    def _unit_price(self, request: FefoPoRequest, sku: Sku) -> int:
        """Return the explicit price of ``request``, else its price list price."""
        if request.unit_price is not None:
            return request.unit_price
        return self._pricing.price_for(
            sku.sku_id,
            sku.supplier_id,
            self._pricing.currency_for(request.store_id),
        )

    def quarantine_expired(self, scope: QuarantineScope) -> QuarantineReport:
        """Move every expired lot's remaining available stock to ``LOSS:EXPIRED``."""
        self._catalog.get_dc(scope.dc_id)
        self._catalog.get_sku(scope.sku_id)
        as_of_date = self._clock.as_of_date(scope.as_of_date)
        expired_lots = self._lots.expired_at(
            scope.dc_id, scope.sku_id, as_of_date
        )
        self._ledger.record_all(
            tuple(
                MovementDraft(
                    movement_id=lot_quarantine_movement_id(lot.lot_id),
                    from_bucket=dc_available_bucket(scope.dc_id),
                    to_bucket=LOSS_EXPIRED_BUCKET,
                    sku_id=scope.sku_id,
                    quantity_each=lot.available_each,
                    occurred_at=self._clock.date_or_clock(scope.occurred_at),
                    cause_ref=CauseRef(
                        op="quarantine_expired_lots", id=lot.lot_id
                    ),
                )
                for lot in expired_lots
            )
        )
        quarantined: list[QuarantinedLot] = []
        for lot in expired_lots:
            quantity_each = lot.available_each
            self._lots.replace(lot.with_quarantined(quantity_each))
            quarantined.append(
                QuarantinedLot(
                    lot_id=lot.lot_id, quarantined_each=quantity_each
                )
            )
        return QuarantineReport(
            dc_id=scope.dc_id,
            sku_id=scope.sku_id,
            as_of_date=as_of_date,
            lots=tuple(quarantined),
        )

    def _record_fefo_movements(
        self,
        request: FefoPoRequest,
        allocations: Sequence[LotAllocation],
        occurred_at: str | None,
    ) -> None:
        """Move each consumed lot's EACH from AVAILABLE to RESERVED as one batch."""
        available_bucket = dc_available_bucket(request.dc_id)
        reserved_bucket = dc_reserved_bucket(request.dc_id)
        cause_ref = CauseRef(op="reserve_fefo_po", id=request.po_id)
        self._ledger.record_all(
            tuple(
                MovementDraft(
                    movement_id=fefo_movement_id(request.po_id, index),
                    from_bucket=available_bucket,
                    to_bucket=reserved_bucket,
                    sku_id=request.sku_id,
                    quantity_each=allocation.quantity_each,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
                for index, allocation in enumerate(allocations)
            )
        )
