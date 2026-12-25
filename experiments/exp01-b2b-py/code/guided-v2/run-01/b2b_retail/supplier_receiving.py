"""Inbound supplier receiving: supplier purchase orders and DC goods receipts.

A supplier purchase order (``spo``) tracks goods ordered from an upstream vendor
into a DC; goods-received notes (``grn``) record the physical inbound dock
receipt and move stock from ``EXTERNAL_VENDOR`` into ``DC:<dc>:AVAILABLE``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .business_clock import BusinessClock
from .errors import DomainError
from .ledger import EXTERNAL_VENDOR_BUCKET, StockLedger, dc_available_bucket
from .master_data import MasterDataCatalog
from .models import CauseRef
from .order_rules import (
    OrderRulesBook,
    assert_minimum_quantity,
    assert_whole_multiple,
)
from .outbox import EVENT_SPO_RECEIVED, EventOutbox
from .sku_lifecycle import SkuLifecycleBook
from .uom import UOM_UNITS, convert_to_each
from .validation import (
    optional_iso_date,
    require_choice,
    require_int,
    require_non_empty_str,
)
from .vendor_packs import VendorPackBook

SPO_STATUS_CREATED = "CREATED"
SPO_STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
SPO_STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SPO_STATUS_RECEIVED = "RECEIVED"

#: Only acknowledged (or partly received) supplier POs may be received against.
RECEIVABLE_SPO_STATUSES: tuple[str, ...] = (
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)

#: Supplier PO statuses whose outstanding quantity is still expected inbound.
INBOUND_SPO_STATUSES: tuple[str, ...] = (
    SPO_STATUS_CREATED,
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)


def spo_status_for(received_each: int, ordered_each: int) -> str:
    """Return the receiving status implied by the received/ordered quantities."""
    if received_each >= ordered_each:
        return SPO_STATUS_RECEIVED
    return SPO_STATUS_PARTIALLY_RECEIVED


def grn_movement_id(grn_id: str) -> str:
    """Return the deterministic ledger movement id of a goods-received note."""
    return f"GRN:{grn_id}"


@dataclass(frozen=True)
class SupplierPurchaseOrder:
    """An immutable upstream supplier purchase order, quantities in EACH."""

    spo_id: str
    supplier_id: str
    dc_id: str
    sku_id: str
    ordered_each: int
    received_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "spo_id": self.spo_id,
            "supplier_id": self.supplier_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "ordered_each": self.ordered_each,
            "received_each": self.received_each,
            "status": self.status,
        }

    def with_status(self, status: str) -> SupplierPurchaseOrder:
        """Return a copy of this order carrying ``status``."""
        return replace(self, status=status)

    def with_receipt(self, quantity_each: int) -> SupplierPurchaseOrder:
        """Return a copy with ``quantity_each`` more received and the derived status."""
        received_each = self.received_each + quantity_each
        return replace(
            self,
            received_each=received_each,
            status=spo_status_for(received_each, self.ordered_each),
        )


def outstanding_each(order: SupplierPurchaseOrder) -> int:
    """Return the EACH quantity of ``order`` that has not been received yet."""
    return order.ordered_each - order.received_each


@dataclass(frozen=True)
class GoodsReceiptNote:
    """An immutable record of one dock receipt against a supplier PO."""

    grn_id: str
    spo_id: str
    dc_id: str
    sku_id: str
    received_each: int
    total_received_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "grn_id": self.grn_id,
            "spo_id": self.spo_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "received_each": self.received_each,
            "total_received_each": self.total_received_each,
            "status": self.status,
        }


@dataclass(frozen=True)
class SupplierPoDraft:
    """Validated ``create_supplier_po`` request fields, still in the request unit."""

    spo_id: str
    supplier_id: str
    dc_id: str
    sku_id: str
    quantity: int
    unit: str


@dataclass(frozen=True)
class GoodsReceiptDraft:
    """Validated ``receive_supplier_goods`` request fields, still in the request unit.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    grn_id: str
    spo_id: str
    quantity: int
    unit: str
    occurred_at: str | None = None


class SupplierPoBook:
    """Per-instance registry of supplier purchase orders, keyed by ``spo_id``."""

    def __init__(self) -> None:
        self._orders: dict[str, SupplierPurchaseOrder] = {}

    def has(self, spo_id: str) -> bool:
        return spo_id in self._orders

    def add(self, order: SupplierPurchaseOrder) -> None:
        if order.spo_id in self._orders:
            raise DomainError(
                "CONFLICT",
                f"Supplier purchase order '{order.spo_id}' already exists.",
            )
        self._orders[order.spo_id] = order

    def replace(self, order: SupplierPurchaseOrder) -> None:
        """Store ``order`` in place of the existing version with the same id."""
        if order.spo_id not in self._orders:
            raise DomainError(
                "NOT_FOUND",
                f"Unknown supplier purchase order: '{order.spo_id}'.",
            )
        self._orders[order.spo_id] = order

    def get(self, spo_id: str) -> SupplierPurchaseOrder:
        order = self._orders.get(spo_id)
        if order is None:
            raise DomainError(
                "NOT_FOUND", f"Unknown supplier purchase order: '{spo_id}'."
            )
        return order

    def inbound_orders_at(
        self, dc_id: str, sku_id: str
    ) -> tuple[SupplierPurchaseOrder, ...]:
        """Return supplier POs of ``(dc_id, sku_id)`` that are still inbound."""
        return tuple(
            order
            for order in self._orders.values()
            if order.dc_id == dc_id
            and order.sku_id == sku_id
            and order.status in INBOUND_SPO_STATUSES
        )


class GoodsReceiptBook:
    """Per-instance registry of goods-received notes, keyed by ``grn_id``."""

    def __init__(self) -> None:
        self._notes: dict[str, GoodsReceiptNote] = {}

    def has(self, grn_id: str) -> bool:
        return grn_id in self._notes

    def add(self, note: GoodsReceiptNote) -> None:
        if note.grn_id in self._notes:
            raise DomainError(
                "CONFLICT", f"Goods receipt '{note.grn_id}' already exists."
            )
        self._notes[note.grn_id] = note


def parse_supplier_po(request: dict[str, Any]) -> SupplierPoDraft:
    """Validate the field shapes of a ``create_supplier_po`` request."""
    return SupplierPoDraft(
        spo_id=require_non_empty_str(request, "spo_id"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
        dc_id=require_non_empty_str(request, "dc_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
    )


def parse_goods_receipt(request: dict[str, Any]) -> GoodsReceiptDraft:
    """Validate the field shapes of a ``receive_supplier_goods`` request."""
    return GoodsReceiptDraft(
        grn_id=require_non_empty_str(request, "grn_id"),
        spo_id=require_non_empty_str(request, "spo_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class SupplierReceivingService:
    """Creates/acknowledges supplier POs and credits DC stock on dock receipt."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        orders: SupplierPoBook,
        receipts: GoodsReceiptBook,
        packs: VendorPackBook,
        rules: OrderRulesBook,
        lifecycle: SkuLifecycleBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._orders = orders
        self._receipts = receipts
        self._packs = packs
        self._rules = rules
        self._lifecycle = lifecycle
        self._clock = clock
        self._outbox = outbox

    def create(self, draft: SupplierPoDraft) -> SupplierPurchaseOrder:
        """Register a supplier PO in status ``CREATED``, quantities converted to EACH.

        The converted quantity must reach the ``(sku, supplier)`` MOQ and be a
        whole number of that supplier's cases; otherwise nothing is recorded.
        """
        if self._orders.has(draft.spo_id):
            raise DomainError(
                "CONFLICT",
                f"Supplier purchase order '{draft.spo_id}' already exists.",
            )
        supplier = self._catalog.get_supplier(draft.supplier_id)
        self._catalog.get_dc(draft.dc_id)
        sku = self._catalog.get_sku(draft.sku_id)
        self._lifecycle.assert_not_discontinued(sku.sku_id)
        pack = self._packs.resolve(sku, supplier.supplier_id)
        ordered_each = convert_to_each(pack, draft.quantity, draft.unit)
        label = (
            f"Ordered quantity of sku '{sku.sku_id}' from supplier "
            f"'{supplier.supplier_id}'"
        )
        assert_whole_multiple(ordered_each, pack.units_per_case, label=label)
        assert_minimum_quantity(
            ordered_each,
            self._rules.moq_for(sku.sku_id, supplier.supplier_id),
            label=label,
        )
        order = SupplierPurchaseOrder(
            spo_id=draft.spo_id,
            supplier_id=supplier.supplier_id,
            dc_id=draft.dc_id,
            sku_id=sku.sku_id,
            ordered_each=ordered_each,
            received_each=0,
            status=SPO_STATUS_CREATED,
        )
        self._orders.add(order)
        return order

    def acknowledge(self, spo_id: str) -> SupplierPurchaseOrder:
        """Move a ``CREATED`` supplier PO to ``ACKNOWLEDGED``."""
        order = self._orders.get(spo_id)
        if order.status != SPO_STATUS_CREATED:
            raise DomainError(
                "INVALID_STATE",
                f"Supplier purchase order '{spo_id}' cannot be acknowledged "
                f"from status '{order.status}'.",
            )
        acknowledged = order.with_status(SPO_STATUS_ACKNOWLEDGED)
        self._orders.replace(acknowledged)
        return acknowledged

    def receive(self, draft: GoodsReceiptDraft) -> GoodsReceiptNote:
        """Record a dock receipt, crediting ``DC:<dc>:AVAILABLE`` from the vendor."""
        if self._receipts.has(draft.grn_id):
            raise DomainError(
                "CONFLICT", f"Goods receipt '{draft.grn_id}' already exists."
            )
        order = self._orders.get(draft.spo_id)
        if order.status not in RECEIVABLE_SPO_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                f"Supplier purchase order '{order.spo_id}' cannot be received "
                f"in status '{order.status}'.",
            )
        sku = self._catalog.get_sku(order.sku_id)
        pack = self._packs.resolve(sku, order.supplier_id)
        quantity_each = convert_to_each(pack, draft.quantity, draft.unit)
        total_received_each = order.received_each + quantity_each
        if total_received_each > order.ordered_each:
            raise DomainError(
                "INVALID_STATE",
                f"Receiving {quantity_each} would bring supplier purchase order "
                f"'{order.spo_id}' to {total_received_each} of its "
                f"{order.ordered_each} ordered EACH.",
            )
        updated = order.with_receipt(quantity_each)
        note = GoodsReceiptNote(
            grn_id=draft.grn_id,
            spo_id=updated.spo_id,
            dc_id=updated.dc_id,
            sku_id=updated.sku_id,
            received_each=quantity_each,
            total_received_each=updated.received_each,
            status=updated.status,
        )
        self._ledger.record(
            movement_id=grn_movement_id(note.grn_id),
            from_bucket=EXTERNAL_VENDOR_BUCKET,
            to_bucket=dc_available_bucket(updated.dc_id),
            sku_id=updated.sku_id,
            quantity_each=quantity_each,
            occurred_at=self._clock.date_or_clock(draft.occurred_at),
            cause_ref=CauseRef(op="receive_supplier_goods", id=note.grn_id),
        )
        self._orders.replace(updated)
        self._receipts.add(note)
        self._outbox.append(
            EVENT_SPO_RECEIVED,
            entity_id=note.spo_id,
            dc_id=note.dc_id,
            sku_id=note.sku_id,
            quantity_each=quantity_each,
            amount=0,
        )
        return note
