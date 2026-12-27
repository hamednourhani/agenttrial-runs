"""System composition and the public request/response entry point."""

from .allocation import AllocationService
from .atp import AtpService
from .authz import Authorizer
from .clock import BusinessClock
from .cross_docking import CrossDockService
from .ledger import LedgerService, StockLedger
from .lifecycle import ClockService, PoLifecycleService, ReservationReleaser
from .lots import LotAllocationRegistry, LotRegistry, LotService
from .master_data import MasterData
from .outbox import EventOutbox, OutboxService
from .purchasing import ReplenishmentService
from .receiving import GrnRegistry, ReceivingService
from .reconciliation import FreezeRegistry, ReconciliationService
from .rma import RmaService
from .shipping import ShippingService
from .store_receipts import StoreReceiptService
from .transfers import TransferService
from .validation import DomainError
from .vmi import VmiService


def _record_owner(record, key):
    """Owning id of a stored record, or ``None`` when the record is absent."""
    return None if record is None else record[key]


class RetailSystem:
    """Single-process, in-memory B2B retail system.

    Each instance owns all of its state; nothing is shared at module level.
    """

    def __init__(self):
        master_data = MasterData()
        ledger = StockLedger()
        freezes = FreezeRegistry()
        clock = BusinessClock()
        outbox = EventOutbox()
        ledger_service = LedgerService(master_data, ledger)
        reconciliation = ReconciliationService(master_data, ledger, freezes)
        replenishment = ReplenishmentService(
            master_data, ledger, freezes, clock, outbox
        )
        grns = GrnRegistry()
        receiving = ReceivingService(master_data, ledger, grns, outbox)
        cross_docking = CrossDockService(
            master_data, ledger, freezes, replenishment, receiving, grns, outbox
        )
        shipping = ShippingService(replenishment, ledger, outbox)
        store_receipts = StoreReceiptService(replenishment, ledger, outbox)
        rma = RmaService(master_data, ledger, freezes, outbox)
        transfers = TransferService(master_data, ledger, freezes)
        allocation = AllocationService(master_data, ledger, freezes, clock)
        lots = LotRegistry()
        lot_allocations = LotAllocationRegistry(lots)
        lot_service = LotService(
            master_data,
            ledger,
            freezes,
            replenishment,
            lots,
            lot_allocations,
            clock,
            outbox,
        )
        atp = AtpService(
            master_data, ledger, lots, replenishment, receiving, transfers, clock
        )
        releaser = ReservationReleaser(ledger, replenishment, lot_allocations)
        po_lifecycle = PoLifecycleService(
            master_data, ledger, replenishment, releaser, lot_allocations, outbox
        )
        clock_service = ClockService(
            clock, replenishment, releaser, allocation, outbox
        )
        vmi = VmiService(master_data, ledger, freezes, replenishment, clock)
        outbox_service = OutboxService(master_data, outbox)

        self._authorizer = Authorizer(
            po_store_id=lambda po_id: _record_owner(
                replenishment.find_po(po_id), "store_id"
            ),
            spo_supplier_id=lambda spo_id: _record_owner(
                receiving.find_supplier_po(spo_id), "supplier_id"
            ),
        )

        self._handlers = {
            # Part 1 - master data and UOM conversion
            "register_supplier": master_data.register_supplier,
            "register_dc": master_data.register_dc,
            "register_store": master_data.register_store,
            "register_sku": master_data.register_sku,
            "register_vendor_pack": master_data.register_vendor_pack,
            "set_sku_order_rules": master_data.set_sku_order_rules,
            "convert_uom": master_data.convert_uom,
            "get_entity": master_data.get_entity,
            # Task 10 - per-supplier store credit policy
            "set_supplier_credit": master_data.set_supplier_credit,
            "get_supplier_credit": master_data.get_supplier_credit,
            # Part 2 - append-only stock ledger
            "stock_in": ledger_service.stock_in,
            "stock_out": ledger_service.stock_out,
            "get_balance": ledger_service.get_balance,
            "export_ledger": ledger_service.export_ledger,
            # Part 3 - store replenishment POs
            "submit_po": replenishment.submit_po,
            "get_po": replenishment.get_po,
            "set_store_dc_affinity": replenishment.set_store_dc_affinity,
            # Part 6 - ledger reconciliation and drift handling
            "inject_balance_drift": reconciliation.inject_balance_drift,
            "reconcile_sku": reconciliation.reconcile_sku,
            "rebuild_projection": reconciliation.rebuild_projection,
            # Part 4 - supplier POs and dock receiving
            "create_supplier_po": receiving.create_supplier_po,
            "acknowledge_supplier_po": receiving.acknowledge_supplier_po,
            "receive_supplier_goods": receiving.receive_supplier_goods,
            # Cross-docking straight from the inbound dock to outbound staging
            "receive_cross_dock": cross_docking.receive_cross_dock,
            # Part 5 - WMS dispatch ingestion
            "ingest_wms_dispatch": shipping.ingest_wms_dispatch,
            # Store receipts and reverse logistics (RMA)
            "ingest_store_receipt": store_receipts.ingest_store_receipt,
            "record_store_discrepancy_receipt": store_receipts.record_store_discrepancy_receipt,
            "create_rma": rma.create_rma,
            "dispose_rma": rma.dispose_rma,
            # Inter-DC stock transfers
            "initiate_dc_transfer": transfers.initiate_dc_transfer,
            "complete_dc_transfer": transfers.complete_dc_transfer,
            "get_transfer": transfers.get_transfer,
            # Priority fair-share allocation
            "allocate_fair_share": allocation.allocate_fair_share,
            "release_allocation": allocation.release_allocation,
            # Part 7 - batch & FEFO lot management
            "receive_lot": lot_service.receive_lot,
            "reserve_fefo_po": lot_service.reserve_fefo_po,
            "quarantine_expired_lots": lot_service.quarantine_expired_lots,
            # Part 8 - cross-echelon available-to-promise
            "get_atp": atp.get_atp,
            "get_cross_dock_atp": atp.get_cross_dock_atp,
            # Task 08 - PO cancellation, amendment and allocation release
            "cancel_po": po_lifecycle.cancel_po,
            "amend_po": po_lifecycle.amend_po,
            # Task 08 - business clock and reservation TTL
            "set_clock": clock_service.set_clock,
            "get_clock": clock_service.get_clock,
            "advance_clock": clock_service.advance_clock,
            # Task 09 - vendor-managed inventory
            "set_vmi_config": vmi.set_vmi_config,
            "report_store_consumption": vmi.report_store_consumption,
            "vmi_replenish": vmi.vmi_replenish,
            # Task 11 - event outbox and read-side settlement
            "get_outbox": outbox_service.get_outbox,
            "ack_outbox": outbox_service.ack_outbox,
            "get_settlement": outbox_service.get_settlement,
        }
        self._authorizer.validate(self._handlers)

    def handle(self, request):
        """Dispatch a request dict and always return a response envelope."""
        try:
            data = self._dispatch(request)
            return {"ok": True, "data": data}
        except DomainError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # pragma: no cover - defensive envelope guarantee
            return {
                "ok": False,
                "error": {"code": "INTERNAL_ERROR", "message": str(exc)},
            }

    def _dispatch(self, request):
        if not isinstance(request, dict):
            raise DomainError("INVALID_REQUEST", "request must be an object")
        if "op" not in request:
            raise DomainError("MISSING_FIELD", "Missing required field 'op'")
        op = request["op"]
        if not isinstance(op, str) or not op.strip():
            raise DomainError("INVALID_OP", "op must be a non-empty string")
        handler = self._handlers.get(op)
        if handler is None:
            raise DomainError("UNKNOWN_OP", f"Unknown operation '{op}'")
        # Authorization runs first so a rejected call mutates nothing.
        self._authorizer.authorize(op, request)
        return handler(request)
