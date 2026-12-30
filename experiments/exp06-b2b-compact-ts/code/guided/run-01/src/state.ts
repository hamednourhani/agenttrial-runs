/**
 * Single-process in-memory application state. Nothing is persisted anywhere.
 */

export interface Supplier {
  supplier_id: string;
  name: string;
}

export interface DistributionCenter {
  dc_id: string;
  name: string;
  region: string;
}

export interface StoreEntity {
  store_id: string;
  name: string;
  tier: string;
  credit_limit: number;
}

export interface Sku {
  sku_id: string;
  name: string;
  supplier_id: string;
  units_per_case: number;
  cases_per_pallet: number;
}

export interface VendorPack {
  sku_id: string;
  supplier_id: string;
  units_per_case: number;
  cases_per_pallet: number;
}

export interface Movement {
  movement_id: string;
  from_bucket: string;
  to_bucket: string;
  sku_id: string;
  quantity_each: number;
}

export interface PoLine {
  sku_id: string;
  quantity_each: number;
}

/** Per-supplier quantity breakdown backing a PO's credit charges. */
export interface SupplierLine {
  supplier_id: string;
  sku_id: string;
  quantity_each: number;
}

/** One lot consumption backing a FEFO-reserved PO (restored on release). */
export interface PoLotAllocation {
  lot_id: string;
  quantity_each: number;
}

export interface PoRecord {
  po_id: string;
  store_id: string;
  dc_id: string;
  status: string;
  total_cost: number;
  lines: PoLine[];
  /** Per-unit price this PO was submitted with (drives cross-dock costing). */
  unit_price: number;
  children?: string[];
  /** Business-clock date the reservation expires (RESERVED POs with TTL). */
  expires_at?: string;
  /** Lot reservations when created by `reserve_fefo_po` (empty/absent otherwise). */
  lot_allocations?: PoLotAllocation[];
  /** WMS shipment id of the dispatch that moved this PO into transit. */
  shipment_id?: string;
  /** Staged PO that now carries this PO's cross-docked quantity. */
  staged_po_id?: string;
  /** Quantity still backordered on this PO after cross-docking out of it. */
  remaining_backorder_each?: number;
  /** Nominal credit charged per supplier bucket (drives exact refunds). */
  supplier_charges?: Map<string, number>;
  /** Per-supplier quantity breakdown (lines are aggregated per SKU). */
  supplier_lines?: SupplierLine[];
}

/** A store receipt that arrived before its WMS dispatch (out-of-order). */
export interface PendingReceipt {
  po_id: string;
  shipment_id: string;
}

export interface RmaRecord {
  rma_id: string;
  store_id: string;
  dc_id: string;
  sku_id: string;
  /** Supplier credit bucket whose usage this RMA reverses. */
  supplier_id: string;
  quantity_each: number;
  total_credit: number;
  reason: string;
  status: string;
}

export interface SupplierPoRecord {
  spo_id: string;
  supplier_id: string;
  dc_id: string;
  sku_id: string;
  ordered_each: number;
  received_each: number;
  status: string;
}

export interface DcTransferRecord {
  transfer_id: string;
  from_dc_id: string;
  to_dc_id: string;
  sku_id: string;
  quantity_each: number;
  status: string;
}

export interface LotRecord {
  lot_id: string;
  dc_id: string;
  sku_id: string;
  expiry_date: string;
  available_each: number;
  reserved_each: number;
  expired_each: number;
}

export interface AllocationLine {
  store_id: string;
  tier: string;
  requested_each: number;
  allocated_each: number;
}

export interface AllocationRecord {
  allocation_id: string;
  dc_id: string;
  sku_id: string;
  total_allocated_each: number;
  allocations: AllocationLine[];
  /** ACTIVE until explicitly released or expired by the business clock. */
  status: string;
  /** Business-clock date the allocation expires (when created with TTL). */
  expires_at?: string;
}

/** One append-only, gap-free outbox event emitted by a state/money transition. */
export interface OutboxEvent {
  seq: number;
  event_type: string;
  entity_id: string;
  store_id: string | null;
  dc_id: string | null;
  sku_id: string | null;
  quantity_each: number;
  amount: number;
}

export interface VmiConfig {
  supplier_id: string;
  store_id: string;
  sku_id: string;
  dc_id: string;
  cover_days: number;
  unit_price: number;
}

export class AppState {
  readonly suppliers = new Map<string, Supplier>();
  readonly dcs = new Map<string, DistributionCenter>();
  readonly stores = new Map<string, StoreEntity>();
  // Per-(store, supplier) credit overrides: store_id -> supplier_id -> limit.
  readonly supplierCreditLimits = new Map<string, Map<string, number>>();
  // Outstanding credit per (store, supplier): store_id -> supplier_id -> used.
  readonly supplierCreditUsed = new Map<string, Map<string, number>>();
  readonly skus = new Map<string, Sku>();

  // Supplier-specific pack overrides: sku_id -> supplier_id -> pack.
  readonly vendorPacks = new Map<string, Map<string, VendorPack>>();

  // Per-SKU order multiple (default 1) and per-(sku, supplier) MOQ (default 1).
  readonly orderMultiples = new Map<string, number>();
  readonly supplierMoqs = new Map<string, Map<string, number>>();

  // Append-only stock ledger: the movement list is the source of truth and the
  // balance map is a derived index kept in sync on every append.
  readonly movements: Movement[] = [];
  readonly movementIds = new Set<string>();
  readonly balances = new Map<string, number>();

  // Store replenishment purchase orders.
  readonly pos = new Map<string, PoRecord>();

  // Reconciliation: frozen (dc_id, sku_id) locations awaiting projection rebuild.
  readonly frozenLocations = new Set<string>();

  // Multi-DC routing: store_id -> ordered list of preferred dc_ids.
  readonly storeDcAffinity = new Map<string, string[]>();

  // Inbound supplier purchase orders and goods-received notes.
  readonly supplierPos = new Map<string, SupplierPoRecord>();
  readonly grnIds = new Set<string>();

  // WMS dispatch idempotency caches (successful responses only).
  readonly dispatchByEventId = new Map<string, Record<string, unknown>>();
  readonly dispatchByIdempotencyKey = new Map<string, Record<string, unknown>>();

  // Store receipt idempotency caches (successful responses only).
  readonly receiptByEventId = new Map<string, Record<string, unknown>>();
  readonly receiptByIdempotencyKey = new Map<string, Record<string, unknown>>();

  // Store receipts waiting for their WMS dispatch, keyed by po_id.
  readonly pendingReceipts = new Map<string, PendingReceipt>();

  // Store receipt discrepancy receipt ids (uniqueness).
  readonly discrepancyReceiptIds = new Set<string>();

  // Store-to-DC-to-vendor reverse logistics (RMA) records.
  readonly rmas = new Map<string, RmaRecord>();

  // Inter-DC rebalancing transfers (IN_TRANSIT_INTER_DC bucket).
  readonly transfers = new Map<string, DcTransferRecord>();

  // Fair-share allocation records (allocation_id uniqueness + history).
  readonly allocations = new Map<string, AllocationRecord>();

  // Lot-level expiry tracking for DC inventory, keyed by lot_id.
  readonly lots = new Map<string, LotRecord>();

  // Partial cross-dock counter per target PO ("<po_id>-CD-<n>" child numbering).
  readonly crossDockCounters = new Map<string, number>();

  // Vendor-managed inventory configs keyed by (supplier_id, store_id, sku_id).
  readonly vmiConfigs = new Map<string, VmiConfig>();

  // Reported store consumption: (store_id, sku_id) -> day -> consumed Each.
  readonly storeConsumption = new Map<string, Map<string, number>>();

  // Deterministic monotonic business clock (ISO date), null until first set.
  clockNow: string | null = null;

  // Append-only, gap-free event outbox (index + 1 == seq) and read cursor.
  readonly outbox: OutboxEvent[] = [];
  ackedOutboxSeq = 0;
}
