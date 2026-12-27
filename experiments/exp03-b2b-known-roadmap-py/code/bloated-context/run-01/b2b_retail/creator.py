"""Composition root wiring state and operation handlers together.

Registers every public operation exactly once against a freshly created state.
"""

from __future__ import annotations

from b2b_retail.ops import (
    affinity,
    allocation,
    allocation_release,
    amendment,
    atp_ops,
    cancellation,
    clock_ops,
    credit_ops,
    cross_dock_ops,
    discrepancies,
    fefo,
    inbound,
    ledger_ops,
    lot_ops,
    master_data,
    outbox_ops,
    reconciliation,
    replenishment,
    rma_ops,
    store_receipts,
    trade_rules,
    transfers,
    vmi_ops,
    wms,
)
from b2b_retail.permissions import guard
from b2b_retail.routing import Handler, SystemFacade
from b2b_retail.state import SystemState


def create_system() -> SystemFacade:
    """Create a fresh, isolated B2B retail system instance.

    Args:
        None.

    Returns:
        SystemFacade: Facade exposing ``handle(request)`` for the new system.

    Raises:
        None.
    """
    state = SystemState()
    handlers: dict[str, Handler] = {
        "register_supplier": lambda req: master_data.register_supplier(state, req),
        "register_dc": lambda req: master_data.register_dc(state, req),
        "register_store": lambda req: master_data.register_store(state, req),
        "register_sku": lambda req: master_data.register_sku(state, req),
        "register_vendor_pack": lambda req: trade_rules.register_vendor_pack(state, req),
        "set_sku_order_rules": lambda req: trade_rules.set_sku_order_rules(state, req),
        "convert_uom": lambda req: master_data.convert_uom(state, req),
        "get_entity": lambda req: master_data.get_entity(state, req),
        "stock_in": lambda req: ledger_ops.stock_in(state, req),
        "stock_out": lambda req: ledger_ops.stock_out(state, req),
        "get_balance": lambda req: ledger_ops.get_balance(state, req),
        "export_ledger": lambda req: ledger_ops.export_ledger(state, req),
        "submit_po": lambda req: replenishment.submit_po(state, req),
        "get_po": lambda req: replenishment.get_po(state, req),
        "set_store_dc_affinity": lambda req: affinity.set_store_dc_affinity(state, req),
        "inject_balance_drift": lambda req: reconciliation.inject_balance_drift(state, req),
        "reconcile_sku": lambda req: reconciliation.reconcile_sku(state, req),
        "rebuild_projection": lambda req: reconciliation.rebuild_projection(state, req),
        "create_supplier_po": lambda req: inbound.create_supplier_po(state, req),
        "acknowledge_supplier_po": lambda req: inbound.acknowledge_supplier_po(state, req),
        "receive_supplier_goods": lambda req: inbound.receive_supplier_goods(state, req),
        "receive_cross_dock": lambda req: cross_dock_ops.receive_cross_dock(state, req),
        "get_cross_dock_atp": lambda req: atp_ops.get_cross_dock_atp(state, req),
        "ingest_wms_dispatch": lambda req: wms.ingest_wms_dispatch(state, req),
        "ingest_store_receipt": lambda req: store_receipts.ingest_store_receipt(state, req),
        "record_store_discrepancy_receipt": lambda req: discrepancies.record_store_discrepancy_receipt(
            state, req
        ),
        "create_rma": lambda req: rma_ops.create_rma(state, req),
        "dispose_rma": lambda req: rma_ops.dispose_rma(state, req),
        "initiate_dc_transfer": lambda req: transfers.initiate_dc_transfer(state, req),
        "complete_dc_transfer": lambda req: transfers.complete_dc_transfer(state, req),
        "get_transfer": lambda req: transfers.get_transfer(state, req),
        "allocate_fair_share": lambda req: allocation.allocate_fair_share(state, req),
        "receive_lot": lambda req: lot_ops.receive_lot(state, req),
        "reserve_fefo_po": lambda req: fefo.reserve_fefo_po(state, req),
        "quarantine_expired_lots": lambda req: lot_ops.quarantine_expired_lots(state, req),
        "get_atp": lambda req: atp_ops.get_atp(state, req),
        "cancel_po": lambda req: cancellation.cancel_po(state, req),
        "amend_po": lambda req: amendment.amend_po(state, req),
        "release_allocation": lambda req: allocation_release.release_allocation(state, req),
        "set_clock": lambda req: clock_ops.set_clock(state, req),
        "get_clock": lambda req: clock_ops.get_clock(state, req),
        "advance_clock": lambda req: clock_ops.advance_clock(state, req),
        "set_vmi_config": lambda req: vmi_ops.set_vmi_config(state, req),
        "report_store_consumption": lambda req: vmi_ops.report_store_consumption(state, req),
        "vmi_replenish": lambda req: vmi_ops.vmi_replenish(state, req),
        "set_supplier_credit": lambda req: credit_ops.set_supplier_credit(state, req),
        "get_supplier_credit": lambda req: credit_ops.get_supplier_credit(state, req),
        "get_outbox": lambda req: outbox_ops.get_outbox(state, req),
        "ack_outbox": lambda req: outbox_ops.ack_outbox(state, req),
        "get_settlement": lambda req: outbox_ops.get_settlement(state, req),
    }
    guarded = {op: guard(state, op, handler) for op, handler in handlers.items()}
    return SystemFacade(guarded)
