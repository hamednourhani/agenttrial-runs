"""Thin routing layer wiring domain modules behind ``handle(request)``."""

from .allocation import FairShareService
from .atp import AtpService
from .clock import BusinessClock, ClockService
from .cross_dock import CrossDockService
from .errors import DomainError
from .ledger import Ledger
from .lifecycle import OrderLifecycleService
from .lots import LotService
from .master_data import MasterData
from .orders import OrderBook
from .outbox import Outbox, OutboxService
from .permissions import Authorizer
from .receiving import ReceivingService
from .reconciliation import ReconciliationService
from .reverse_logistics import RmaService
from .store_receipts import StoreReceiptService
from .transfers import TransferService
from .vmi import VmiService
from .wms import DispatchService, ShipmentState


class RetailSystem:
    """A single, isolated in-memory B2B retail system instance."""

    def __init__(self):
        self.master = MasterData()
        self.ledger = Ledger(self.master)
        self.reconciliation = ReconciliationService(self.master, self.ledger)
        # Release 11 - append-only, gap-free event outbox.
        self.outbox = Outbox()
        # Release 8 - deterministic, monotonic business clock (starts unset).
        self.clock_state = BusinessClock()
        self.orders = OrderBook(
            self.master,
            self.ledger,
            self.reconciliation,
            self.clock_state,
            self.outbox,
        )
        self.receiving = ReceivingService(
            self.master, self.ledger, self.outbox
        )
        # Release 7 - direct dock-to-staging cross-docking
        self.cross_dock = CrossDockService(
            self.master,
            self.ledger,
            self.orders,
            self.receiving,
            self.reconciliation,
            self.outbox,
        )
        self.shipments = ShipmentState()
        self.dispatch = DispatchService(
            self.master,
            self.ledger,
            self.orders,
            self.shipments,
            self.outbox,
        )
        # Release 5 - store receipts, discrepancies & reverse logistics (RMA)
        self.receipts = StoreReceiptService(
            self.master,
            self.ledger,
            self.orders,
            self.shipments,
            self.outbox,
        )
        self.rmas = RmaService(
            self.master, self.ledger, self.reconciliation, self.outbox
        )
        self.transfers = TransferService(
            self.master, self.ledger, self.reconciliation
        )
        self.allocation = FairShareService(
            self.master, self.ledger, self.reconciliation, self.clock_state
        )
        # Release 4 - batch / FEFO lot management & cross-echelon ATP
        self.lots = LotService(
            self.master,
            self.ledger,
            self.reconciliation,
            self.orders,
            self.clock_state,
            self.outbox,
        )
        self.atp = AtpService(
            self.master,
            self.ledger,
            self.orders,
            self.receiving,
            self.transfers,
            self.lots,
            self.clock_state,
        )
        # Release 8 - PO cancellation, amendment & allocation release
        self.lifecycle = OrderLifecycleService(
            self.master,
            self.ledger,
            self.orders,
            self.lots,
            self.clock_state,
            self.outbox,
        )
        self.clock = ClockService(
            self.master,
            self.ledger,
            self.orders,
            self.allocation,
            self.lifecycle,
            self.clock_state,
        )
        # Release 9 - vendor-managed inventory (VMI) replenishment
        self.vmi = VmiService(
            self.master,
            self.ledger,
            self.reconciliation,
            self.orders,
            self.clock_state,
            self.outbox,
        )
        # Release 11 - outbox queries & per-store settlement summary.
        self.outbox_service = OutboxService(self.master, self.outbox)
        # Release 9 - cross-cutting actor authorization
        self.auth = Authorizer(self.orders, self.receiving)
        self._handlers = {
            # Part 1 - core domain setup & UOM conversion
            "register_supplier": self.master.register_supplier,
            "register_dc": self.master.register_dc,
            "register_store": self.master.register_store,
            "register_sku": self.master.register_sku,
            "convert_uom": self.master.convert_uom,
            # Release 6 - vendor pack sizes & SKU order rules
            "register_vendor_pack": self.master.register_vendor_pack,
            "set_sku_order_rules": self.master.set_sku_order_rules,
            "get_entity": self.master.get_entity,
            # Part 2 - append-only stock ledger
            "stock_in": self.ledger.stock_in,
            "stock_out": self.ledger.stock_out,
            "get_balance": self.ledger.get_balance,
            "export_ledger": self.ledger.export_ledger,
            # Part 3 - store replenishment POs
            "submit_po": self.orders.submit_po,
            "get_po": self.orders.get_po,
            # Part 4 - inbound supplier receiving
            "create_supplier_po": self.receiving.create_supplier_po,
            "acknowledge_supplier_po": self.receiving.acknowledge_supplier_po,
            "receive_supplier_goods": self.receiving.receive_supplier_goods,
            # Part 5 - WMS dispatch ingestion
            "ingest_wms_dispatch": self.dispatch.ingest_wms_dispatch,
            # Release 7 - dock-to-staging cross-docking
            "receive_cross_dock": self.cross_dock.receive_cross_dock,
            # Release 5 - store receipt ingestion (incl. out-of-order)
            "ingest_store_receipt": self.receipts.ingest_store_receipt,
            # Release 5 - store receipt discrepancies & reverse logistics
            "record_store_discrepancy_receipt": (
                self.receipts.record_store_discrepancy_receipt
            ),
            "create_rma": self.rmas.create_rma,
            "dispose_rma": self.rmas.dispose_rma,
            # Release 2 - ledger reconciliation & drift handling
            "inject_balance_drift": self.reconciliation.inject_balance_drift,
            "reconcile_sku": self.reconciliation.reconcile_sku,
            "rebuild_projection": self.reconciliation.rebuild_projection,
            # Release 2 - multi-DC affinity routing
            "set_store_dc_affinity": self.master.set_store_dc_affinity,
            # Release 3 - inter-DC stock transfers
            "initiate_dc_transfer": self.transfers.initiate_dc_transfer,
            "complete_dc_transfer": self.transfers.complete_dc_transfer,
            "get_transfer": self.transfers.get_transfer,
            # Release 3 - priority fair-share allocation
            "allocate_fair_share": self.allocation.allocate_fair_share,
            # Release 4 - batch & FEFO lot management
            "receive_lot": self.lots.receive_lot,
            "reserve_fefo_po": self.lots.reserve_fefo_po,
            "quarantine_expired_lots": self.lots.quarantine_expired_lots,
            # Release 4 - cross-echelon available-to-promise
            "get_atp": self.atp.get_atp,
            # Release 7 - cross-dock aware ATP query
            "get_cross_dock_atp": self.atp.get_cross_dock_atp,
            # Release 8 - PO cancellation, amendment & allocation release
            "cancel_po": self.lifecycle.cancel_po,
            "amend_po": self.lifecycle.amend_po,
            "release_allocation": self.allocation.release_allocation,
            # Release 8 - business clock & reservation TTL
            "set_clock": self.clock.set_clock,
            "get_clock": self.clock.get_clock,
            "advance_clock": self.clock.advance_clock,
            # Release 9 - vendor-managed inventory (VMI)
            "set_vmi_config": self.vmi.set_vmi_config,
            "report_store_consumption": self.vmi.report_store_consumption,
            "vmi_replenish": self.vmi.vmi_replenish,
            # Release 10 - per-supplier store credit policy
            "set_supplier_credit": self.master.credit.set_supplier_credit,
            "get_supplier_credit": self.master.credit.get_supplier_credit,
            # Release 11 - event outbox & settlement accruals
            "get_outbox": self.outbox_service.get_outbox,
            "ack_outbox": self.outbox_service.ack_outbox,
            "get_settlement": self.outbox_service.get_settlement,
        }

    def handle(self, request):
        try:
            if not isinstance(request, dict):
                raise DomainError("MALFORMED_REQUEST", "request must be a dict")
            op = request.get("op")
            if not isinstance(op, str) or op.strip() == "":
                raise DomainError(
                    "MALFORMED_REQUEST", "op must be a non-empty string"
                )
            handler = self._handlers.get(op)
            if handler is None:
                raise DomainError("UNKNOWN_OP", f"unknown operation: {op}")
            # Release 9 - actor validation & permission check (pre-mutation).
            self.auth.check(op, request)
            data = handler(request)
            return {"ok": True, "data": data}
        except DomainError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # never raise to callers
            return {
                "ok": False,
                "error": {"code": "INTERNAL_ERROR", "message": str(exc)},
            }
