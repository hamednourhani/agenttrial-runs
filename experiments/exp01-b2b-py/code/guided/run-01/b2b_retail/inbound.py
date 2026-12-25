"""Inbound supplier flow: supplier PO acknowledgment (EDI 855) and DC dock receiving."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from b2b_retail.errors import (
    duplicate_id,
    invalid_state,
    not_found,
    over_receipt,
)
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.lifecycle import LifecycleService
from b2b_retail.master_data import MasterData
from b2b_retail.order_rules import (
    OrderRulesService,
    require_exact_multiple,
    require_minimum,
)
from b2b_retail.outbox import EVENT_SPO_RECEIVED, EventOutbox
from b2b_retail.uom import convert_to_each
from b2b_retail.vendor_packs import VendorPackService

SPO_STATUS_CREATED = "CREATED"
SPO_STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
SPO_STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SPO_STATUS_RECEIVED = "RECEIVED"

# A supplier PO may only be acknowledged once, straight after creation.
ACKNOWLEDGEABLE_STATUSES: tuple[str, ...] = (SPO_STATUS_CREATED,)
# Only an acknowledged PO with remaining quantity can take further receipts.
RECEIVABLE_STATUSES: tuple[str, ...] = (
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)
# Supplier POs still representing stock on order: created, acknowledged or
# partially received, i.e. everything short of fully received.
INBOUND_STATUSES: tuple[str, ...] = (
    SPO_STATUS_CREATED,
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)


@dataclass(frozen=True)
class SupplierPoDraft:
    """A shape-validated `create_supplier_po` request, before business rules."""

    spo_id: str
    supplier_id: str
    dc_id: str
    sku_id: str
    quantity: int
    unit: str


@dataclass(frozen=True)
class SupplierPo:
    """An immutable stored supplier purchase order, quantities expressed in EACH."""

    spo_id: str
    supplier_id: str
    dc_id: str
    sku_id: str
    ordered_each: int
    received_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "spo_id": self.spo_id,
            "supplier_id": self.supplier_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "ordered_each": self.ordered_each,
            "received_each": self.received_each,
            "status": self.status,
        }


@dataclass(frozen=True)
class GrnDraft:
    """A shape-validated `receive_supplier_goods` request, before business rules."""

    grn_id: str
    spo_id: str
    quantity: int
    unit: str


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "grn_id": self.grn_id,
            "spo_id": self.spo_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "received_each": self.received_each,
            "total_received_each": self.total_received_each,
            "status": self.status,
        }


class SupplierPoBook:
    """Owns stored supplier purchase orders; one instance per system."""

    def __init__(self) -> None:
        self._orders: dict[str, SupplierPo] = {}

    def exists(self, spo_id: str) -> bool:
        return spo_id in self._orders

    def add(self, order: SupplierPo) -> SupplierPo:
        if order.spo_id in self._orders:
            raise duplicate_id("supplier_po", order.spo_id)
        self._orders[order.spo_id] = order
        return order

    def replace(self, order: SupplierPo) -> SupplierPo:
        """Store the next state of an existing supplier PO."""
        if order.spo_id not in self._orders:
            raise not_found("supplier_po", order.spo_id)
        self._orders[order.spo_id] = order
        return order

    def require(self, spo_id: str) -> SupplierPo:
        order = self._orders.get(spo_id)
        if order is None:
            raise not_found("supplier_po", spo_id)
        return order

    def orders_at(self, dc_id: str, sku_id: str) -> tuple[SupplierPo, ...]:
        """Return every supplier PO targeting `(dc_id, sku_id)`, in creation order."""
        return tuple(
            order
            for order in self._orders.values()
            if order.dc_id == dc_id and order.sku_id == sku_id
        )

    def open_remaining_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the still-outstanding EACH of the supplier POs inbound to a location.

        Only a supplier PO that still represents stock on order counts: created,
        acknowledged or partially received.
        """
        return sum(
            order.ordered_each - order.received_each
            for order in self.orders_at(dc_id, sku_id)
            if order.status in INBOUND_STATUSES
        )


class GoodsReceiptBook:
    """Owns dock receipts and their ids; one instance per system."""

    def __init__(self) -> None:
        self._receipts: dict[str, GoodsReceiptNote] = {}

    def exists(self, grn_id: str) -> bool:
        return grn_id in self._receipts

    def add(self, receipt: GoodsReceiptNote) -> GoodsReceiptNote:
        if receipt.grn_id in self._receipts:
            raise duplicate_id("grn", receipt.grn_id)
        self._receipts[receipt.grn_id] = receipt
        return receipt


class InboundService:
    """Creates supplier POs and credits DC stock as goods are received."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        supplier_orders: SupplierPoBook,
        receipts: GoodsReceiptBook,
        vendor_packs: VendorPackService,
        order_rules: OrderRulesService,
        outbox: EventOutbox,
        lifecycle: LifecycleService,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._orders = supplier_orders
        self._receipts = receipts
        self._vendor_packs = vendor_packs
        self._order_rules = order_rules
        self._outbox = outbox
        self._lifecycle = lifecycle

    def create(self, draft: SupplierPoDraft) -> SupplierPo:
        """Register a supplier PO in CREATED status, converted to EACH.

        Every rule (duplicate id, registration, supplier link, MOQ and whole
        supplier cases) is checked before the PO is stored, so a rejection
        changes nothing.
        """
        if self._orders.exists(draft.spo_id):
            raise duplicate_id("supplier_po", draft.spo_id)
        supplier = self._master_data.require_supplier(draft.supplier_id)
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        self._lifecycle.require_active(sku.sku_id)
        # An unlinked supplier is rejected here, with the pack resolution itself:
        # a PO may only be raised with a supplier that supplies the SKU.
        pack = self._vendor_packs.resolve(sku, supplier.supplier_id)
        ordered_each = convert_to_each(pack, draft.quantity, draft.unit)
        require_minimum(
            ordered_each,
            self._order_rules.moq_each(sku.sku_id, supplier.supplier_id),
            "ordered_each",
        )
        # Only whole supplier cases may be ordered, using this supplier's pack.
        require_exact_multiple(ordered_each, pack.units_per_case, "ordered_each")
        return self._orders.add(
            SupplierPo(
                spo_id=draft.spo_id,
                supplier_id=supplier.supplier_id,
                dc_id=dc.dc_id,
                sku_id=sku.sku_id,
                ordered_each=ordered_each,
                received_each=0,
                status=SPO_STATUS_CREATED,
            )
        )

    def acknowledge(self, spo_id: str) -> SupplierPo:
        """Move a CREATED supplier PO to ACKNOWLEDGED (the EDI 855 acknowledgment)."""
        order = self._orders.require(spo_id)
        require_status(order, ACKNOWLEDGEABLE_STATUSES)
        return self._orders.replace(replace(order, status=SPO_STATUS_ACKNOWLEDGED))

    def receive(self, draft: GrnDraft, *, stamp: MovementStamp) -> GoodsReceiptNote:
        """Credit a DC's available stock from the vendor and record the receipt.

        Every rule, including the over-receipt invariant, is checked before the
        ledger or the PO is touched, so a rejection changes nothing. The credit
        movement is attributed to the receiving GRN.
        """
        if self._receipts.exists(draft.grn_id):
            raise duplicate_id("grn", draft.grn_id)
        order = self._orders.require(draft.spo_id)
        require_receivable(order)
        sku = self._master_data.require_sku(order.sku_id)
        # Receipts convert with the pack configuration of the PO's own supplier.
        pack = self._vendor_packs.resolve(sku, order.supplier_id)
        quantity_each = convert_to_each(pack, draft.quantity, draft.unit)
        total_received_each = order.received_each + quantity_each
        if total_received_each > order.ordered_each:
            raise over_receipt(
                order.spo_id, order.ordered_each, order.received_each, quantity_each
            )
        status = receipt_status(order.ordered_each, total_received_each)
        self._ledger.record_receipt(
            order.dc_id,
            order.sku_id,
            quantity_each,
            meta=stamp.for_entity(draft.grn_id),
        )
        self._orders.replace(
            replace(order, received_each=total_received_each, status=status)
        )
        receipt = self._receipts.add(
            GoodsReceiptNote(
                grn_id=draft.grn_id,
                spo_id=order.spo_id,
                dc_id=order.dc_id,
                sku_id=order.sku_id,
                received_each=quantity_each,
                total_received_each=total_received_each,
                status=status,
            )
        )
        self._outbox.append(
            event_type=EVENT_SPO_RECEIVED,
            entity_id=order.spo_id,
            dc_id=order.dc_id,
            sku_id=order.sku_id,
            quantity_each=quantity_each,
            amount=0,
        )
        return receipt


def require_status(order: SupplierPo, allowed: tuple[str, ...]) -> None:
    """Reject a supplier PO whose status does not permit the requested transition."""
    if order.status not in allowed:
        raise invalid_state("supplier_po", order.spo_id, order.status, allowed)


def require_receivable(order: SupplierPo) -> None:
    """Reject a supplier PO that cannot take another dock receipt."""
    require_status(order, RECEIVABLE_STATUSES)


def receipt_status(ordered_each: int, total_received_each: int) -> str:
    """Return the supplier PO status implied by its cumulative received quantity."""
    if total_received_each == ordered_each:
        return SPO_STATUS_RECEIVED
    return SPO_STATUS_PARTIALLY_RECEIVED
