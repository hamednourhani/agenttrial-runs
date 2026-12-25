"""Store replenishment purchase orders: value objects, book, and atomic submission."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable, Sequence

from .affinity import StoreDcAffinityBook
from .business_clock import BusinessClock, parse_ttl_days, ttl_expires_at
from .credit import CreditBook, CreditCharge, merge_charges
from .currency import PoPricing, base_charges
from .errors import DomainError
from .ledger import (
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef, Store
from .order_rules import OrderRulesBook, assert_whole_multiple, floor_to_multiple
from .outbox import EVENT_PO_RESERVED, EventOutbox, OutboxEvent
from .price_lists import PricingService
from .reconciliation import FreezeBook
from .regions import (
    StoreRegionBook,
    assert_dc_in_store_region,
    candidate_dcs_for_store,
    parse_allow_cross_region,
)
from .sku_lifecycle import (
    PlannedFulfilment,
    SubstitutionApplication,
    SubstitutionPlan,
    SkuLifecycleBook,
)
from .uom import UOM_UNITS, convert_to_each
from .vendor_packs import VendorPackBook, request_supplier_id
from .validation import (
    bool_field,
    optional_int,
    optional_iso_date,
    optional_non_empty_str,
    require_choice,
    require_int,
    require_non_empty_str,
)

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"
PO_STATUS_SHORT_PICKED = "SHORT_PICKED"

#: Every status from which a purchase order (leaf or split root) may be cancelled.
CANCELLABLE_PO_STATUSES: frozenset[str] = frozenset(
    {
        PO_STATUS_RESERVED,
        PO_STATUS_STAGED,
        PO_STATUS_BACKORDERED,
        PO_STATUS_SPLIT,
        PO_STATUS_PARTIALLY_CANCELLED,
    }
)

#: Statuses carried by a split root while it still has uncancelled children.
SPLIT_ROOT_STATUSES: frozenset[str] = frozenset(
    {PO_STATUS_SPLIT, PO_STATUS_PARTIALLY_CANCELLED}
)


@dataclass(frozen=True)
class SupplierQuantity:
    """One supplier's share of a purchase-order line, denominated in EACH.

    A line's supplier is the request line's ``supplier_id`` when it named one,
    otherwise the SKU's registered default supplier; the shares select the
    ``(store, supplier)`` credit buckets the line charges, and are internal
    bookkeeping (absent from the serialized line).
    """

    supplier_id: str
    quantity_each: int


def merge_supplier_quantities(
    entries: Iterable[SupplierQuantity],
) -> tuple[SupplierQuantity, ...]:
    """Sum ``entries`` per supplier in first-seen order, dropping zero shares."""
    totals: dict[str, int] = {}
    for entry in entries:
        totals[entry.supplier_id] = (
            totals.get(entry.supplier_id, 0) + entry.quantity_each
        )
    return tuple(
        SupplierQuantity(supplier_id=supplier_id, quantity_each=quantity_each)
        for supplier_id, quantity_each in totals.items()
        if quantity_each > 0
    )


def leading_supplier_each(
    entries: Sequence[SupplierQuantity], quantity_each: int
) -> tuple[SupplierQuantity, ...]:
    """Return the first ``quantity_each`` EACH of ``entries``, supplier by supplier."""
    remaining = quantity_each
    kept: list[SupplierQuantity] = []
    for entry in entries:
        if remaining <= 0:
            break
        take = min(entry.quantity_each, remaining)
        remaining -= take
        kept.append(
            SupplierQuantity(supplier_id=entry.supplier_id, quantity_each=take)
        )
    return tuple(kept)


def trailing_supplier_each(
    entries: Sequence[SupplierQuantity], skipped_each: int
) -> tuple[SupplierQuantity, ...]:
    """Return the shares of ``entries`` left after the first ``skipped_each`` EACH.

    Every reduction of a line (an amendment, or a partial cross-dock) consumes
    its shares from the front, so it always comes out of the line's primary
    supplier's bucket first.
    """
    remaining = skipped_each
    kept: list[SupplierQuantity] = []
    for entry in entries:
        skip = min(entry.quantity_each, remaining) if remaining > 0 else 0
        remaining -= skip
        left = entry.quantity_each - skip
        if left > 0:
            kept.append(
                SupplierQuantity(
                    supplier_id=entry.supplier_id, quantity_each=left
                )
            )
    return tuple(kept)


@dataclass(frozen=True)
class PurchaseOrderLine:
    """One aggregated purchase-order line, denominated in EACH.

    ``supplier_each`` splits the line's quantity per supplier, which is what
    decides the ``(store, supplier)`` credit buckets it charges; it is internal
    bookkeeping and absent from the serialized line. ``quantity_each`` (the
    total across suppliers) and ``supplier_id`` (the primary, first-seen
    supplier) are derived from it.

    ``unit_price`` is the line's per-EACH price in the order's currency (the
    explicit ``unit_price`` of the submission, or the price list of its
    supplier). It is internal bookkeeping and is absent from the serialized
    line.
    """

    sku_id: str
    supplier_each: tuple[SupplierQuantity, ...]
    unit_price: int = 0

    @property
    def quantity_each(self) -> int:
        """Return the line's total EACH quantity across every supplier."""
        return sum(entry.quantity_each for entry in self.supplier_each)

    @property
    def supplier_id(self) -> str:
        """Return the line's primary supplier: the first one it is bought from."""
        return self.supplier_each[0].supplier_id

    @property
    def cost(self) -> int:
        """Return the line's cost in the order's currency."""
        return self.quantity_each * self.unit_price

    def as_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "quantity_each": self.quantity_each}


def po_line(
    sku_id: str, quantity_each: int, supplier_id: str, unit_price: int = 0
) -> PurchaseOrderLine:
    """Build a purchase-order line bought in full from one supplier."""
    return PurchaseOrderLine(
        sku_id=sku_id,
        supplier_each=(
            SupplierQuantity(supplier_id=supplier_id, quantity_each=quantity_each),
        ),
        unit_price=unit_price,
    )


@dataclass(frozen=True)
class LotReservation:
    """The EACH quantity a FEFO purchase order reserved from one lot."""

    lot_id: str
    quantity_each: int


@dataclass(frozen=True)
class PurchaseOrder:
    """An immutable submitted purchase order.

    ``children`` lists the ids of the split child orders of a ``SPLIT`` root
    order; it is empty for every non-split order and omitted from serialization
    in that case.

    ``shipment_id`` is the shipment this order is bound to: the WMS dispatch
    that sent it (``DISPATCHED``) or the store receipt that arrived before its
    dispatch (``RECEIPT_PENDING_DISPATCH``, where ``pending_receipt_event_id``
    names the waiting receipt). Both are internal bookkeeping and are not part
    of the serialized order.

    ``pricing`` is the order's pricing lock: the currency it was placed in, its
    cost in that currency and the FX rate locked at order time. ``total_cost``,
    every credit charge and every refund are derived from it, so later FX
    changes never re-price an existing order. It is internal bookkeeping and is
    not part of the serialized order (``get_po_pricing`` reports it).

    ``lot_reservations`` lists the lots a FEFO reservation consumed (empty for
    every non-FEFO order); cancellation restores them and amendment refuses
    them. It is internal bookkeeping and is not part of the serialized order.

    ``expires_at`` is the business date a reservation lapses on (``None`` when
    the submission carried no ``ttl_days``). It is internal bookkeeping and is
    not part of the serialized order.

    ``credit_charges`` records, per supplier, the ``(store, supplier)`` credit
    buckets this order actually charged, in the base currency (empty for an
    order that charged nothing, such as a backordered one); every refund path
    gives exactly this back. It is internal bookkeeping and is not part of the
    serialized order.
    """

    po_id: str
    store_id: str
    dc_id: str
    status: str
    pricing: PoPricing
    lines: tuple[PurchaseOrderLine, ...]
    children: tuple[str, ...] = ()
    shipment_id: str | None = None
    pending_receipt_event_id: str | None = None
    lot_reservations: tuple[LotReservation, ...] = ()
    expires_at: str | None = None
    credit_charges: tuple[CreditCharge, ...] = ()

    @property
    def total_cost(self) -> int:
        """Return the order's cost in the base currency."""
        return self.pricing.base_total_cost

    def unit_price_for(self, sku_id: str) -> int:
        """Return the original-currency per-EACH price of ``sku_id``'s line."""
        for line in self.lines:
            if line.sku_id == sku_id:
                return line.unit_price
        return 0

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "lines": [line.as_dict() for line in self.lines],
        }
        if self.children:
            data["children"] = list(self.children)
        return data

    def with_dispatch(self, shipment_id: str) -> PurchaseOrder:
        """Return a copy marked ``DISPATCHED``, bound to the dispatch ``shipment_id``."""
        return replace(self, status=PO_STATUS_DISPATCHED, shipment_id=shipment_id)

    def with_pending_receipt(
        self, shipment_id: str, event_id: str
    ) -> PurchaseOrder:
        """Return a copy awaiting the dispatch of the receipt ``event_id``.

        ``shipment_id`` is the shipment named by that receipt; it must match the
        dispatch that later resolves the wait.
        """
        return replace(
            self,
            status=PO_STATUS_RECEIPT_PENDING_DISPATCH,
            shipment_id=shipment_id,
            pending_receipt_event_id=event_id,
        )

    def with_delivered(self) -> PurchaseOrder:
        """Return a copy marked ``DELIVERED``, its pending receipt (if any) settled."""
        return replace(
            self, status=PO_STATUS_DELIVERED, pending_receipt_event_id=None
        )

    def with_discrepant_delivery(self) -> PurchaseOrder:
        """Return a copy marked ``DELIVERED_WITH_DISCREPANCY``."""
        return replace(
            self,
            status=PO_STATUS_DELIVERED_WITH_DISCREPANCY,
            pending_receipt_event_id=None,
        )

    def with_staged(
        self, credit_charges: tuple[CreditCharge, ...] = ()
    ) -> PurchaseOrder:
        """Return a copy marked ``STAGED``, its goods waiting in outbound staging.

        ``credit_charges`` are the buckets the staging cross-dock charged; they
        add to whatever the order had already charged.
        """
        return replace(
            self,
            status=PO_STATUS_STAGED,
            credit_charges=merge_charges(self.credit_charges, credit_charges),
        )

    def with_cancelled(self) -> PurchaseOrder:
        """Return a copy marked ``CANCELLED``."""
        return replace(self, status=PO_STATUS_CANCELLED)

    def with_backordered(self) -> PurchaseOrder:
        """Return a copy marked ``BACKORDERED``: nothing reserved, nothing charged.

        Used when a lot recall leaves no eligible stock to re-pick the order
        from: its lot reservations, its credit charges and its cost are gone.
        """
        return replace(
            self,
            status=PO_STATUS_BACKORDERED,
            pricing=self.pricing.with_original_total(0),
            credit_charges=(),
            lot_reservations=(),
        )

    def with_lot_reservations(
        self, lot_reservations: tuple[LotReservation, ...]
    ) -> PurchaseOrder:
        """Return a copy whose FEFO lot allocations are ``lot_reservations``."""
        return replace(self, lot_reservations=lot_reservations)

    def with_expired(self) -> PurchaseOrder:
        """Return a copy marked ``EXPIRED``: its reservation lapsed with the clock."""
        return replace(self, status=PO_STATUS_EXPIRED)

    def with_status(self, status: str) -> PurchaseOrder:
        """Return a copy carrying ``status``, the derived status of a split root."""
        return replace(self, status=status)

    def with_amended(
        self,
        lines: tuple[PurchaseOrderLine, ...],
        pricing: PoPricing,
        credit_charges: tuple[CreditCharge, ...],
    ) -> PurchaseOrder:
        """Return a copy with replacement ``lines``, ``pricing`` and charged buckets."""
        return replace(
            self,
            lines=lines,
            pricing=pricing,
            credit_charges=credit_charges,
        )

    def with_short_picked(
        self,
        lines: tuple[PurchaseOrderLine, ...],
        pricing: PoPricing,
        credit_charges: tuple[CreditCharge, ...],
        lot_reservations: tuple[LotReservation, ...],
    ) -> PurchaseOrder:
        """Return a copy marked ``SHORT_PICKED`` after a stock loss shortened it.

        ``lines`` and ``lot_reservations`` are the order's remaining, shortened
        reservation; ``pricing`` and ``credit_charges`` are refreshed for what
        is left charged, at the order's locked FX rate.
        """
        return replace(
            self,
            status=PO_STATUS_SHORT_PICKED,
            lines=lines,
            pricing=pricing,
            credit_charges=credit_charges,
            lot_reservations=lot_reservations,
        )

    def with_partial_cross_dock(
        self, sku_id: str, staged_each: int
    ) -> PurchaseOrder:
        """Return a copy with ``staged_each`` cross-docked off ``sku_id``'s line.

        The order stays ``BACKORDERED``; its backorder cost is refreshed only
        when it already carried one (a fully backordered order stays at zero),
        recosted in the order's currency at ``sku_id``'s line price so the base
        cost follows the order's locked FX rate.
        """
        lines = tuple(
            replace(
                line,
                supplier_each=trailing_supplier_each(
                    line.supplier_each, staged_each
                ),
            )
            if line.sku_id == sku_id
            else line
            for line in self.lines
        )
        remaining_each = order_sku_each(replace(self, lines=lines), sku_id)
        return replace(
            self,
            status=PO_STATUS_BACKORDERED,
            lines=lines,
            pricing=self.pricing.with_original_total(
                remaining_each * self.unit_price_for(sku_id)
                if self.total_cost > 0
                else 0
            ),
        )


@dataclass(frozen=True)
class PurchaseOrderSubmission:
    """Validated ``submit_po`` request: scalar fields plus aggregated EACH lines.

    ``dc_id`` is ``None`` when the request omitted it, meaning the serving DC is
    chosen from the store's DC affinity priority list. ``allow_split`` enables
    partial fulfillment: whatever cannot be reserved immediately is backordered.
    ``ttl_days`` is the optional reservation lifetime; the reserved part of the
    submission lapses that many days after the current business date.
    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set. ``allow_cross_region``
    lifts the region restriction of a store that has one assigned.
    ``allow_substitution`` lets the submission cover a discontinued or short SKU
    with its configured substitutes (see ``sku_lifecycle.SubstitutionPlan``).

    ``unit_price`` is the optional explicit per-EACH price in the store's
    currency; when it is ``None`` every line is priced from the price list of
    its supplier in that currency.
    """

    po_id: str
    store_id: str
    dc_id: str | None
    unit_price: int | None
    lines: tuple[PurchaseOrderLine, ...]
    allow_split: bool = False
    ttl_days: int | None = None
    occurred_at: str | None = None
    allow_cross_region: bool = False
    allow_substitution: bool = False


@dataclass(frozen=True)
class SplitAllocation:
    """Immediate versus backordered EACH quantity of one aggregated PO line."""

    line: PurchaseOrderLine
    immediate_each: int
    backorder_each: int


@dataclass(frozen=True)
class PoAmendment:
    """Validated ``amend_po`` request: the order id plus aggregated EACH lines.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    po_id: str
    lines: tuple[PurchaseOrderLine, ...]
    occurred_at: str | None = None


@dataclass(frozen=True)
class PoSubmissionResult:
    """The order a submission produced, plus what its substitutes covered.

    ``substitutions`` is ``None`` unless the submission allowed substitution, so
    every other ``submit_po`` response keeps its original shape.
    """

    order: PurchaseOrder
    substitutions: tuple[SubstitutionApplication, ...] | None = None

    def as_dict(self) -> dict[str, Any]:
        data = self.order.as_dict()
        if self.substitutions is not None:
            data["substitutions"] = [
                application.as_dict() for application in self.substitutions
            ]
        return data


class PurchaseOrderBook:
    """Per-instance registry of submitted purchase orders, keyed by ``po_id``."""

    def __init__(self) -> None:
        self._orders: dict[str, PurchaseOrder] = {}

    def has(self, po_id: str) -> bool:
        return po_id in self._orders

    def add(self, order: PurchaseOrder) -> None:
        if order.po_id in self._orders:
            raise DomainError(
                "CONFLICT", f"Purchase order '{order.po_id}' already exists."
            )
        self._orders[order.po_id] = order

    def get(self, po_id: str) -> PurchaseOrder:
        order = self._orders.get(po_id)
        if order is None:
            raise DomainError("NOT_FOUND", f"Unknown purchase order: '{po_id}'.")
        return order

    def replace(self, order: PurchaseOrder) -> None:
        """Store ``order`` in place of the existing version with the same id."""
        if order.po_id not in self._orders:
            raise DomainError(
                "NOT_FOUND", f"Unknown purchase order: '{order.po_id}'."
            )
        self._orders[order.po_id] = order

    def orders(self) -> tuple[PurchaseOrder, ...]:
        """Return every stored purchase order, in registration order."""
        return tuple(self._orders.values())

    @property
    def order_count(self) -> int:
        """Return how many POs are stored (split roots and their children included, O(1))."""
        return len(self._orders)

    def backordered_each_at(self, dc_id: str, sku_id: str) -> int:
        """Sum the backordered EACH of ``sku_id`` across every PO (root or child) at ``dc_id``."""
        return sum(
            order_sku_each(order, sku_id)
            for order in self._orders.values()
            if order.dc_id == dc_id and order.status == PO_STATUS_BACKORDERED
        )

    def children_of(self, order: PurchaseOrder) -> tuple[PurchaseOrder, ...]:
        """Return the split child orders of ``order``, in its declared child order."""
        return tuple(self.get(child_id) for child_id in order.children)

    def parent_of(self, po_id: str) -> PurchaseOrder | None:
        """Return the split root listing ``po_id`` among its children, or ``None``."""
        for order in self._orders.values():
            if po_id in order.children:
                return order
        return None

    def refresh_split_root(self, child_po_id: str) -> None:
        """Derive the status of ``child_po_id``'s split root from its children."""
        root = self.parent_of(child_po_id)
        if root is None or root.status not in SPLIT_ROOT_STATUSES:
            return
        self.replace(root.with_status(split_root_status(self.children_of(root))))

    def due_reservations(self, on_or_before: str) -> tuple[PurchaseOrder, ...]:
        """Return every ``RESERVED`` order whose reservation lapsed by ``on_or_before``."""
        return tuple(
            order
            for order in self._orders.values()
            if is_due_reservation(order, on_or_before)
        )

    def reserved_orders_at(self, dc_id: str, sku_id: str) -> tuple[PurchaseOrder, ...]:
        """Return every ``RESERVED`` order carrying ``sku_id`` at ``dc_id``, oldest first.

        Creation order is the registry's insertion order, so the newest active
        reservation is the last element.
        """
        return tuple(
            order
            for order in self._orders.values()
            if order.status == PO_STATUS_RESERVED
            and order.dc_id == dc_id
            and order_sku_each(order, sku_id) > 0
        )

    def next_cross_dock_child_id(self, target_po_id: str) -> str:
        """Return the next unused ``<target>-CD-<n>`` staged-child id (n starts at 1)."""
        prefix = f"{target_po_id}-CD-"
        used = [
            int(po_id[len(prefix):])
            for po_id in self._orders
            if po_id.startswith(prefix)
            and po_id[len(prefix):].isascii()
            and po_id[len(prefix):].isdigit()
        ]
        next_number = max(used, default=0) + 1
        candidate = f"{prefix}{next_number}"
        while self.has(candidate):
            next_number += 1
            candidate = f"{prefix}{next_number}"
        return candidate


def po_movement_id(po_id: str, line_index: int) -> str:
    """Return the deterministic, per-line ledger movement id of a purchase order."""
    return f"PO:{po_id}:{line_index}"


def order_cost(lines: Sequence[PurchaseOrderLine]) -> int:
    """Return the total cost of ``lines`` in the order's currency."""
    return sum(line.cost for line in lines)


def credit_charges_for(
    lines: Sequence[PurchaseOrderLine],
) -> tuple[CreditCharge, ...]:
    """Return the per-supplier credit ``lines`` charge, in the order's currency."""
    return merge_charges(
        CreditCharge(
            supplier_id=entry.supplier_id,
            amount=entry.quantity_each * line.unit_price,
        )
        for line in lines
        for entry in line.supplier_each
    )


def substituted_lines(
    planned: Sequence[tuple[PurchaseOrderLine, PlannedFulfilment]],
    catalog: MasterDataCatalog,
) -> tuple[PurchaseOrderLine, ...]:
    """Return the lines a substitution order actually reserves, aggregated by SKU.

    Repeated SKUs merge in first-seen order: a requested SKU's directly reserved
    quantity keeps the front of its supplier shares, and each substitute line is
    bought from that substitute SKU's registered default supplier. A line keeps
    the price of the first submission line that contributed to it.
    """
    shares: dict[str, list[SupplierQuantity]] = {}
    prices: dict[str, int] = {}
    for line, fulfilment in planned:
        if fulfilment.direct_each > 0:
            shares.setdefault(line.sku_id, []).extend(
                leading_supplier_each(line.supplier_each, fulfilment.direct_each)
            )
            prices.setdefault(line.sku_id, line.unit_price)
        for application in fulfilment.substitutions:
            substitute = catalog.get_sku(application.substitute_sku_id)
            shares.setdefault(substitute.sku_id, []).append(
                SupplierQuantity(
                    supplier_id=substitute.supplier_id,
                    quantity_each=application.substitute_each,
                )
            )
            prices.setdefault(substitute.sku_id, line.unit_price)
    return tuple(
        PurchaseOrderLine(
            sku_id=sku_id,
            supplier_each=merge_supplier_quantities(entries),
            unit_price=prices[sku_id],
        )
        for sku_id, entries in shares.items()
    )


def substituted_charges(
    planned: Sequence[tuple[PurchaseOrderLine, PlannedFulfilment]],
    catalog: MasterDataCatalog,
) -> tuple[CreditCharge, ...]:
    """Return the per-supplier credit a substitution order charges.

    Directly reserved EACH are charged to the requested line's suppliers at the
    line's ``unit_price``; substituted EACH are charged to the substitute SKU's
    supplier at that same price per *original-equivalent* unit.
    """
    charges: list[CreditCharge] = []
    for line, fulfilment in planned:
        for share in leading_supplier_each(
            line.supplier_each, fulfilment.direct_each
        ):
            charges.append(
                CreditCharge(
                    supplier_id=share.supplier_id,
                    amount=share.quantity_each * line.unit_price,
                )
            )
        for application in fulfilment.substitutions:
            substitute = catalog.get_sku(application.substitute_sku_id)
            charges.append(
                CreditCharge(
                    supplier_id=substitute.supplier_id,
                    amount=application.original_equiv_each * line.unit_price,
                )
            )
    return merge_charges(charges)


def order_sku_each(order: PurchaseOrder, sku_id: str) -> int:
    """Return the EACH quantity of ``sku_id`` ordered on ``order`` (0 when absent)."""
    return sum(line.quantity_each for line in order.lines if line.sku_id == sku_id)


def order_total_each(order: PurchaseOrder) -> int:
    """Return the total EACH quantity ordered on ``order``."""
    return sum(line.quantity_each for line in order.lines)


def order_only_sku(order: PurchaseOrder) -> str | None:
    """Return the SKU of ``order`` when it carries exactly one, else ``None``.

    A single-SKU order attributes its outbox events to that SKU; an order
    spanning several SKUs reports its events without one.
    """
    sku_ids = {line.sku_id for line in order.lines}
    if len(sku_ids) != 1:
        return None
    return next(iter(sku_ids))


def record_order_event(
    outbox: EventOutbox,
    event_type: str,
    order: PurchaseOrder,
    *,
    quantity_each: int,
    amount: int,
) -> OutboxEvent:
    """Append one outbox event describing a transition of ``order``.

    The single place that derives the ``entity_id`` (the order), ``store_id``,
    ``dc_id`` and ``sku_id`` of every order-scoped event, so no emitting
    service restates those rules.
    """
    return outbox.append(
        event_type,
        entity_id=order.po_id,
        store_id=order.store_id,
        dc_id=order.dc_id,
        sku_id=order_only_sku(order),
        quantity_each=quantity_each,
        amount=amount,
    )


def split_root_status(children: Sequence[PurchaseOrder]) -> str:
    """Return the status a split root takes on from its children's statuses.

    Every child expired makes the root ``EXPIRED``, every child cancelled makes
    it ``CANCELLED``, and any other mix leaves it ``PARTIALLY_CANCELLED``.
    """
    statuses = {child.status for child in children}
    if statuses == {PO_STATUS_EXPIRED}:
        return PO_STATUS_EXPIRED
    if statuses == {PO_STATUS_CANCELLED}:
        return PO_STATUS_CANCELLED
    return PO_STATUS_PARTIALLY_CANCELLED


def is_due_reservation(order: PurchaseOrder, on_or_before: str) -> bool:
    """Return True when ``order`` is a ``RESERVED`` order whose TTL has lapsed."""
    return (
        order.status == PO_STATUS_RESERVED
        and order.expires_at is not None
        and order.expires_at <= on_or_before
    )


def assert_shipment_matches(order: PurchaseOrder, shipment_id: str) -> None:
    """Raise unless ``shipment_id`` is the shipment ``order`` is bound to."""
    if order.shipment_id != shipment_id:
        raise DomainError(
            "VALIDATION",
            f"Shipment '{shipment_id}' does not match the shipment "
            f"'{order.shipment_id}' recorded for purchase order '{order.po_id}'.",
        )


def parse_po_submission(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    request: dict[str, Any],
) -> PurchaseOrderSubmission:
    """Validate a ``submit_po`` request and aggregate repeated SKUs (EACH totals).

    ``dc_id`` is optional: absent (or ``None``) defers the choice of DC to the
    store's DC affinity priority list. Each line may name an optional
    ``supplier_id`` whose pack configuration converts that line's quantity, and
    ``ttl_days`` is the optional reservation lifetime. ``allow_cross_region``
    (strict bool, default ``False``) lifts the store's region restriction for
    this submission, and ``allow_substitution`` (strict bool, default ``False``)
    lets configured substitutes cover what the requested SKU cannot.
    ``unit_price`` is optional: when it is omitted (or ``None``) every line is
    priced from the price list of its supplier in the store's currency.
    """
    return PurchaseOrderSubmission(
        po_id=require_non_empty_str(request, "po_id"),
        store_id=require_non_empty_str(request, "store_id"),
        dc_id=optional_non_empty_str(request, "dc_id"),
        unit_price=optional_int(request, "unit_price", minimum=0),
        lines=parse_order_lines(catalog, packs, request),
        allow_split=bool_field(request, "allow_split", default=False),
        ttl_days=parse_ttl_days(request),
        occurred_at=optional_iso_date(request, "occurred_at"),
        allow_cross_region=parse_allow_cross_region(request),
        allow_substitution=bool_field(
            request, "allow_substitution", default=False
        ),
    )


def parse_po_amendment(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    request: dict[str, Any],
) -> PoAmendment:
    """Validate an ``amend_po`` request and aggregate its repeated SKUs (EACH totals)."""
    return PoAmendment(
        po_id=require_non_empty_str(request, "po_id"),
        lines=parse_order_lines(catalog, packs, request),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


def parse_order_lines(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    request: dict[str, Any],
) -> tuple[PurchaseOrderLine, ...]:
    """Validate ``lines``; repeated SKUs merge, preserving first-seen order.

    Each request line is bought from the ``supplier_id`` it named, otherwise
    from the SKU's registered default supplier (both resolved and converted by
    ``VendorPackBook.resolve``). A merged line keeps that split per supplier,
    so it charges one credit bucket per supplier it was bought from.

    The returned lines are not priced yet: their ``unit_price`` is ``0`` until
    the submitting service prices them (``PurchaseOrderService``). An amendment
    never re-prices, so it keeps the prices the order already carries.
    """
    raw_lines = request.get("lines")
    if type(raw_lines) is not list or not raw_lines:
        raise DomainError("VALIDATION", "'lines' must be a non-empty list.")
    aggregated: dict[str, list[SupplierQuantity]] = {}
    for index, raw_line in enumerate(raw_lines):
        if type(raw_line) is not dict:
            raise DomainError(
                "VALIDATION", f"'lines[{index}]' must be an object."
            )
        sku_id = require_non_empty_str(raw_line, "sku_id")
        quantity = require_int(raw_line, "quantity", minimum=1)
        unit = require_choice(raw_line, "unit", UOM_UNITS)
        sku = catalog.get_sku(sku_id)
        pack = packs.resolve(sku, request_supplier_id(raw_line))
        aggregated.setdefault(sku.sku_id, []).append(
            SupplierQuantity(
                supplier_id=pack.supplier_id,
                quantity_each=convert_to_each(pack, quantity, unit),
            )
        )
    return tuple(
        PurchaseOrderLine(
            sku_id=sku_id,
            supplier_each=merge_supplier_quantities(entries),
        )
        for sku_id, entries in aggregated.items()
    )


class PurchaseOrderService:
    """Submits replenishment POs under per-supplier credit and atomic DC reservation."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        freezes: FreezeBook,
        affinity: StoreDcAffinityBook,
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
        self._affinity = affinity
        self._regions = regions
        self._rules = rules
        self._lifecycle = lifecycle
        self._clock = clock
        self._outbox = outbox
        self._pricing = pricing

    def submit(self, submission: PurchaseOrderSubmission) -> PoSubmissionResult:
        """Validate every business rule, then reserve stock, charge credit, store."""
        store = self._catalog.get_store(submission.store_id)
        if submission.dc_id is not None:
            self._catalog.get_dc(submission.dc_id)
        self._assert_new_order_ids(submission.po_id)
        if not submission.allow_substitution:
            self._assert_not_discontinued(submission.lines)
        self._assert_order_multiples(submission.lines)
        priced = self._priced_submission(submission)
        if priced.allow_substitution:
            return self._submit_substitutable(
                priced, store, self._substitution_dc_id(priced)
            )
        expires_at = ttl_expires_at(self._clock, submission.ttl_days)
        pricing = self._pricing.pricing_for(
            priced.store_id,
            order_cost(priced.lines),
            priced.occurred_at,
        )
        charges = base_charges(
            credit_charges_for(priced.lines), pricing.fx_rate_ppm
        )
        if priced.allow_split:
            order = self._submit_split(
                priced, store, pricing, charges, expires_at
            )
        else:
            order = self._submit_all_or_nothing(
                priced, store, pricing, charges, expires_at
            )
        return PoSubmissionResult(order=order)

    def get(self, po_id: str) -> PurchaseOrder:
        """Return the stored purchase order identified by ``po_id``."""
        return self._orders.get(po_id)

    def _occurred_at(self, submission: PurchaseOrderSubmission) -> str | None:
        """Return the business date the submission's movements are booked at."""
        return self._clock.date_or_clock(submission.occurred_at)

    def _priced_submission(
        self, submission: PurchaseOrderSubmission
    ) -> PurchaseOrderSubmission:
        """Return ``submission`` with every line priced in the store's currency.

        An explicit ``unit_price`` wins for every line; without one, each line
        costs the price list entry of its supplier in the store's currency, and
        a missing entry rejects the whole submission with ``NOT_FOUND``.
        """
        if submission.unit_price is not None:
            return replace(
                submission,
                lines=tuple(
                    replace(line, unit_price=submission.unit_price)
                    for line in submission.lines
                ),
            )
        currency = self._pricing.currency_for(submission.store_id)
        return replace(
            submission,
            lines=tuple(
                replace(
                    line,
                    unit_price=self._pricing.price_for(
                        line.sku_id, line.supplier_id, currency
                    ),
                )
                for line in submission.lines
            ),
        )

    def _submit_all_or_nothing(
        self,
        submission: PurchaseOrderSubmission,
        store: Store,
        pricing: PoPricing,
        charges: tuple[CreditCharge, ...],
        expires_at: str | None,
    ) -> PurchaseOrder:
        """Reserve every line in full or reject, as the original rules require."""
        dc_id = self._resolve_dc(submission, store, charges)
        return self._store_reserved(
            submission,
            dc_id,
            submission.lines,
            store,
            pricing,
            charges,
            expires_at,
        )

    def _submit_split(
        self,
        submission: PurchaseOrderSubmission,
        store: Store,
        pricing: PoPricing,
        charges: tuple[CreditCharge, ...],
        expires_at: str | None,
    ) -> PurchaseOrder:
        """Reserve what is available immediately and backorder the shortfall.

        The full requested cost is checked per supplier, but only the
        immediately reserved portion is charged per supplier.
        """
        dc_id = self._resolve_split_dc(submission, store, charges)
        allocations = tuple(
            self._allocate_line(dc_id, line) for line in submission.lines
        )
        immediate_lines = tuple(
            PurchaseOrderLine(
                sku_id=allocation.line.sku_id,
                supplier_each=leading_supplier_each(
                    allocation.line.supplier_each, allocation.immediate_each
                ),
                unit_price=allocation.line.unit_price,
            )
            for allocation in allocations
            if allocation.immediate_each > 0
        )
        backorder_lines = tuple(
            PurchaseOrderLine(
                sku_id=allocation.line.sku_id,
                supplier_each=trailing_supplier_each(
                    allocation.line.supplier_each, allocation.immediate_each
                ),
                unit_price=allocation.line.unit_price,
            )
            for allocation in allocations
            if allocation.backorder_each > 0
        )
        if not backorder_lines:
            return self._store_reserved(
                submission,
                dc_id,
                submission.lines,
                store,
                pricing,
                charges,
                expires_at,
            )
        if not immediate_lines:
            return self._store_backordered(submission, dc_id, pricing)
        return self._store_split_children(
            submission,
            store,
            dc_id,
            immediate_lines,
            backorder_lines,
            pricing,
            base_charges(
                credit_charges_for(immediate_lines), pricing.fx_rate_ppm
            ),
            expires_at,
        )

    def _substitution_dc_id(self, submission: PurchaseOrderSubmission) -> str:
        """Return the explicit DC a substitution order serves, or reject the request.

        Substitution covers one DC's shortfall in full, so it needs an explicit
        ``dc_id`` and cannot be combined with ``allow_split``.
        """
        if submission.dc_id is None:
            raise DomainError(
                "VALIDATION",
                "'allow_substitution' requires an explicit 'dc_id'.",
            )
        if submission.allow_split:
            raise DomainError(
                "VALIDATION",
                "'allow_substitution' cannot be combined with 'allow_split'.",
            )
        return submission.dc_id

    def _assert_not_discontinued(
        self, lines: tuple[PurchaseOrderLine, ...]
    ) -> None:
        """Reject any new order line whose SKU has been discontinued."""
        for line in lines:
            self._lifecycle.assert_not_discontinued(line.sku_id)

    def _submit_substitutable(
        self, submission: PurchaseOrderSubmission, store: Store, dc_id: str
    ) -> PoSubmissionResult:
        """Reserve the requested lines, covering every shortfall with substitutes.

        Each line's own available stock is reserved first; whatever remains is
        covered by the SKU's configured substitutes in priority order. Every
        substitute EACH is priced at its line's ``unit_price`` per
        original-equivalent unit and charged to the substitute SKU's supplier.
        Nothing is reserved or charged unless the whole order can be covered.
        """
        self._assert_dc_region(submission, dc_id)
        plan = SubstitutionPlan(
            dc_id=dc_id,
            ledger=self._ledger,
            freezes=self._freezes,
            rules=self._rules,
            lifecycle=self._lifecycle,
        )
        planned = tuple(
            (line, plan.add_line(line.sku_id, line.quantity_each))
            for line in submission.lines
        )
        lines = substituted_lines(planned, self._catalog)
        original_charges = substituted_charges(planned, self._catalog)
        pricing = self._pricing.pricing_for(
            submission.store_id,
            sum(charge.amount for charge in original_charges),
            submission.occurred_at,
        )
        charges = base_charges(original_charges, pricing.fx_rate_ppm)
        self._credit.assert_can_charge_all(store, charges)
        order = PurchaseOrder(
            po_id=submission.po_id,
            store_id=submission.store_id,
            dc_id=dc_id,
            status=PO_STATUS_RESERVED,
            pricing=pricing,
            lines=lines,
            expires_at=ttl_expires_at(self._clock, submission.ttl_days),
            credit_charges=charges,
        )
        self._reserve_lines(order, self._occurred_at(submission))
        self._credit.charge_all(store, charges)
        self._orders.add(order)
        record_order_event(
            self._outbox,
            EVENT_PO_RESERVED,
            order,
            quantity_each=order_total_each(order),
            amount=order.total_cost,
        )
        return PoSubmissionResult(
            order=order,
            substitutions=tuple(
                application
                for _, fulfilment in planned
                for application in fulfilment.substitutions
            ),
        )

    def _store_reserved(
        self,
        submission: PurchaseOrderSubmission,
        dc_id: str,
        lines: tuple[PurchaseOrderLine, ...],
        store: Store,
        pricing: PoPricing,
        charges: tuple[CreditCharge, ...],
        expires_at: str | None,
    ) -> PurchaseOrder:
        """Reserve every line of a fully available (or explicitly requested) order."""
        order = PurchaseOrder(
            po_id=submission.po_id,
            store_id=submission.store_id,
            dc_id=dc_id,
            status=PO_STATUS_RESERVED,
            pricing=pricing,
            lines=lines,
            expires_at=expires_at,
            credit_charges=charges,
        )
        self._reserve_lines(order, self._occurred_at(submission))
        self._credit.charge_all(store, charges)
        self._orders.add(order)
        record_order_event(
            self._outbox,
            EVENT_PO_RESERVED,
            order,
            quantity_each=order_total_each(order),
            amount=order.total_cost,
        )
        return order

    def _store_backordered(
        self,
        submission: PurchaseOrderSubmission,
        dc_id: str,
        pricing: PoPricing,
    ) -> PurchaseOrder:
        """Store a fully backordered order: no ledger movement, no credit charged.

        The order keeps its currency and locked FX rate, but nothing is ordered
        or charged, so its cost is zero.
        """
        order = PurchaseOrder(
            po_id=submission.po_id,
            store_id=submission.store_id,
            dc_id=dc_id,
            status=PO_STATUS_BACKORDERED,
            pricing=pricing.with_original_total(0),
            lines=submission.lines,
        )
        self._orders.add(order)
        return order

    def _store_split_children(
        self,
        submission: PurchaseOrderSubmission,
        store: Store,
        dc_id: str,
        immediate_lines: tuple[PurchaseOrderLine, ...],
        backorder_lines: tuple[PurchaseOrderLine, ...],
        pricing: PoPricing,
        immediate_charges: tuple[CreditCharge, ...],
        expires_at: str | None,
    ) -> PurchaseOrder:
        """Store a SPLIT root plus its reserved and backordered children.

        ``expires_at`` binds to the reserved ``-A`` child only; the root and the
        backordered ``-B`` child hold no reservation, so they never expire. Only
        the ``-A`` child charges credit (per supplier, for its immediate lines),
        and the root reports that same immediate cost.
        """
        immediate_id = f"{submission.po_id}-A"
        backorder_id = f"{submission.po_id}-B"
        self._assert_new_order_ids(immediate_id, backorder_id)
        immediate_pricing = pricing.with_original_total(
            order_cost(immediate_lines)
        )
        immediate_order = PurchaseOrder(
            po_id=immediate_id,
            store_id=submission.store_id,
            dc_id=dc_id,
            status=PO_STATUS_RESERVED,
            pricing=immediate_pricing,
            lines=immediate_lines,
            expires_at=expires_at,
            credit_charges=immediate_charges,
        )
        backorder_order = PurchaseOrder(
            po_id=backorder_id,
            store_id=submission.store_id,
            dc_id=dc_id,
            status=PO_STATUS_BACKORDERED,
            pricing=pricing.with_original_total(order_cost(backorder_lines)),
            lines=backorder_lines,
        )
        root_order = PurchaseOrder(
            po_id=submission.po_id,
            store_id=submission.store_id,
            dc_id=dc_id,
            status=PO_STATUS_SPLIT,
            pricing=immediate_pricing,
            lines=submission.lines,
            children=(immediate_id, backorder_id),
        )
        self._reserve_lines(immediate_order, self._occurred_at(submission))
        self._credit.charge_all(store, immediate_charges)
        for order in (root_order, immediate_order, backorder_order):
            self._orders.add(order)
        record_order_event(
            self._outbox,
            EVENT_PO_RESERVED,
            immediate_order,
            quantity_each=order_total_each(immediate_order),
            amount=immediate_order.total_cost,
        )
        return root_order

    def _reserve_lines(
        self, order: PurchaseOrder, occurred_at: str | None
    ) -> None:
        """Move every line of a RESERVED order from AVAILABLE into RESERVED."""
        available_bucket = dc_available_bucket(order.dc_id)
        reserved_bucket = dc_reserved_bucket(order.dc_id)
        self._ledger.record_all(
            tuple(
                MovementDraft(
                    movement_id=po_movement_id(order.po_id, index),
                    from_bucket=available_bucket,
                    to_bucket=reserved_bucket,
                    sku_id=line.sku_id,
                    quantity_each=line.quantity_each,
                    occurred_at=occurred_at,
                    cause_ref=CauseRef(op="submit_po", id=order.po_id),
                )
                for index, line in enumerate(order.lines)
            )
        )

    def _assert_order_multiples(
        self, lines: tuple[PurchaseOrderLine, ...]
    ) -> None:
        """Reject any aggregated line that is not a whole SKU order multiple."""
        for line in lines:
            assert_whole_multiple(
                line.quantity_each,
                self._rules.order_multiple_for(line.sku_id),
                label=f"Quantity of sku '{line.sku_id}'",
            )

    def _assert_new_order_ids(self, *po_ids: str) -> None:
        """Raise unless every id in ``po_ids`` is unused in the order book."""
        for po_id in po_ids:
            if self._orders.has(po_id):
                raise DomainError(
                    "CONFLICT",
                    f"Purchase order '{po_id}' already exists.",
                )

    def _resolve_split_dc(
        self,
        submission: PurchaseOrderSubmission,
        store: Store,
        charges: tuple[CreditCharge, ...],
    ) -> str:
        """Return the DC serving an ``allow_split`` order, enforcing freeze + credit."""
        dc_id = submission.dc_id
        if dc_id is None:
            dc_id = self._best_split_dc(submission)
        self._assert_dc_region(submission, dc_id)
        self._assert_not_frozen(dc_id, submission.lines)
        self._credit.assert_can_charge_all(store, charges)
        return dc_id

    def _best_split_dc(self, submission: PurchaseOrderSubmission) -> str:
        """Return the non-frozen priority DC with the largest immediate EACH total."""
        first_rejection: DomainError | None = None
        best_dc: str | None = None
        best_total = 0
        for dc_id in self._priority_dcs(submission):
            try:
                self._assert_not_frozen(dc_id, submission.lines)
            except DomainError as exc:
                first_rejection = first_rejection or exc
                continue
            fulfillable = sum(
                self._immediate_each(dc_id, line) for line in submission.lines
            )
            if best_dc is None or fulfillable > best_total:
                best_dc, best_total = dc_id, fulfillable
        if best_dc is None:
            raise first_rejection or DomainError(
                "INVALID_STATE",
                f"No eligible DC for store '{submission.store_id}'.",
            )
        return best_dc

    def _allocate_line(self, dc_id: str, line: PurchaseOrderLine) -> SplitAllocation:
        """Split one line into its immediately reservable and backordered EACH."""
        immediate = self._immediate_each(dc_id, line)
        return SplitAllocation(
            line=line,
            immediate_each=immediate,
            backorder_each=line.quantity_each - immediate,
        )

    def _immediate_each(self, dc_id: str, line: PurchaseOrderLine) -> int:
        """Return the immediately reservable EACH of one line at ``dc_id``.

        The reservable quantity is ``min(max(0, available), requested)`` floored
        to a whole multiple of the SKU's ``order_multiple_each``; the remainder
        of the line is backordered.
        """
        available = self._ledger.balance(dc_available_bucket(dc_id), line.sku_id)
        return floor_to_multiple(
            min(max(0, available), line.quantity_each),
            self._rules.order_multiple_for(line.sku_id),
        )

    def _resolve_dc(
        self,
        submission: PurchaseOrderSubmission,
        store: Store,
        charges: tuple[CreditCharge, ...],
    ) -> str:
        """Return the DC that serves ``submission``, enforcing every routing rule.

        An explicit ``dc_id`` is used as-is (single-DC rules, original check
        order, plus the store's region restriction). Without one, the store's
        affinity list — narrowed to the store's region when it has one and the
        request does not allow cross-region routing — is walked in priority
        order and the first DC where no line is frozen and every line can be
        fulfilled in full wins; when none qualifies, the reason the most
        preferred DC was rejected is raised.
        """
        if submission.dc_id is not None:
            self._assert_dc_region(submission, submission.dc_id)
            self._assert_not_frozen(submission.dc_id, submission.lines)
            self._credit.assert_can_charge_all(store, charges)
            self._assert_fulfillable(submission.dc_id, submission.lines)
            return submission.dc_id
        first_rejection: DomainError | None = None
        for dc_id in self._priority_dcs(submission):
            rejection = self._dc_rejection(dc_id, submission.lines)
            if rejection is not None:
                first_rejection = first_rejection or rejection
                continue
            self._credit.assert_can_charge_all(store, charges)
            return dc_id
        raise first_rejection or DomainError(
            "INVALID_STATE",
            f"No eligible DC for store '{submission.store_id}'.",
        )

    def _priority_dcs(
        self, submission: PurchaseOrderSubmission
    ) -> tuple[str, ...]:
        """Return the store's priority DCs its assigned region permits."""
        return candidate_dcs_for_store(
            self._catalog,
            self._regions,
            store_id=submission.store_id,
            dc_ids=self._affinity.priority_for(submission.store_id),
            allow_cross_region=submission.allow_cross_region,
        )

    def _assert_dc_region(
        self, submission: PurchaseOrderSubmission, dc_id: str
    ) -> None:
        """Reject a DC outside the submitting store's assigned region."""
        assert_dc_in_store_region(
            self._catalog,
            self._regions,
            store_id=submission.store_id,
            dc_id=dc_id,
            allow_cross_region=submission.allow_cross_region,
        )

    def _dc_rejection(
        self, dc_id: str, lines: tuple[PurchaseOrderLine, ...]
    ) -> DomainError | None:
        """Return why ``dc_id`` cannot serve ``lines``, or None when it can."""
        try:
            self._assert_not_frozen(dc_id, lines)
            self._assert_fulfillable(dc_id, lines)
        except DomainError as exc:
            return exc
        return None

    def _assert_not_frozen(
        self, dc_id: str, lines: tuple[PurchaseOrderLine, ...]
    ) -> None:
        for line in lines:
            self._freezes.assert_not_frozen(dc_id, line.sku_id)

    def _assert_fulfillable(
        self, dc_id: str, lines: tuple[PurchaseOrderLine, ...]
    ) -> None:
        available_bucket = dc_available_bucket(dc_id)
        for line in lines:
            self._require_available(available_bucket, line)

    def _require_available(
        self, available_bucket: str, line: PurchaseOrderLine
    ) -> None:
        if self._ledger.balance(available_bucket, line.sku_id) < line.quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"Bucket '{available_bucket}' has insufficient stock "
                f"of sku '{line.sku_id}'.",
            )
