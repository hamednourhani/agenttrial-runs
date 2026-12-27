"""Dock-to-staging cross-docking: supplier deliveries fulfill backordered store POs.

Stock lands on `DC:<id>:INBOUND_DOCK` and moves straight to `DC:<id>:OUTBOUND_STAGING`
without ever touching `DC:<id>:AVAILABLE`.
"""

from __future__ import annotations

from typing import Any

from .contract import DomainError
from .credit import CreditService
from .inbound import (
    OVER_RECEIPT,
    STATUS_ACKNOWLEDGED,
    STATUS_PARTIALLY_RECEIVED,
    InboundService,
)
from .ledger import (
    EXTERNAL_VENDOR,
    StockLedger,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from .master_data import UNITS, MasterData
from .outbox import PO_STAGED, EventOutbox
from .purchase_orders import (
    DUPLICATE_ENTITY,
    INVALID_STATE,
    NOT_FOUND,
    STATUS_BACKORDERED,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    SupplierQuantity,
    supplier_quantities_from,
)
from .reconciliation import FreezeRegistry
from .validation import require_enum, require_non_empty_text, require_positive_int

_RECEIVABLE_SPO_STATUSES = (STATUS_ACKNOWLEDGED, STATUS_PARTIALLY_RECEIVED)


class CrossDockService:
    """Owns cross-dock receipts against backordered store POs for one system instance."""

    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        freezes: FreezeRegistry,
        inbound: InboundService,
        credit: CreditService,
        outbox: EventOutbox,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._orders = orders
        self._freezes = freezes
        self._inbound = inbound
        self._credit = credit
        self._outbox = outbox
        self._partial_cross_docks: dict[str, int] = {}

    def receive_cross_dock(self, request: dict[str, Any]) -> dict[str, Any]:
        grn_id = require_non_empty_text(request, "grn_id")
        self._inbound.require_new_grn(grn_id)
        spo_id = require_non_empty_text(request, "spo_id")
        spo = self._inbound.require_supplier_po(spo_id)
        if spo.status not in _RECEIVABLE_SPO_STATUSES:
            raise DomainError(
                INVALID_STATE,
                f"Supplier PO '{spo_id}' is in status '{spo.status}' and cannot cross-dock.",
            )
        target_po_id = require_non_empty_text(request, "target_po_id")
        target = self._orders.get(target_po_id)
        if target.status != STATUS_BACKORDERED:
            raise DomainError(
                INVALID_STATE,
                f"PO '{target_po_id}' is in status '{target.status}', "
                f"expected '{STATUS_BACKORDERED}'.",
            )
        line_index = self._matching_line_index(target, spo.dc_id, spo.sku_id)
        line = target.lines[line_index]
        self._freezes.require_unfrozen(spo.dc_id, (spo.sku_id,))

        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        quantity_each = self._master.to_each(spo.sku_id, quantity, unit, spo.supplier_id)
        if spo.received_each + quantity_each > spo.ordered_each:
            raise DomainError(
                OVER_RECEIPT,
                f"Receiving {quantity_each} would exceed ordered {spo.ordered_each} "
                f"for '{spo_id}'.",
            )
        if quantity_each > line.quantity_each:
            raise DomainError(
                OVER_RECEIPT,
                f"Cross-docking {quantity_each} exceeds the backordered line quantity "
                f"{line.quantity_each} on PO '{target_po_id}'.",
            )

        unit_price = target.unit_price
        supplier_id = self._charge_supplier(target, spo.sku_id, spo.supplier_id)
        cost = quantity_each * unit_price
        self._credit.require_headroom(target.store_id, supplier_id, cost)

        remaining_backorder_each = line.quantity_each - quantity_each
        staged_po_id = target_po_id
        if remaining_backorder_each > 0:
            staged_po_id = f"{target_po_id}-CD-{self._next_partial_index(target_po_id)}"
            if self._orders.exists(staged_po_id):
                raise DomainError(
                    DUPLICATE_ENTITY, f"PO '{staged_po_id}' already exists."
                )

        # Nothing below can fail: every effect is pre-validated above.
        dock_bucket = dc_inbound_dock_bucket(spo.dc_id)
        staging_bucket = dc_outbound_staging_bucket(spo.dc_id)
        self._ledger.post(
            f"CROSS_DOCK:{grn_id}:DOCK", EXTERNAL_VENDOR, dock_bucket, spo.sku_id, quantity_each
        )
        self._ledger.post(
            f"CROSS_DOCK:{grn_id}:STAGING", dock_bucket, staging_bucket, spo.sku_id, quantity_each
        )
        updated_spo = self._inbound.apply_receipt(spo_id, quantity_each)
        self._inbound.register_grn(grn_id)
        self._credit.charge(target.store_id, supplier_id, cost)

        if remaining_backorder_each == 0:
            self._orders.transition(
                target_po_id,
                STATUS_BACKORDERED,
                STATUS_STAGED,
                supplier_quantities=supplier_quantities_from(
                    {(spo.sku_id, supplier_id): quantity_each}
                ),
            )
        else:
            self._stage_child(
                target,
                staged_po_id,
                spo.sku_id,
                quantity_each,
                unit_price,
                supplier_id,
            )
            remaining_lines = (
                target.lines[:line_index]
                + (PurchaseOrderLine(sku_id=spo.sku_id, quantity_each=remaining_backorder_each),)
                + target.lines[line_index + 1 :]
            )
            remaining_quantities = self._remaining_supplier_quantities(
                target, spo.sku_id, supplier_id, remaining_backorder_each
            )
            remaining_cost = (
                remaining_backorder_each * unit_price if target.total_cost > 0 else 0
            )
            self._orders.transition(
                target_po_id,
                STATUS_BACKORDERED,
                STATUS_BACKORDERED,
                lines=remaining_lines,
                total_cost=remaining_cost,
                supplier_quantities=remaining_quantities,
            )
            self._partial_cross_docks[target_po_id] = (
                self._partial_cross_docks.get(target_po_id, 0) + 1
            )

        self._outbox.append(
            PO_STAGED,
            entity_id=staged_po_id,
            store_id=target.store_id,
            dc_id=spo.dc_id,
            sku_id=spo.sku_id,
            quantity_each=quantity_each,
            amount=cost,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": spo.dc_id,
            "sku_id": spo.sku_id,
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining_backorder_each,
            "spo_status": updated_spo.status,
        }

    # --- helpers ---------------------------------------------------------

    def _matching_line_index(self, target: PurchaseOrder, dc_id: str, sku_id: str) -> int:
        """Index of the single target-PO line for `(dc_id, sku_id)`."""
        if target.dc_id != dc_id:
            raise DomainError(
                NOT_FOUND,
                f"PO '{target.po_id}' is not routed to DC '{dc_id}'.",
            )
        matches = [
            index for index, line in enumerate(target.lines) if line.sku_id == sku_id
        ]
        if not matches:
            raise DomainError(
                NOT_FOUND, f"PO '{target.po_id}' has no line for SKU '{sku_id}'."
            )
        if len(matches) > 1:
            raise DomainError(
                INVALID_STATE,
                f"PO '{target.po_id}' has {len(matches)} lines for SKU '{sku_id}'; "
                "cross-docking requires exactly one.",
            )
        return matches[0]

    def _charge_supplier(self, target: PurchaseOrder, sku_id: str, spo_supplier_id: str) -> str:
        """The `(store, supplier)` credit bucket a cross-dock of `sku_id` charges.

        The target PO's supplier for the SKU is authoritative; when the PO holds the SKU
        under several suppliers the delivering supplier PO breaks the tie.
        """
        suppliers = target.suppliers_for_sku(sku_id)
        if len(suppliers) == 1:
            return suppliers[0]
        if not suppliers:
            return self._master.require_sku(sku_id).supplier_id
        return spo_supplier_id

    @staticmethod
    def _remaining_supplier_quantities(
        target: PurchaseOrder, sku_id: str, supplier_id: str, remaining_each: int
    ) -> tuple[SupplierQuantity, ...]:
        """The target PO's credit attribution after a partial cross-dock of `sku_id`."""
        remaining: list[SupplierQuantity] = []
        placed = False
        for entry_sku_id, entry_supplier_id, quantity_each in target.supplier_quantities:
            if entry_sku_id != sku_id:
                remaining.append((entry_sku_id, entry_supplier_id, quantity_each))
                continue
            if not placed:
                remaining.append((sku_id, supplier_id, remaining_each))
                placed = True
        if not placed:
            remaining.append((sku_id, supplier_id, remaining_each))
        return tuple(remaining)

    def _next_partial_index(self, target_po_id: str) -> int:
        """1-based index of the next partial cross-dock child for a target PO."""
        return self._partial_cross_docks.get(target_po_id, 0) + 1

    def _stage_child(
        self,
        target: PurchaseOrder,
        staged_po_id: str,
        sku_id: str,
        quantity_each: int,
        unit_price: int,
        supplier_id: str,
    ) -> None:
        self._orders.add(
            PurchaseOrder(
                po_id=staged_po_id,
                store_id=target.store_id,
                dc_id=target.dc_id,
                status=STATUS_STAGED,
                total_cost=quantity_each * unit_price,
                lines=(PurchaseOrderLine(sku_id=sku_id, quantity_each=quantity_each),),
                unit_price=unit_price,
                supplier_quantities=supplier_quantities_from(
                    {(sku_id, supplier_id): quantity_each}
                ),
            )
        )
