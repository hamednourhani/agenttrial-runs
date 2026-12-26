from __future__ import annotations

import copy
from typing import Any

from .contract import Handler, Request
from .credit import CreditRegistry
from .ledger import (
    EXTERNAL_VENDOR,
    MovementRequest,
    StockLedger,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from .outbox import EVENT_PO_STAGED, EventOutbox
from .reconciliation import FreezeRegistry
from .replenishment import (
    PoLine,
    PurchaseOrder,
    ReplenishmentService,
    SupplierPart,
    supplier_costs,
    take_parts,
)
from .receiving import ReceivingService
from .uom import require_unit
from .validation import require_positive_int, require_text


class CrossDockService:
    """Dock-to-staging cross-docking of inbound supplier goods onto backorders."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        receiving: ReceivingService,
        replenishment: ReplenishmentService,
        credit: CreditRegistry,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._freezes = freezes
        self._receiving = receiving
        self._replenishment = replenishment
        self._credit = credit
        self._outbox = outbox
        self._staged_child_counts: dict[str, int] = {}

    def receive_cross_dock(
        self,
        *,
        grn_id: str,
        spo_id: str,
        quantity: int,
        unit: str,
        target_po_id: str,
    ) -> dict[str, Any]:
        """Fulfill a BACKORDERED store PO straight from an inbound supplier delivery.

        Goods flow `EXTERNAL_VENDOR` → `INBOUND_DOCK` → `OUTBOUND_STAGING` and never
        touch `DC:<dc_id>:AVAILABLE`. Every rule is validated before any state changes.
        """
        self._receiving.require_new_grn(grn_id)
        spo = self._receiving.require_receivable_order(spo_id)
        quantity_each = self._receiving.quantity_each_for(spo, quantity, unit)
        target, line = self._replenishment.require_backordered_target(
            target_po_id, dc_id=spo.dc_id, sku_id=spo.sku_id, quantity_each=quantity_each
        )
        self._freezes.require_unfrozen(spo.dc_id, (spo.sku_id,))
        self._receiving.require_within_ordered(spo, quantity_each)
        # Cross-docking settles the inbound supplier's part first, so the credit
        # charge and any later refund use that exact `(store, supplier)` bucket.
        staged_parts, remaining_parts = take_parts(
            line.parts, quantity_each, preferred_supplier_id=spo.supplier_id
        )
        # The staged quantity is charged in the base currency at the target
        # PO's own locked rate, so its refunds stay FX-locked too.
        charges = target.quote.base_costs(supplier_costs(staged_parts))
        self._credit.require_available_for(target.store_id, charges)

        # All rules hold: stage the goods, then apply the receipt, credit, and PO state.
        self._ledger.record_many(_staging_movements(grn_id, spo.dc_id, spo.sku_id, quantity_each))
        self._credit.charge_for(target.store_id, charges)
        updated_spo = self._receiving.apply_receipt(spo.spo_id, quantity_each)
        self._receiving.register_grn(grn_id)
        remaining = sum(part.quantity_each for part in remaining_parts)
        if not remaining_parts:
            staged_po_id = self._replenishment.mark_staged(target.po_id).po_id
        else:
            staged_po_id = self._stage_child(target, line, staged_parts)
            self._replenishment.reduce_backordered_line(
                target.po_id, sku_id=spo.sku_id, parts=remaining_parts
            )
        self._outbox.append(
            event_type=EVENT_PO_STAGED,
            entity_id=staged_po_id,
            store_id=target.store_id,
            dc_id=spo.dc_id,
            sku_id=spo.sku_id,
            quantity_each=quantity_each,
            amount=sum(charges.values()),
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo.spo_id,
            "dc_id": spo.dc_id,
            "sku_id": spo.sku_id,
            "target_po_id": target.po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining,
            "spo_status": updated_spo.status,
        }

    def _stage_child(
        self,
        target: PurchaseOrder,
        line: PoLine,
        staged_parts: tuple[SupplierPart, ...],
    ) -> str:
        """Create the `-CD-<n>` STAGED child PO holding a partially cross-docked quantity."""
        child_id = self._next_child_id(target.po_id)
        self._replenishment.record_staged_child(
            po_id=child_id,
            parent=target,
            lines=(PoLine(sku_id=line.sku_id, parts=staged_parts),),
        )
        return child_id

    def _next_child_id(self, target_po_id: str) -> str:
        """Next free `f"{target_po_id}-CD-{n}"` id, counting up per target PO."""
        count = self._staged_child_counts.get(target_po_id, 0)
        while True:
            count += 1
            candidate = f"{target_po_id}-CD-{count}"
            if not self._replenishment.is_po_id_taken(candidate):
                self._staged_child_counts[target_po_id] = count
                return candidate

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of the per-target staged-child counters."""
        return copy.deepcopy({"staged_child_counts": self._staged_child_counts})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the staged-child counters with a fresh deep copy."""
        self._staged_child_counts = copy.deepcopy(snapshot["staged_child_counts"])


def _staging_movements(
    grn_id: str, dc_id: str, sku_id: str, quantity_each: int
) -> list[MovementRequest]:
    """Both cross-dock legs: vendor → inbound dock → outbound staging."""
    dock_bucket = dc_inbound_dock_bucket(dc_id)
    return [
        MovementRequest(
            movement_id=f"GRN:{grn_id}:DOCK",
            from_bucket=EXTERNAL_VENDOR,
            to_bucket=dock_bucket,
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=grn_id,
        ),
        MovementRequest(
            movement_id=f"GRN:{grn_id}:STAGING",
            from_bucket=dock_bucket,
            to_bucket=dc_outbound_staging_bucket(dc_id),
            sku_id=sku_id,
            quantity_each=quantity_each,
            cause_id=grn_id,
        ),
    ]


# --- operation handlers ---------------------------------------------------


def _receive_cross_dock(service: CrossDockService, request: Request) -> dict[str, Any]:
    return service.receive_cross_dock(
        grn_id=require_text(request.get("grn_id"), "grn_id"),
        spo_id=require_text(request.get("spo_id"), "spo_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
        target_po_id=require_text(request.get("target_po_id"), "target_po_id"),
    )


def handlers(service: CrossDockService) -> dict[str, Handler]:
    return {"receive_cross_dock": lambda request: _receive_cross_dock(service, request)}
