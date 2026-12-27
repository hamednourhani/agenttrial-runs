"""Thin routing layer tying the domain modules together."""

from .allocation import FairShareAllocator
from .atp import AtpQuery
from .clock import BusinessClock
from .credit import CreditPolicy, SupplierCreditEngine
from .cross_dock import CrossDockEngine
from .errors import ApiError, INVALID_REQUEST, UNKNOWN_OPERATION
from .inbound import InboundEngine
from .ledger import LedgerService
from .lots import LotRegistry, LotsEngine
from .master_data import MasterData
from .outbox import Outbox, OutboxService
from .permissions import Authorizer
from .po_lifecycle import PoLifecycleEngine
from .reconciliation import FreezeRegistry, ReconciliationEngine
from .receipts import ReceiptEngine
from .replenishment import ReplenishmentEngine
from .rma import RmaEngine
from .routing import AffinityRouter
from .shipment_state import ShipmentState
from .transfers import TransferEngine
from .vmi import VmiEngine
from .wms import WmsEngine


class System:
    """A single, fully isolated in-memory B2B retail system instance."""

    def __init__(self):
        self._master = MasterData()
        self._clock = BusinessClock()
        self._credit = CreditPolicy(self._master)
        self._ledger = LedgerService(self._master)
        self._freeze = FreezeRegistry()
        # task 11: append-only event outbox shared by every mutating engine
        self._outbox = Outbox()
        self._reconciliation = ReconciliationEngine(self._master, self._ledger, self._freeze)
        self._routing = AffinityRouter(self._master)
        self._replenishment = ReplenishmentEngine(
            self._master,
            self._ledger,
            self._freeze,
            self._routing,
            self._clock,
            self._credit,
            self._outbox,
        )
        self._inbound = InboundEngine(self._master, self._ledger, self._outbox)
        self._shipments = ShipmentState()
        self._wms = WmsEngine(
            self._master,
            self._ledger,
            self._replenishment,
            self._shipments,
            self._outbox,
        )
        self._receipts = ReceiptEngine(
            self._master,
            self._ledger,
            self._replenishment,
            self._shipments,
            self._outbox,
        )
        self._rma = RmaEngine(
            self._master, self._ledger, self._freeze, self._credit, self._outbox
        )
        self._cross_dock = CrossDockEngine(
            self._master,
            self._ledger,
            self._inbound,
            self._replenishment,
            self._freeze,
            self._credit,
            self._outbox,
        )
        self._transfers = TransferEngine(self._master, self._ledger, self._freeze)
        self._allocation = FairShareAllocator(
            self._master, self._ledger, self._freeze, self._clock
        )
        self._lot_registry = LotRegistry()
        self._lots = LotsEngine(
            self._master,
            self._ledger,
            self._freeze,
            self._replenishment,
            self._lot_registry,
            self._clock,
            self._credit,
            self._outbox,
        )
        self._atp = AtpQuery(
            self._master,
            self._ledger,
            self._inbound,
            self._transfers,
            self._replenishment,
            self._lot_registry,
            self._clock,
        )
        self._lifecycle = PoLifecycleEngine(
            self._master,
            self._ledger,
            self._replenishment,
            self._lot_registry,
            self._allocation,
            self._clock,
            self._credit,
            self._outbox,
        )
        # task 09: vendor-managed inventory + cross-cutting actor permissions
        self._vmi = VmiEngine(
            self._master,
            self._ledger,
            self._freeze,
            self._replenishment,
            self._clock,
            self._credit,
            self._outbox,
        )
        # task 11: outbox reads, acknowledgements and settlement summary
        self._outbox_service = OutboxService(self._master, self._outbox)
        # task 10: per-supplier store credit policy
        self._supplier_credit = SupplierCreditEngine(self._master, self._credit)
        self._auth = Authorizer(self._replenishment, self._inbound)
        self._handlers = {
            # part 1: master data & UOM
            "register_supplier": self._master.register_supplier,
            "register_dc": self._master.register_dc,
            "register_store": self._master.register_store,
            "register_sku": self._master.register_sku,
            "convert_uom": self._master.convert_uom,
            "get_entity": self._master.get_entity,
            # task 06 part 1: vendor-specific pack sizes
            "register_vendor_pack": self._master.packs.register_vendor_pack,
            # task 06 part 2: order multiples, MOQ & supplier case rules
            "set_sku_order_rules": self._master.order_rules.set_sku_order_rules,
            # part 2: stock ledger
            "stock_in": self._ledger.stock_in,
            "stock_out": self._ledger.stock_out,
            "get_balance": self._ledger.get_balance,
            "export_ledger": self._ledger.export_ledger,
            # part 3: replenishment POs
            "submit_po": self._replenishment.submit_po,
            "get_po": self._replenishment.get_po,
            # part 4: inbound receiving
            "create_supplier_po": self._inbound.create_supplier_po,
            "acknowledge_supplier_po": self._inbound.acknowledge_supplier_po,
            "receive_supplier_goods": self._inbound.receive_supplier_goods,
            # part 5: WMS dispatch
            "ingest_wms_dispatch": self._wms.ingest_wms_dispatch,
            # task 05 part 1: store receipt ingestion (in / out of order)
            "ingest_store_receipt": self._receipts.ingest_store_receipt,
            # task 05 part 2: store receipt discrepancies & RMA reverse logistics
            "record_store_discrepancy_receipt": (
                self._receipts.record_store_discrepancy_receipt
            ),
            "create_rma": self._rma.create_rma,
            "dispose_rma": self._rma.dispose_rma,
            # task 02 part 1: reconciliation & drift handling
            "inject_balance_drift": self._reconciliation.inject_balance_drift,
            "reconcile_sku": self._reconciliation.reconcile_sku,
            "rebuild_projection": self._reconciliation.rebuild_projection,
            # task 02 part 2: multi-dc affinity routing
            "set_store_dc_affinity": self._routing.set_store_dc_affinity,
            # task 03 part 1: inter-dc stock transfers
            "initiate_dc_transfer": self._transfers.initiate_dc_transfer,
            "complete_dc_transfer": self._transfers.complete_dc_transfer,
            "get_transfer": self._transfers.get_transfer,
            # task 03 part 2: priority fair-share allocation
            "allocate_fair_share": self._allocation.allocate_fair_share,
            # task 08 part 1: PO cancellation, amendment & allocation release
            "cancel_po": self._lifecycle.cancel_po,
            "amend_po": self._lifecycle.amend_po,
            "release_allocation": self._allocation.release_allocation,
            # task 08 part 2: business clock & reservation TTL
            "set_clock": self._clock.set_clock,
            "get_clock": self._clock.get_clock,
            "advance_clock": self._lifecycle.advance_clock,
            # task 04 part 1: batch & FEFO lot management
            "receive_lot": self._lots.receive_lot,
            "reserve_fefo_po": self._lots.reserve_fefo_po,
            "quarantine_expired_lots": self._lots.quarantine_expired_lots,
            # task 04 part 2: cross-echelon ATP query
            "get_atp": self._atp.get_atp,
            # task 07: direct dock-to-staging cross-docking
            "receive_cross_dock": self._cross_dock.receive_cross_dock,
            "get_cross_dock_atp": self._atp.get_cross_dock_atp,
            # task 09: vendor-managed inventory (VMI)
            "set_vmi_config": self._vmi.set_vmi_config,
            "report_store_consumption": self._vmi.report_store_consumption,
            "vmi_replenish": self._vmi.vmi_replenish,
            # task 10: per-supplier store credit policy
            "set_supplier_credit": self._supplier_credit.set_supplier_credit,
            "get_supplier_credit": self._supplier_credit.get_supplier_credit,
            # task 11: event outbox & settlement accruals
            "get_outbox": self._outbox_service.get_outbox,
            "ack_outbox": self._outbox_service.ack_outbox,
            "get_settlement": self._outbox_service.get_settlement,
        }

    def handle(self, request):
        """Process a single request dict and always return a response dict."""
        try:
            if not isinstance(request, dict):
                raise ApiError(INVALID_REQUEST, "request must be a dict")
            op = request.get("op")
            if not isinstance(op, str) or not op.strip():
                raise ApiError(INVALID_REQUEST, "op must be a non-empty string")
            handler = self._handlers.get(op)
            if handler is None:
                raise ApiError(UNKNOWN_OPERATION, "unknown operation: {}".format(op))
            # Authorization is enforced before the handler so a rejected call
            # can never mutate the ledger, store credit or any other state.
            self._auth.authorize(op, request)
            return {"ok": True, "data": handler(request)}
        except ApiError as exc:
            return exc.to_response()
        except Exception as exc:  # never raise out of handle()
            return {
                "ok": False,
                "error": {"code": "INTERNAL_ERROR", "message": str(exc)},
            }
