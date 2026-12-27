"""Inbound supplier POs (EDI 855 acknowledgment) and DC dock receiving (GRNs)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .contract import DomainError
from .ledger import EXTERNAL_VENDOR, StockLedger, dc_available_bucket
from .master_data import UNITS, MasterData
from .order_rules import OrderRules
from .outbox import SPO_RECEIVED, EventOutbox
from .validation import (
    require_enum,
    require_non_empty_text,
    require_positive_int,
)

STATUS_CREATED = "CREATED"
STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
STATUS_RECEIVED = "RECEIVED"

DUPLICATE_ENTITY = "DUPLICATE_ENTITY"
NOT_FOUND = "NOT_FOUND"
INVALID_STATE = "INVALID_STATE"
OVER_RECEIPT = "OVER_RECEIPT"
MOQ_VIOLATION = "MOQ_VIOLATION"
CASE_MULTIPLE_VIOLATION = "CASE_MULTIPLE_VIOLATION"


@dataclass(frozen=True)
class SupplierPurchaseOrder:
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


class InboundService:
    """Owns supplier POs and goods-received notes for one system instance."""

    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        rules: OrderRules,
        outbox: EventOutbox,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._rules = rules
        self._outbox = outbox
        self._orders: dict[str, SupplierPurchaseOrder] = {}
        self._grn_ids: set[str] = set()

    def create_supplier_po(self, request: dict[str, Any]) -> dict[str, Any]:
        spo_id = require_non_empty_text(request, "spo_id")
        if spo_id in self._orders:
            raise DomainError(DUPLICATE_ENTITY, f"Supplier PO '{spo_id}' already exists.")
        supplier_id = require_non_empty_text(request, "supplier_id")
        self._master.require_supplier(supplier_id)
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        self._master.require_supplier_for_sku(sku_id, supplier_id)
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        ordered_each = self._master.to_each(sku_id, quantity, unit, supplier_id)
        moq_each = self._rules.moq_each(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise DomainError(
                MOQ_VIOLATION,
                f"Ordered {ordered_each} is below the MOQ {moq_each} for SKU '{sku_id}' "
                f"and supplier '{supplier_id}'.",
            )
        units_per_case, _ = self._master.pack_sizes(sku_id, supplier_id)
        if ordered_each % units_per_case != 0:
            raise DomainError(
                CASE_MULTIPLE_VIOLATION,
                f"Ordered {ordered_each} is not a whole number of cases "
                f"({units_per_case} units per case) for SKU '{sku_id}' "
                f"and supplier '{supplier_id}'.",
            )
        order = SupplierPurchaseOrder(
            spo_id=spo_id,
            supplier_id=supplier_id,
            dc_id=dc_id,
            sku_id=sku_id,
            ordered_each=ordered_each,
            received_each=0,
            status=STATUS_CREATED,
        )
        self._orders[spo_id] = order
        return order.to_dict()

    def acknowledge_supplier_po(self, request: dict[str, Any]) -> dict[str, Any]:
        spo_id = require_non_empty_text(request, "spo_id")
        order = self.require_supplier_po(spo_id)
        if order.status != STATUS_CREATED:
            raise DomainError(
                INVALID_STATE,
                f"Supplier PO '{spo_id}' is in status '{order.status}', expected '{STATUS_CREATED}'.",
            )
        acknowledged = replace(order, status=STATUS_ACKNOWLEDGED)
        self._orders[spo_id] = acknowledged
        return acknowledged.to_dict()

    def receive_supplier_goods(self, request: dict[str, Any]) -> dict[str, Any]:
        grn_id = require_non_empty_text(request, "grn_id")
        self.require_new_grn(grn_id)
        spo_id = require_non_empty_text(request, "spo_id")
        order = self.require_supplier_po(spo_id)
        if order.status not in (STATUS_ACKNOWLEDGED, STATUS_PARTIALLY_RECEIVED):
            raise DomainError(
                INVALID_STATE,
                f"Supplier PO '{spo_id}' is in status '{order.status}' and cannot receive goods.",
            )
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        quantity_each = self._master.to_each(
            order.sku_id, quantity, unit, order.supplier_id
        )
        if order.received_each + quantity_each > order.ordered_each:
            raise DomainError(
                OVER_RECEIPT,
                f"Receiving {quantity_each} would exceed ordered {order.ordered_each} for '{spo_id}'.",
            )

        self._ledger.post(
            grn_id,
            EXTERNAL_VENDOR,
            dc_available_bucket(order.dc_id),
            order.sku_id,
            quantity_each,
        )
        # Nothing below can fail: the receipt was pre-validated above.
        updated = self.apply_receipt(spo_id, quantity_each)
        self.register_grn(grn_id)
        self._outbox.append(
            SPO_RECEIVED,
            entity_id=spo_id,
            store_id=None,
            dc_id=order.dc_id,
            sku_id=order.sku_id,
            quantity_each=quantity_each,
            amount=0,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": order.dc_id,
            "sku_id": order.sku_id,
            "received_each": quantity_each,
            "total_received_each": updated.received_each,
            "status": updated.status,
        }

    # --- GRN + receipt bookkeeping (shared with cross-docking) ----------

    def require_new_grn(self, grn_id: str) -> None:
        """Reject a GRN id that was already used, however the goods were received."""
        if grn_id in self._grn_ids:
            raise DomainError(DUPLICATE_ENTITY, f"GRN '{grn_id}' already exists.")

    def register_grn(self, grn_id: str) -> None:
        """Claim a GRN id; uniqueness is shared across all receiving operations."""
        self.require_new_grn(grn_id)
        self._grn_ids.add(grn_id)

    def apply_receipt(self, spo_id: str, quantity_each: int) -> SupplierPurchaseOrder:
        """Advance `received_each`/status after a pre-validated receipt of `quantity_each`."""
        order = self.require_supplier_po(spo_id)
        total_received_each = order.received_each + quantity_each
        if total_received_each > order.ordered_each:
            raise DomainError(
                OVER_RECEIPT,
                f"Receiving {quantity_each} would exceed ordered {order.ordered_each} for '{spo_id}'.",
            )
        status = (
            STATUS_RECEIVED
            if total_received_each == order.ordered_each
            else STATUS_PARTIALLY_RECEIVED
        )
        updated = replace(order, received_each=total_received_each, status=status)
        self._orders[spo_id] = updated
        return updated

    def require_supplier_po(self, spo_id: str) -> SupplierPurchaseOrder:
        """Look up a supplier PO or raise `NOT_FOUND`."""
        order = self._orders.get(spo_id)
        if order is None:
            raise DomainError(NOT_FOUND, f"Unknown supplier PO: '{spo_id}'.")
        return order

    def inbound_remaining_each(self, dc_id: str, sku_id: str) -> int:
        """Outstanding `ordered_each - received_each` on open supplier POs for a location."""
        open_statuses = (STATUS_CREATED, STATUS_ACKNOWLEDGED, STATUS_PARTIALLY_RECEIVED)
        return sum(
            order.ordered_each - order.received_each
            for order in self._orders.values()
            if order.dc_id == dc_id
            and order.sku_id == sku_id
            and order.status in open_statuses
        )
