from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any

from .contract import (
    ERROR_CONFLICT,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .ledger import EXTERNAL_VENDOR, MovementRequest, StockLedger, dc_available_bucket
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import EVENT_SPO_RECEIVED, EventOutbox
from .sku_lifecycle import SkuLifecycleRegistry
from .uom import require_unit
from .validation import require_positive_int, require_text

SPO_STATUS_CREATED = "CREATED"
SPO_STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
SPO_STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SPO_STATUS_RECEIVED = "RECEIVED"
RECEIVABLE_STATUSES: tuple[str, ...] = (
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)
INBOUND_STATUSES: tuple[str, ...] = (
    SPO_STATUS_CREATED,
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)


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


class ReceivingService:
    """Upstream supplier POs (EDI 855) and DC dock receiving (GRN)."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        order_rules: OrderRules,
        outbox: EventOutbox,
        lifecycle: SkuLifecycleRegistry,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._order_rules = order_rules
        self._outbox = outbox
        self._lifecycle = lifecycle
        self._orders: dict[str, SupplierPurchaseOrder] = {}
        self._grn_ids: set[str] = set()

    def create_supplier_po(
        self,
        *,
        spo_id: str,
        supplier_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
    ) -> dict[str, Any]:
        if spo_id in self._orders:
            raise DomainError(
                ERROR_CONFLICT, f"Supplier PO '{spo_id}' already exists."
            )
        self._master.require_supplier(supplier_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        self._lifecycle.require_orderable((sku.sku_id,))
        pack = self._master.resolve_pack(sku.sku_id, supplier_id)
        ordered_each = pack.to_each(quantity, unit)
        if ordered_each % pack.units_per_case != 0:
            raise DomainError(
                ERROR_VALIDATION,
                f"Ordered quantity {ordered_each} each for SKU '{sku.sku_id}' from supplier "
                f"'{supplier_id}' must be a whole number of cases of {pack.units_per_case}.",
            )
        moq_each = self._order_rules.moq_each(sku.sku_id, supplier_id)
        if ordered_each < moq_each:
            raise DomainError(
                ERROR_VALIDATION,
                f"Ordered quantity {ordered_each} each for SKU '{sku.sku_id}' from supplier "
                f"'{supplier_id}' is below the minimum order quantity of {moq_each}.",
            )
        order = SupplierPurchaseOrder(
            spo_id=spo_id,
            supplier_id=supplier_id,
            dc_id=dc_id,
            sku_id=sku.sku_id,
            ordered_each=ordered_each,
            received_each=0,
            status=SPO_STATUS_CREATED,
        )
        self._orders[spo_id] = order
        return order.to_dict()

    def acknowledge_supplier_po(self, *, spo_id: str) -> dict[str, Any]:
        order = self.require_order(spo_id)
        if order.status != SPO_STATUS_CREATED:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Supplier PO '{spo_id}' is '{order.status}' and cannot be acknowledged.",
            )
        acknowledged = replace(order, status=SPO_STATUS_ACKNOWLEDGED)
        self._orders[spo_id] = acknowledged
        return acknowledged.to_dict()

    def receive_supplier_goods(
        self,
        *,
        grn_id: str,
        spo_id: str,
        quantity: int,
        unit: str,
    ) -> dict[str, Any]:
        self.require_new_grn(grn_id)
        order = self.require_receivable_order(spo_id)
        quantity_each = self.quantity_each_for(order, quantity, unit)
        self.require_within_ordered(order, quantity_each)
        self._ledger.record(
            MovementRequest(
                movement_id=f"GRN:{grn_id}",
                from_bucket=EXTERNAL_VENDOR,
                to_bucket=dc_available_bucket(order.dc_id),
                sku_id=order.sku_id,
                quantity_each=quantity_each,
                cause_id=grn_id,
            )
        )
        updated = self.apply_receipt(spo_id, quantity_each)
        self.register_grn(grn_id)
        self._outbox.append(
            event_type=EVENT_SPO_RECEIVED,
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

    # --- shared GRN / SPO receipt rules -----------------------------------

    def require_new_grn(self, grn_id: str) -> None:
        """Reject a goods-received note id already recorded by any receiving path."""
        if grn_id in self._grn_ids:
            raise DomainError(
                ERROR_CONFLICT, f"Goods-received note '{grn_id}' already exists."
            )

    def register_grn(self, grn_id: str) -> None:
        """Consume a GRN id once its goods have been recorded."""
        self._grn_ids.add(grn_id)

    def require_receivable_order(self, spo_id: str) -> SupplierPurchaseOrder:
        """Return an SPO that is still allowed to receive goods."""
        order = self.require_order(spo_id)
        if order.status not in RECEIVABLE_STATUSES:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Supplier PO '{spo_id}' is '{order.status}' and cannot receive goods.",
            )
        return order

    def quantity_each_for(self, order: SupplierPurchaseOrder, quantity: int, unit: str) -> int:
        """Convert a received quantity to EACH under the SPO's supplier pack."""
        sku = self._master.require_sku(order.sku_id)
        pack = self._master.resolve_pack(sku.sku_id, order.supplier_id)
        return pack.to_each(quantity, unit)

    def require_within_ordered(self, order: SupplierPurchaseOrder, quantity_each: int) -> int:
        """Single over-receipt invariant; returns the SPO's new total received EACH."""
        total_received = order.received_each + quantity_each
        if total_received > order.ordered_each:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Receiving {quantity_each} each would exceed the ordered {order.ordered_each}.",
            )
        return total_received

    def apply_receipt(self, spo_id: str, quantity_each: int) -> SupplierPurchaseOrder:
        """Advance an SPO's received quantity and status after its goods are recorded."""
        order = self.require_order(spo_id)
        total_received = self.require_within_ordered(order, quantity_each)
        status = (
            SPO_STATUS_RECEIVED
            if total_received == order.ordered_each
            else SPO_STATUS_PARTIALLY_RECEIVED
        )
        updated = replace(order, received_each=total_received, status=status)
        self._orders[spo_id] = updated
        return updated

    def record_planned_order(
        self,
        *,
        spo_id: str,
        supplier_id: str,
        dc_id: str,
        sku_id: str,
        ordered_each: int,
    ) -> SupplierPurchaseOrder:
        """Register an SPO whose quantities were planned outside this service.

        Replenishment planning already applied its own case-rounding and MOQ
        rules, so the order is stored exactly as planned in status `CREATED`.
        """
        if spo_id in self._orders:
            raise DomainError(
                ERROR_CONFLICT, f"Supplier PO '{spo_id}' already exists."
            )
        order = SupplierPurchaseOrder(
            spo_id=spo_id,
            supplier_id=supplier_id,
            dc_id=dc_id,
            sku_id=sku_id,
            ordered_each=ordered_each,
            received_each=0,
            status=SPO_STATUS_CREATED,
        )
        self._orders[spo_id] = order
        return order

    def has_order(self, spo_id: str) -> bool:
        """Whether any supplier PO already owns `spo_id`."""
        return spo_id in self._orders

    def inbound_each(self, dc_id: str, sku_id: str) -> int:
        """Unreceived EACH still inbound to `(dc_id, sku_id)` across open supplier POs."""
        return sum(
            order.ordered_each - order.received_each
            for order in self._orders.values()
            if order.status in INBOUND_STATUSES
            and order.dc_id == dc_id
            and order.sku_id == sku_id
        )

    def require_order(self, spo_id: str) -> SupplierPurchaseOrder:
        """Return supplier PO `spo_id`, the owner of its `supplier_id`."""
        order = self._orders.get(spo_id)
        if order is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Supplier PO '{spo_id}' does not exist."
            )
        return order

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every supplier PO and consumed GRN id."""
        return copy.deepcopy({"orders": self._orders, "grn_ids": self._grn_ids})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the supplier-PO registry and GRN ids with fresh deep copies."""
        state = copy.deepcopy(snapshot)
        self._orders = state["orders"]
        self._grn_ids = state["grn_ids"]


# --- operation handlers ---------------------------------------------------


def _create_supplier_po(service: ReceivingService, request: Request) -> dict[str, Any]:
    return service.create_supplier_po(
        spo_id=require_text(request.get("spo_id"), "spo_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
    )


def _acknowledge_supplier_po(service: ReceivingService, request: Request) -> dict[str, Any]:
    return service.acknowledge_supplier_po(
        spo_id=require_text(request.get("spo_id"), "spo_id"),
    )


def _receive_supplier_goods(service: ReceivingService, request: Request) -> dict[str, Any]:
    return service.receive_supplier_goods(
        grn_id=require_text(request.get("grn_id"), "grn_id"),
        spo_id=require_text(request.get("spo_id"), "spo_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
    )


def handlers(service: ReceivingService) -> dict[str, Handler]:
    return {
        "create_supplier_po": lambda request: _create_supplier_po(service, request),
        "acknowledge_supplier_po": lambda request: _acknowledge_supplier_po(service, request),
        "receive_supplier_goods": lambda request: _receive_supplier_goods(service, request),
    }
