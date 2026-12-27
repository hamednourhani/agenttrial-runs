"""Thin routing layer: turns request dicts into domain handler calls."""

from . import (
    affinity,
    allocation,
    atp,
    auth,
    clock,
    credit,
    cross_dock,
    lots,
    master_data,
    order_rules,
    outbox,
    po_lifecycle,
    receiving,
    reconciliation,
    replenishment,
    rma,
    settlement,
    stock_ledger,
    store_receipts,
    transfers,
    vendor_packs,
    vmi,
    wms,
)
from .errors import DomainError
from .state import SystemState
from .validation import require_mapping

# op name -> owning domain handler (each handler takes (state, request))
_OPERATIONS = {
    # Part 1 - core domain setup & UOM conversion
    "register_supplier": master_data.op_register_supplier,
    "register_dc": master_data.op_register_dc,
    "register_store": master_data.op_register_store,
    "register_sku": master_data.op_register_sku,
    "convert_uom": master_data.op_convert_uom,
    "register_vendor_pack": vendor_packs.op_register_vendor_pack,
    "set_sku_order_rules": order_rules.op_set_sku_order_rules,
    "get_entity": master_data.op_get_entity,
    # Part 2 - append-only stock ledger
    "stock_in": stock_ledger.op_stock_in,
    "stock_out": stock_ledger.op_stock_out,
    "get_balance": stock_ledger.op_get_balance,
    "export_ledger": stock_ledger.op_export_ledger,
    # Part 3 - store replenishment PO submission (routing + splitting)
    "submit_po": replenishment.op_submit_po,
    "get_po": replenishment.op_get_po,
    "set_store_dc_affinity": affinity.op_set_store_dc_affinity,
    # Ledger reconciliation & drift handling
    "inject_balance_drift": reconciliation.op_inject_balance_drift,
    "reconcile_sku": reconciliation.op_reconcile_sku,
    "rebuild_projection": reconciliation.op_rebuild_projection,
    # Part 4 - inbound supplier receiving
    "create_supplier_po": receiving.op_create_supplier_po,
    "acknowledge_supplier_po": receiving.op_acknowledge_supplier_po,
    "receive_supplier_goods": receiving.op_receive_supplier_goods,
    # Part 5 - WMS dispatch ingestion
    "ingest_wms_dispatch": wms.op_ingest_wms_dispatch,
    # Store receipt ingestion (order-independent) & discrepancies
    "ingest_store_receipt": store_receipts.op_ingest_store_receipt,
    "record_store_discrepancy_receipt": (
        store_receipts.op_record_store_discrepancy_receipt
    ),
    # Reverse logistics (RMA)
    "create_rma": rma.op_create_rma,
    "dispose_rma": rma.op_dispose_rma,
    # Inter-DC stock transfers
    "initiate_dc_transfer": transfers.op_initiate_dc_transfer,
    "complete_dc_transfer": transfers.op_complete_dc_transfer,
    "get_transfer": transfers.op_get_transfer,
    # Priority fair-share allocation
    "allocate_fair_share": allocation.op_allocate_fair_share,
    "release_allocation": allocation.op_release_allocation,
    # Pre-dispatch PO cancellation & decrease-only amendment
    "cancel_po": po_lifecycle.op_cancel_po,
    "amend_po": po_lifecycle.op_amend_po,
    # Deterministic business clock & reservation TTL expiry
    "set_clock": clock.op_set_clock,
    "get_clock": clock.op_get_clock,
    "advance_clock": clock.op_advance_clock,
    # Batch & FEFO lot management
    "receive_lot": lots.op_receive_lot,
    "reserve_fefo_po": lots.op_reserve_fefo_po,
    "quarantine_expired_lots": lots.op_quarantine_expired_lots,
    # Cross-echelon available-to-promise query
    "get_atp": atp.op_get_atp,
    # Cross-docking (direct dock-to-staging fulfilment of backordered POs)
    "receive_cross_dock": cross_dock.op_receive_cross_dock,
    "get_cross_dock_atp": cross_dock.op_get_cross_dock_atp,
    # Vendor-managed inventory (config, store consumption, replenishment)
    "set_vmi_config": vmi.op_set_vmi_config,
    "report_store_consumption": vmi.op_report_store_consumption,
    "vmi_replenish": vmi.op_vmi_replenish,
    # Per-(store, supplier) store credit policy
    "set_supplier_credit": credit.op_set_supplier_credit,
    "get_supplier_credit": credit.op_get_supplier_credit,
    # Append-only event outbox & read-side settlement summary
    "get_outbox": outbox.op_get_outbox,
    "ack_outbox": outbox.op_ack_outbox,
    "get_settlement": settlement.op_get_settlement,
}


class RetailSystem:
    """A single, fully isolated in-memory B2B retail system instance."""

    def __init__(self):
        self._state = SystemState()

    def handle(self, request):
        """Process one request dict and always return a response envelope."""
        try:
            require_mapping(request)
            op = request.get("op")
            if not isinstance(op, str) or not op.strip():
                raise DomainError(
                    "MALFORMED_REQUEST",
                    "request must contain a non-empty string 'op'",
                )
            handler = _OPERATIONS.get(op)
            if handler is None:
                raise DomainError("UNKNOWN_OP", f"unknown operation: {op}")
            # Cross-cutting authorization: proven before any handler mutation.
            auth.authorize(self._state, op, request)
            data = handler(self._state, request)
            return {"ok": True, "data": data}
        except DomainError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # defensive: never raise to the caller
            return {
                "ok": False,
                "error": {"code": "INTERNAL_ERROR", "message": str(exc)},
            }
