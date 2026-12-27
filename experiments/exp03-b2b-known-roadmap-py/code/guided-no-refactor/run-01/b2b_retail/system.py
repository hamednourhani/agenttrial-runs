"""Composition root: wire per-system collaborators and register every operation."""

from __future__ import annotations

from .atp import AtpService
from .auth import Authorizer
from .cancellation import CancellationService
from .clock import BusinessClock
from .clock_ops import ClockService
from .contract import Handler, SystemFacade
from .credit import CreditBook, CreditService
from .cross_dock import CrossDockService
from .fair_share import FairShareService
from .inbound import InboundService
from .ledger import LedgerService, StockLedger
from .lots import LotBook, LotService
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import EventOutbox, OutboxService
from .purchase_orders import PurchaseOrderBook
from .reconciliation import FreezeRegistry, ReconciliationService
from .releases import ReleaseService
from .replenishment import ReplenishmentService
from .rma import RmaService
from .store_receipts import StoreReceiptService
from .transfers import InterDcTransferService
from .vmi import VmiService
from .wms import WmsDispatchService


def create_system() -> SystemFacade:
    """Return a fresh, fully isolated system instance."""
    master = MasterData()
    ledger = StockLedger()
    orders = PurchaseOrderBook()
    freezes = FreezeRegistry()
    lots = LotBook()
    clock = BusinessClock()
    outbox = EventOutbox()
    rules = OrderRules(master)
    credit = CreditService(master, CreditBook())
    ledger_service = LedgerService(master, ledger)
    reconciliation = ReconciliationService(master, ledger, freezes)
    releases = ReleaseService(ledger, lots, orders, credit)
    replenishment = ReplenishmentService(
        master, ledger, orders, freezes, rules, clock, credit, outbox
    )
    inbound = InboundService(master, ledger, rules, outbox)
    wms = WmsDispatchService(ledger, orders, outbox)
    store_receipts = StoreReceiptService(ledger, orders, outbox)
    cross_dock = CrossDockService(
        master, ledger, orders, freezes, inbound, credit, outbox
    )
    rma = RmaService(master, ledger, freezes, credit, outbox)
    transfers = InterDcTransferService(master, ledger, freezes)
    fair_share = FairShareService(master, ledger, freezes, rules, clock)
    lot_service = LotService(
        master, ledger, lots, orders, freezes, rules, clock, credit, outbox
    )
    atp = AtpService(master, ledger, lots, inbound, transfers, orders, clock)
    cancellation = CancellationService(master, orders, lots, releases, rules, outbox)
    clock_ops = ClockService(clock, orders, releases, fair_share, outbox)
    vmi = VmiService(master, ledger, orders, freezes, rules, clock, credit, outbox)
    outbox_service = OutboxService(outbox, master)
    authorizer = Authorizer(orders, inbound)

    registered: dict[str, Handler] = {
        "register_supplier": master.register_supplier,
        "register_dc": master.register_dc,
        "register_store": master.register_store,
        "register_sku": master.register_sku,
        "register_vendor_pack": master.register_vendor_pack,
        "set_sku_order_rules": rules.set_sku_order_rules,
        "convert_uom": master.convert_uom,
        "get_entity": master.get_entity,
        "set_store_dc_affinity": master.set_store_dc_affinity,
        "set_supplier_credit": credit.set_supplier_credit,
        "get_supplier_credit": credit.get_supplier_credit,
        "stock_in": ledger_service.stock_in,
        "stock_out": ledger_service.stock_out,
        "get_balance": ledger_service.get_balance,
        "export_ledger": ledger_service.export_ledger,
        "inject_balance_drift": reconciliation.inject_balance_drift,
        "reconcile_sku": reconciliation.reconcile_sku,
        "rebuild_projection": reconciliation.rebuild_projection,
        "submit_po": replenishment.submit_po,
        "get_po": replenishment.get_po,
        "cancel_po": cancellation.cancel_po,
        "amend_po": cancellation.amend_po,
        "create_supplier_po": inbound.create_supplier_po,
        "acknowledge_supplier_po": inbound.acknowledge_supplier_po,
        "receive_supplier_goods": inbound.receive_supplier_goods,
        "receive_cross_dock": cross_dock.receive_cross_dock,
        "ingest_wms_dispatch": wms.ingest_wms_dispatch,
        "ingest_store_receipt": store_receipts.ingest_store_receipt,
        "record_store_discrepancy_receipt": store_receipts.record_store_discrepancy_receipt,
        "create_rma": rma.create_rma,
        "dispose_rma": rma.dispose_rma,
        "initiate_dc_transfer": transfers.initiate_dc_transfer,
        "complete_dc_transfer": transfers.complete_dc_transfer,
        "get_transfer": transfers.get_transfer,
        "allocate_fair_share": fair_share.allocate_fair_share,
        "release_allocation": fair_share.release_allocation,
        "receive_lot": lot_service.receive_lot,
        "reserve_fefo_po": lot_service.reserve_fefo_po,
        "quarantine_expired_lots": lot_service.quarantine_expired_lots,
        "get_atp": atp.get_atp,
        "get_cross_dock_atp": atp.get_cross_dock_atp,
        "set_clock": clock_ops.set_clock,
        "get_clock": clock_ops.get_clock,
        "advance_clock": clock_ops.advance_clock,
        "set_vmi_config": vmi.set_vmi_config,
        "report_store_consumption": vmi.report_store_consumption,
        "vmi_replenish": vmi.vmi_replenish,
        "get_outbox": outbox_service.get_outbox,
        "ack_outbox": outbox_service.ack_outbox,
        "get_settlement": outbox_service.get_settlement,
    }
    # One authorization layer in front of every registered operation; read-only
    # operations pass straight through.
    handlers: dict[str, Handler] = {
        op: authorizer.guard(op, handler) for op, handler in registered.items()
    }
    return SystemFacade(handlers)
