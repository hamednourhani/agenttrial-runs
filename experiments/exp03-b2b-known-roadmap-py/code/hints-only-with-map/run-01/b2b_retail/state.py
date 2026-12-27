"""Per-system mutable state container (fresh instance per ``create_system()``)."""

from .ledger import Ledger
from .master_data import MasterData


class SystemState:
    """All in-memory state owned by a single retail system instance."""

    def __init__(self):
        self.master = MasterData()
        self.ledger = Ledger()
        # Store replenishment POs: po_id -> record
        self.pos = {}
        # Upstream supplier POs: spo_id -> record
        self.supplier_pos = {}
        # Accepted goods-received note ids
        self.grn_ids = set()
        # Idempotent WMS dispatch responses, keyed two ways
        self.wms_by_event_id = {}
        self.wms_by_idempotency_key = {}
        # Idempotent store receipt responses, keyed two ways
        self.store_receipt_by_event_id = {}
        self.store_receipt_by_idempotency_key = {}
        # Dispatched shipment id per store PO: po_id -> shipment_id
        self.po_shipment_ids = {}
        # Out-of-order (parked) store receipts: po_id -> {po_id, shipment_id}
        self.pending_receipts = {}
        # Store discrepancy receipts: receipt_id -> record
        self.discrepancy_receipts = {}
        # Reverse-logistics RMAs: rma_id -> record
        self.rmas = {}
        # Frozen (dc_id, sku_id) pairs blocked from replenishment until rebuilt
        self.frozen = set()
        # Store -> ordered DC affinity priority list: store_id -> [dc_id, ...]
        self.store_dc_affinity = {}
        # Inter-DC stock transfers: transfer_id -> record
        self.dc_transfers = {}
        # Priority fair-share allocation records: allocation_id -> record
        self.allocations = {}
        # Expiry-tracked DC lots: lot_id -> record
        self.lots = {}
        # Per-SKU order multiples: sku_id -> order_multiple_each (default 1)
        self.sku_order_multiples = {}
        # Per-(sku_id, supplier_id) minimum order quantities (default 1)
        self.supplier_moqs = {}
        # Unit price charged per store PO: po_id -> unit_price
        self.po_unit_prices = {}
        # Per-(store_id, supplier_id) credit limit overrides: key -> limit
        self.supplier_credit_limits = {}
        # Per-(store_id, supplier_id) charged credit: key -> credit_used
        self.supplier_credit_used = {}
        # Credit charged by each store PO: po_id -> {supplier_id: amount}
        self.po_credit_charges = {}
        # Supplier attributed to each store PO line: po_id -> {sku_id: supplier}
        self.po_line_suppliers = {}
        # Partial cross-dock child sequence per target PO: po_id -> n
        self.cross_dock_child_seq = {}
        # Monotonic business clock (strict ISO date) or None when unset
        self.business_clock = None
        # Reservation expiry per store PO: po_id -> expires_at (strict ISO date)
        self.po_expiry = {}
        # Cancellation reasons per store PO: po_id -> reason
        self.po_cancel_reasons = {}
        # Vendor-managed inventory configs: (supplier_id, store_id, sku_id) -> record
        self.vmi_configs = {}
        # Reported store consumption: (store_id, sku_id, day) -> consumed_each
        self.store_consumption = {}
        # Append-only, gap-free event outbox (list of event dicts in seq order)
        self.outbox_events = []
        # Highest outbox sequence number assigned so far (0 while empty)
        self.outbox_seq = 0
        # Highest outbox sequence acknowledged by an ADMIN/SYSTEM consumer
        self.outbox_acked_seq = 0
