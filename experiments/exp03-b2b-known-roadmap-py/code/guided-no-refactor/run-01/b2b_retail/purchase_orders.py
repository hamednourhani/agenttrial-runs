"""Store replenishment purchase orders and their in-memory book."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from .contract import DomainError
from .master_data import UNITS, MasterData
from .validation import (
    optional_non_empty_text,
    require_enum,
    require_list,
    require_mapping,
    require_non_empty_text,
    require_positive_int,
)

STATUS_RESERVED = "RESERVED"
STATUS_DISPATCHED = "DISPATCHED"
STATUS_SPLIT = "SPLIT"
STATUS_BACKORDERED = "BACKORDERED"
STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
STATUS_STAGED = "STAGED"
STATUS_DELIVERED = "DELIVERED"
STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
STATUS_CANCELLED = "CANCELLED"
STATUS_EXPIRED = "EXPIRED"
STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"

# Statuses of a root PO whose children still roll up into it.
ROLLUP_ROOT_STATUSES: tuple[str, ...] = (STATUS_SPLIT, STATUS_PARTIALLY_CANCELLED)

INVALID_STATE = "INVALID_STATE"
INVALID_ARGUMENT = "INVALID_ARGUMENT"
DUPLICATE_ENTITY = "DUPLICATE_ENTITY"
NOT_FOUND = "NOT_FOUND"

_UNSET: Any = object()

# Requested/reported quantities keyed by the charged credit bucket's `(sku_id, supplier_id)`.
LineKey = tuple[str, str]
# PO credit attribution: one `(sku_id, supplier_id, quantity_each)` entry per credit bucket.
SupplierQuantity = tuple[str, str, int]


@dataclass(frozen=True)
class PurchaseOrderLine:
    sku_id: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "quantity_each": self.quantity_each}


@dataclass(frozen=True)
class PurchaseOrder:
    po_id: str
    store_id: str
    dc_id: str
    status: str
    total_cost: int
    lines: tuple[PurchaseOrderLine, ...]
    children: tuple[str, ...] = ()
    shipment_id: str | None = None
    pending_shipment_id: str | None = None
    unit_price: int = 0
    expires_at: str | None = None
    supplier_quantities: tuple[SupplierQuantity, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "lines": [line.to_dict() for line in self.lines],
        }
        if self.children:
            payload["children"] = list(self.children)
        return payload

    def charged_by_supplier(self) -> dict[str, int]:
        """The supplier credit buckets this PO was charged, and how much each."""
        totals: dict[str, int] = {}
        for _, supplier_id, quantity_each in self.supplier_quantities:
            totals[supplier_id] = (
                totals.get(supplier_id, 0) + quantity_each * self.unit_price
            )
        return {supplier_id: amount for supplier_id, amount in totals.items() if amount > 0}

    def suppliers_for_sku(self, sku_id: str) -> tuple[str, ...]:
        """Every supplier this PO holds `sku_id` under, in declaration order."""
        suppliers: list[str] = []
        for entry_sku_id, supplier_id, quantity_each in self.supplier_quantities:
            if entry_sku_id != sku_id or quantity_each <= 0:
                continue
            if supplier_id not in suppliers:
                suppliers.append(supplier_id)
        return tuple(suppliers)


def supplier_quantities_from(
    quantities: Mapping[LineKey, int]
) -> tuple[SupplierQuantity, ...]:
    """Freeze `(sku_id, supplier_id)` keyed quantities into immutable PO entries."""
    return tuple(
        (sku_id, supplier_id, quantity_each)
        for (sku_id, supplier_id), quantity_each in quantities.items()
        if quantity_each > 0
    )


def totals_by_sku(lines: tuple[PurchaseOrderLine, ...]) -> dict[str, int]:
    """Aggregate EACH per SKU across PO lines (a PO may repeat a SKU)."""
    totals: dict[str, int] = {}
    for line in lines:
        totals[line.sku_id] = totals.get(line.sku_id, 0) + line.quantity_each
    return totals


def quantities_by_sku(quantities: Mapping[LineKey, int]) -> dict[str, int]:
    """Collapse `(sku_id, supplier_id)` keyed quantities into per-SKU EACH totals."""
    totals: dict[str, int] = {}
    for (sku_id, _), quantity_each in quantities.items():
        totals[sku_id] = totals.get(sku_id, 0) + quantity_each
    return totals


def quantities_by_supplier(quantities: Mapping[LineKey, int]) -> dict[str, int]:
    """Collapse `(sku_id, supplier_id)` keyed quantities into per-supplier EACH totals."""
    totals: dict[str, int] = {}
    for (_, supplier_id), quantity_each in quantities.items():
        totals[supplier_id] = totals.get(supplier_id, 0) + quantity_each
    return totals


def reduce_supplier_quantities(
    entries: tuple[SupplierQuantity, ...],
    deltas: Mapping[str, int],
) -> tuple[tuple[SupplierQuantity, ...], dict[str, int]]:
    """Reduce per-SKU deltas across the PO's supplier entries in declaration order.

    Returns the remaining entries (positive quantities only) plus the removed EACH per
    supplier, so partial refunds follow exactly the buckets that were charged.
    """
    pending = dict(deltas)
    remaining: list[SupplierQuantity] = []
    removed_by_supplier: dict[str, int] = {}
    for sku_id, supplier_id, quantity_each in entries:
        reduction = min(pending.get(sku_id, 0), quantity_each)
        if reduction > 0:
            pending[sku_id] -= reduction
            removed_by_supplier[supplier_id] = (
                removed_by_supplier.get(supplier_id, 0) + reduction
            )
        if quantity_each - reduction > 0:
            remaining.append((sku_id, supplier_id, quantity_each - reduction))
    return tuple(remaining), removed_by_supplier


def parse_requested_lines(
    master: MasterData, request: Mapping[str, Any]
) -> dict[LineKey, int]:
    """Aggregate requested `lines` into per-`(sku_id, supplier_id)` EACH.

    Each line's supplier is its own `supplier_id` when provided, otherwise the SKU's
    default registered supplier, so multi-supplier POs keep credit buckets separate.
    """
    raw_lines = require_list(request, "lines")
    if not raw_lines:
        raise DomainError(INVALID_ARGUMENT, "'lines' must be a non-empty list.")
    aggregated: dict[LineKey, int] = {}
    for index, raw_line in enumerate(raw_lines):
        line = require_mapping(raw_line, f"lines[{index}]")
        sku_id = require_non_empty_text(line, "sku_id")
        sku = master.require_sku(sku_id)
        quantity = require_positive_int(line, "quantity")
        unit = require_enum(line, "unit", UNITS)
        supplier_id = optional_non_empty_text(line, "supplier_id")
        quantity_each = master.to_each(sku_id, quantity, unit, supplier_id)
        resolved_supplier_id = supplier_id if supplier_id is not None else sku.supplier_id
        key = (sku_id, resolved_supplier_id)
        aggregated[key] = aggregated.get(key, 0) + quantity_each
    return aggregated


class PurchaseOrderBook:
    """Owns store replenishment POs; the only place PO status changes."""

    def __init__(self) -> None:
        self._orders: dict[str, PurchaseOrder] = {}

    def exists(self, po_id: str) -> bool:
        return po_id in self._orders

    def add(self, order: PurchaseOrder) -> None:
        if order.po_id in self._orders:
            raise DomainError(DUPLICATE_ENTITY, f"PO '{order.po_id}' already exists.")
        self._orders[order.po_id] = order

    def get(self, po_id: str) -> PurchaseOrder:
        order = self._orders.get(po_id)
        if order is None:
            raise DomainError(NOT_FOUND, f"Unknown PO: '{po_id}'.")
        return order

    def backordered_each(self, dc_id: str, sku_id: str) -> int:
        """Backordered EACH for a SKU at a DC across root and child POs."""
        return sum(
            line.quantity_each
            for order in self._orders.values()
            if order.dc_id == dc_id and order.status == STATUS_BACKORDERED
            for line in order.lines
            if line.sku_id == sku_id
        )

    def children_of(self, po_id: str) -> tuple[PurchaseOrder, ...]:
        """Child POs of a split root, in declaration order (empty for leaf POs)."""
        return tuple(self.get(child_id) for child_id in self.get(po_id).children)

    def parent_of(self, po_id: str) -> PurchaseOrder | None:
        """The split root that owns `po_id` as a child, or None for a leaf/root PO."""
        for order in self._orders.values():
            if po_id in order.children:
                return order
        return None

    def reserved_reservations(self) -> tuple[PurchaseOrder, ...]:
        """Every `RESERVED` PO that carries an expiry date (candidates for auto-expiry)."""
        return tuple(
            order
            for order in self._orders.values()
            if order.status == STATUS_RESERVED and order.expires_at is not None
        )

    def rollup_parent_status(self, po_id: str) -> PurchaseOrder | None:
        """Recompute the split root of `po_id` after a child was cancelled or expired."""
        root = self.parent_of(po_id)
        if root is None or root.status not in ROLLUP_ROOT_STATUSES:
            return None
        child_statuses = {self.get(child_id).status for child_id in root.children}
        if not child_statuses:
            return root
        if child_statuses == {STATUS_CANCELLED}:
            new_status = STATUS_CANCELLED
        elif child_statuses == {STATUS_EXPIRED}:
            new_status = STATUS_EXPIRED
        else:
            new_status = STATUS_PARTIALLY_CANCELLED
        if new_status == root.status:
            return root
        return self.transition(root.po_id, root.status, new_status)

    def transition(
        self,
        po_id: str,
        expected_status: str,
        new_status: str,
        *,
        shipment_id: Any = _UNSET,
        pending_shipment_id: Any = _UNSET,
        lines: Any = _UNSET,
        total_cost: Any = _UNSET,
        supplier_quantities: Any = _UNSET,
    ) -> PurchaseOrder:
        """Single place where PO status, lines, cost, and dispatch/receipt details change."""
        order = self.get(po_id)
        if order.status != expected_status:
            raise DomainError(
                INVALID_STATE,
                f"PO '{po_id}' is in status '{order.status}', expected '{expected_status}'.",
            )
        updates: dict[str, Any] = {"status": new_status}
        if shipment_id is not _UNSET:
            updates["shipment_id"] = shipment_id
        if pending_shipment_id is not _UNSET:
            updates["pending_shipment_id"] = pending_shipment_id
        if lines is not _UNSET:
            updates["lines"] = lines
        if total_cost is not _UNSET:
            updates["total_cost"] = total_cost
        if supplier_quantities is not _UNSET:
            updates["supplier_quantities"] = supplier_quantities
        updated = replace(order, **updates)
        self._orders[po_id] = updated
        return updated
