// Core types, in-memory state, and shared helpers.

export type Unit = "EACH" | "CASE" | "PALLET";

export const UNIT_VALUES: readonly string[] = ["EACH", "CASE", "PALLET"];
export const TIER_VALUES: readonly string[] = ["FLAGSHIP", "STANDARD", "OUTLET"];
export const ENTITY_TYPE_VALUES: readonly string[] = [
  "supplier",
  "dc",
  "store",
  "sku",
];

export interface Supplier {
  supplier_id: string;
  name: string;
}

export interface Dc {
  dc_id: string;
  name: string;
  region: string;
}

export interface Store {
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

export interface LedgerMovement {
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

export interface StorePo {
  po_id: string;
  store_id: string;
  dc_id: string;
  status: string;
  total_cost: number;
  lines: PoLine[];
  children?: string[];
}

export interface SupplierPo {
  spo_id: string;
  supplier_id: string;
  dc_id: string;
  sku_id: string;
  ordered_each: number;
  received_each: number;
  status: string;
}

export interface VendorPack {
  sku_id: string;
  supplier_id: string;
  units_per_case: number;
  cases_per_pallet: number;
}

export interface PackLike {
  units_per_case: number;
  cases_per_pallet: number;
}

export interface DispatchData {
  event_id: string;
  idempotency_key: string;
  po_id: string;
  shipment_id: string;
  dc_id: string;
  status: string;
  total_dispatched_each: number;
}

export interface StoreReceiptData {
  event_id: string;
  idempotency_key: string;
  po_id: string;
  shipment_id: string;
  store_id: string;
  status: string;
  total_received_each: number;
  anomaly: string | null;
}

export interface PendingReceipt {
  po_id: string;
  shipment_id: string;
}

export interface Rma {
  rma_id: string;
  store_id: string;
  dc_id: string;
  sku_id: string;
  quantity_each: number;
  total_credit: number;
  reason: string;
  status: string;
}

export interface DcTransfer {
  transfer_id: string;
  from_dc_id: string;
  to_dc_id: string;
  sku_id: string;
  quantity_each: number;
  status: string;
}

export interface FairShareAllocationEntry {
  store_id: string;
  tier: string;
  requested_each: number;
  allocated_each: number;
}

export interface FairShareAllocation {
  allocation_id: string;
  dc_id: string;
  sku_id: string;
  total_allocated_each: number;
  allocations: FairShareAllocationEntry[];
}

export interface Lot {
  lot_id: string;
  dc_id: string;
  sku_id: string;
  expiry_date: string;
  available_each: number;
  reserved_each: number;
  expired_each: number;
}

export interface OpFailure {
  __opFailure: true;
  code: string;
  message: string;
}

// ---------------------------------------------------------------------------
// In-memory state (fresh per process)
// ---------------------------------------------------------------------------

export const suppliers = new Map<string, Supplier>();
export const dcs = new Map<string, Dc>();
export const stores = new Map<string, Store>();
export const skus = new Map<string, Sku>();
// Task 10: store credit is tracked per (store_id, supplier_id) bucket.
// Overrides (explicit limits) and used amounts are nested store -> supplier.
export const supplierCreditOverrides = new Map<string, Map<string, number>>();
export const supplierCreditUsed = new Map<string, Map<string, number>>();
// Amounts actually charged per PO, per supplier, so refund paths can credit
// back the exact bucket(s) that were originally charged.
export const poChargedCredit = new Map<string, Map<string, number>>();

export const balances = new Map<string, number>();
export const ledger: LedgerMovement[] = [];
export const movementIds = new Set<string>();

export const purchaseOrders = new Map<string, StorePo>();
export const supplierPos = new Map<string, SupplierPo>();
export const grnIds = new Set<string>();

export const dispatchByEventId = new Map<string, DispatchData>();
export const dispatchByIdemKey = new Map<string, DispatchData>();

// Task 05 Part 1: store receipt idempotency caches, dispatched shipment
// tracking, and pending (out-of-order) receipts.
export const storeReceiptByEventId = new Map<string, StoreReceiptData>();
export const storeReceiptByIdemKey = new Map<string, StoreReceiptData>();
export const dispatchedShipmentByPo = new Map<string, string>();
export const pendingReceiptByPo = new Map<string, PendingReceipt>();

// Task 05 Part 2: discrepancy receipts & RMA state.
export const discrepancyReceiptIds = new Set<string>();
export const rmas = new Map<string, Rma>();

// Inter-DC in-transit bucket (keyed with sku_id via the balance map).
export const IN_TRANSIT_INTER_DC_BUCKET = "IN_TRANSIT_INTER_DC";

// Tier weights for priority fair-share allocation.
export const TIER_WEIGHTS: Readonly<Record<string, number>> = {
  FLAGSHIP: 3,
  STANDARD: 2,
  OUTLET: 1,
};

// Frozen (dc_id, sku_id) pairs and store -> DC affinity priority lists.
export const frozenLocations = new Set<string>();
export const storeDcAffinity = new Map<string, string[]>();

// Inter-DC transfers and fair-share allocations.
export const dcTransfers = new Map<string, DcTransfer>();
export const allocations = new Map<string, FairShareAllocation>();

// Expired-stock bucket and lot tracking.
export const LOSS_EXPIRED_BUCKET = "LOSS:EXPIRED";
export const lots = new Map<string, Lot>();

// Task 06 Part 1: vendor-specific pack configurations keyed by (sku, supplier).
export const vendorPacks = new Map<string, VendorPack>();

// Task 06 Part 2: per-SKU order multiples and per-(sku, supplier) MOQs.
export const skuOrderMultiples = new Map<string, number>();
export const skuSupplierMoqs = new Map<string, Map<string, number>>();

// Task 07: unit price recorded per PO (kept out of the PO view so existing
// response shapes are unchanged) and per-target-PO partial cross-dock counters.
export const poUnitPrice = new Map<string, number>();
export const crossDockCounters = new Map<string, number>();

// Task 08: deterministic monotonic business clock, reservation TTL metadata,
// FEFO lot-allocation tracking, PO parent links, and allocation lifecycle.
export const clockState: { now: string | null } = { now: null };

export interface PoLotAllocation {
  lot_id: string;
  quantity_each: number;
}

export const poExpiresAt = new Map<string, string>();
export const poLotAllocations = new Map<string, PoLotAllocation[]>();
export const poParent = new Map<string, string>();
export const allocationStatus = new Map<string, string>();
export const allocationExpiresAt = new Map<string, string>();

// Task 09: vendor-managed inventory configurations keyed by
// (supplier, store, sku), plus accumulated per-day store consumption keyed by
// (store, sku, day).
export interface VmiConfig {
  supplier_id: string;
  store_id: string;
  sku_id: string;
  dc_id: string;
  cover_days: number;
  unit_price: number;
}

export const vmiConfigs = new Map<string, VmiConfig>();
export const storeConsumption = new Map<string, number>();

export function vmiConfigKey(
  supplier_id: string,
  store_id: string,
  sku_id: string,
): string {
  return JSON.stringify([supplier_id, store_id, sku_id]);
}

export function consumptionKey(
  store_id: string,
  sku_id: string,
  day: string,
): string {
  return JSON.stringify([store_id, sku_id, day]);
}

// Task 11: append-only, gap-free event outbox and acknowledgement cursor.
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

export const outboxEvents: OutboxEvent[] = [];
export const outboxAckState: { acked_seq: number } = { acked_seq: 0 };

// ---------------------------------------------------------------------------
// Validation helpers
// ---------------------------------------------------------------------------

export function fail(code: string, message: string): never {
  const failure: OpFailure = { __opFailure: true, code, message };
  throw failure;
}

export function isOpFailure(e: unknown): e is OpFailure {
  return (
    typeof e === "object" &&
    e !== null &&
    (e as { __opFailure?: unknown }).__opFailure === true
  );
}

export function isPlainObject(v: unknown): v is Record<string, unknown> {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

export function isNonEmptyString(v: unknown): v is string {
  return typeof v === "string" && v.trim().length > 0;
}

// Strict integer: JSON number from an integer literal. Float literals are
// replaced with marker objects by the reviver in main.ts, so they fail here.
export function isStrictInt(v: unknown): v is number {
  return typeof v === "number" && Number.isInteger(v);
}

export function asRecord(v: unknown, label: string): Record<string, unknown> {
  if (!isPlainObject(v)) {
    fail("VALIDATION_ERROR", `${label} must be a JSON object`);
  }
  return v;
}

export function requireNonEmptyString(
  obj: Record<string, unknown>,
  field: string,
): string {
  const v = obj[field];
  if (!isNonEmptyString(v)) {
    fail("VALIDATION_ERROR", `${field} must be a non-empty string`);
  }
  return v;
}

export function requireStrictInt(
  obj: Record<string, unknown>,
  field: string,
): number {
  const v = obj[field];
  if (!isStrictInt(v)) {
    fail("VALIDATION_ERROR", `${field} must be an integer`);
  }
  return v;
}

export function requirePositiveInt(
  obj: Record<string, unknown>,
  field: string,
): number {
  const v = requireStrictInt(obj, field);
  if (v <= 0) {
    fail("VALIDATION_ERROR", `${field} must be > 0`);
  }
  return v;
}

export function requireOneOfString(
  obj: Record<string, unknown>,
  field: string,
  allowed: readonly string[],
): string {
  const v = obj[field];
  if (typeof v !== "string" || !allowed.includes(v)) {
    fail(
      "VALIDATION_ERROR",
      `${field} must be one of ${allowed.map((a) => `"${a}"`).join(", ")}`,
    );
  }
  return v;
}

export function requireUnit(obj: Record<string, unknown>, field: string): Unit {
  return requireOneOfString(obj, field, UNIT_VALUES) as Unit;
}

// ---------------------------------------------------------------------------
// Strict ISO calendar date validation (YYYY-MM-DD)
// ---------------------------------------------------------------------------

const ISO_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
const DAYS_PER_MONTH: readonly number[] = [
  31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31,
];

export function isValidIsoDate(v: unknown): v is string {
  if (typeof v !== "string") {
    return false;
  }
  const match = ISO_DATE_PATTERN.exec(v);
  if (!match) {
    return false;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (month < 1 || month > 12) {
    return false;
  }
  const isLeap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
  const maxDay = month === 2 && isLeap ? 29 : DAYS_PER_MONTH[month - 1];
  return day >= 1 && day <= maxDay;
}

export function requireIsoDate(
  obj: Record<string, unknown>,
  field: string,
): string {
  const v = obj[field];
  if (!isValidIsoDate(v)) {
    fail(
      "VALIDATION_ERROR",
      `${field} must be a valid ISO date in YYYY-MM-DD format`,
    );
  }
  return v;
}

export function requireOptionalIsoDate(
  obj: Record<string, unknown>,
  field: string,
): string | null {
  const v = obj[field];
  if (v === undefined || v === null) {
    return null;
  }
  if (!isValidIsoDate(v)) {
    fail(
      "VALIDATION_ERROR",
      `${field} must be a valid ISO date in YYYY-MM-DD format`,
    );
  }
  return v;
}

// Add a whole number of calendar days to a strict ISO date.
export function addDaysIso(date: string, days: number): string {
  const match = ISO_DATE_PATTERN.exec(date);
  if (!match) {
    return date;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const dt = new Date(0);
  dt.setUTCHours(0, 0, 0, 0);
  dt.setUTCFullYear(year, month - 1, day);
  dt.setUTCDate(dt.getUTCDate() + days);
  const yy = String(dt.getUTCFullYear()).padStart(4, "0");
  const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(dt.getUTCDate()).padStart(2, "0");
  return `${yy}-${mm}-${dd}`;
}

// ---------------------------------------------------------------------------
// Domain helpers
// ---------------------------------------------------------------------------

export function requireSupplier(supplier_id: string): Supplier {
  const supplier = suppliers.get(supplier_id);
  if (!supplier) {
    fail("NOT_FOUND", `Supplier '${supplier_id}' not found`);
  }
  return supplier;
}

export function requireDc(dc_id: string): Dc {
  const dc = dcs.get(dc_id);
  if (!dc) {
    fail("NOT_FOUND", `DC '${dc_id}' not found`);
  }
  return dc;
}

export function requireStore(store_id: string): Store {
  const store = stores.get(store_id);
  if (!store) {
    fail("NOT_FOUND", `Store '${store_id}' not found`);
  }
  return store;
}

export function requireSku(sku_id: string): Sku {
  const sku = skus.get(sku_id);
  if (!sku) {
    fail("NOT_FOUND", `SKU '${sku_id}' not found`);
  }
  return sku;
}

export function toEachWithPack(
  quantity: number,
  unit: Unit,
  pack: PackLike,
): number {
  if (unit === "EACH") {
    return quantity;
  }
  if (unit === "CASE") {
    return quantity * pack.units_per_case;
  }
  return quantity * pack.cases_per_pallet * pack.units_per_case;
}

export function toEach(quantity: number, unit: Unit, sku: Sku): number {
  return toEachWithPack(quantity, unit, sku);
}

export function vendorPackKey(sku_id: string, supplier_id: string): string {
  return JSON.stringify([sku_id, supplier_id]);
}

// Resolve the pack configuration to use for a SKU / supplier pair.
// A null supplier_id means the SKU's default registered pack. Otherwise the
// supplier must be the SKU's default supplier or have a registered vendor pack.
export function resolvePack(
  sku: Sku,
  supplier_id: string | null,
): PackLike {
  if (supplier_id === null || supplier_id === sku.supplier_id) {
    return {
      units_per_case: sku.units_per_case,
      cases_per_pallet: sku.cases_per_pallet,
    };
  }
  const pack = vendorPacks.get(vendorPackKey(sku.sku_id, supplier_id));
  if (!pack) {
    fail(
      "VALIDATION_ERROR",
      `Supplier '${supplier_id}' has no pack configuration for SKU '${sku.sku_id}'`,
    );
  }
  return {
    units_per_case: pack.units_per_case,
    cases_per_pallet: pack.cases_per_pallet,
  };
}

export function orderMultipleFor(sku_id: string): number {
  return skuOrderMultiples.get(sku_id) ?? 1;
}

export function supplierMoqFor(sku_id: string, supplier_id: string): number {
  const perSku = skuSupplierMoqs.get(sku_id);
  if (!perSku) {
    return 1;
  }
  return perSku.get(supplier_id) ?? 1;
}

// ---------------------------------------------------------------------------
// Task 10: per-(store, supplier) credit bucket helpers
// ---------------------------------------------------------------------------

// Effective credit limit for a (store, supplier) pair: the explicit override
// when set, otherwise the store's registered credit_limit.
export function effectiveCreditLimit(
  store_id: string,
  supplier_id: string,
): number {
  const store = stores.get(store_id);
  const base = store ? store.credit_limit : 0;
  const perStore = supplierCreditOverrides.get(store_id);
  const override = perStore === undefined ? undefined : perStore.get(supplier_id);
  return override === undefined ? base : override;
}

export function setSupplierCreditOverride(
  store_id: string,
  supplier_id: string,
  credit_limit: number,
): void {
  let perStore = supplierCreditOverrides.get(store_id);
  if (!perStore) {
    perStore = new Map<string, number>();
    supplierCreditOverrides.set(store_id, perStore);
  }
  perStore.set(supplier_id, credit_limit);
}

export function getSupplierCreditUsed(
  store_id: string,
  supplier_id: string,
): number {
  const perStore = supplierCreditUsed.get(store_id);
  if (!perStore) {
    return 0;
  }
  return perStore.get(supplier_id) ?? 0;
}

export function setSupplierCreditUsed(
  store_id: string,
  supplier_id: string,
  value: number,
): void {
  let perStore = supplierCreditUsed.get(store_id);
  if (!perStore) {
    perStore = new Map<string, number>();
    supplierCreditUsed.set(store_id, perStore);
  }
  perStore.set(supplier_id, value);
}

export function chargeSupplierCredit(
  store_id: string,
  supplier_id: string,
  amount: number,
): void {
  if (amount <= 0) {
    return;
  }
  const current = getSupplierCreditUsed(store_id, supplier_id);
  setSupplierCreditUsed(store_id, supplier_id, current + amount);
}

// Refund a single (store, supplier) bucket, floored at zero. Returns the amount
// actually refunded.
export function refundSupplierCredit(
  store_id: string,
  supplier_id: string,
  amount: number,
): number {
  const used = getSupplierCreditUsed(store_id, supplier_id);
  if (amount <= 0 || used <= 0) {
    return 0;
  }
  const refund = Math.min(used, amount);
  setSupplierCreditUsed(store_id, supplier_id, used - refund);
  return refund;
}

// Sum of credit_used across every supplier bucket for a store.
export function totalSupplierCreditUsedForStore(store_id: string): number {
  const perStore = supplierCreditUsed.get(store_id);
  if (!perStore) {
    return 0;
  }
  let total = 0;
  for (const value of perStore.values()) {
    total += value;
  }
  return total;
}

export function recordPoCharge(
  po_id: string,
  supplier_id: string,
  amount: number,
): void {
  if (amount <= 0) {
    return;
  }
  let perPo = poChargedCredit.get(po_id);
  if (!perPo) {
    perPo = new Map<string, number>();
    poChargedCredit.set(po_id, perPo);
  }
  perPo.set(supplier_id, (perPo.get(supplier_id) ?? 0) + amount);
}

export function reducePoCharge(
  po_id: string,
  supplier_id: string,
  amount: number,
): void {
  const perPo = poChargedCredit.get(po_id);
  if (!perPo || amount <= 0) {
    return;
  }
  const current = perPo.get(supplier_id) ?? 0;
  perPo.set(supplier_id, Math.max(0, current - amount));
}

// Task 10: per-PO, per-SKU supplier breakdown of the reserved quantities.
// PO views stay merged by SKU, while credit is charged per supplier.
// po_id -> sku_id -> supplier_id -> quantity_each
export const poLineSupplierQty = new Map<
  string,
  Map<string, Map<string, number>>
>();

export function setPoLineSupplierQuantities(
  po_id: string,
  entries: { sku_id: string; supplier_id: string; quantity_each: number }[],
): void {
  let perPo = poLineSupplierQty.get(po_id);
  if (!perPo) {
    perPo = new Map<string, Map<string, number>>();
    poLineSupplierQty.set(po_id, perPo);
  }
  for (const entry of entries) {
    if (entry.quantity_each <= 0) {
      continue;
    }
    let perSku = perPo.get(entry.sku_id);
    if (!perSku) {
      perSku = new Map<string, number>();
      perPo.set(entry.sku_id, perSku);
    }
    perSku.set(
      entry.supplier_id,
      (perSku.get(entry.supplier_id) ?? 0) + entry.quantity_each,
    );
  }
}

export function getPoLineSupplierQuantities(
  po_id: string,
  sku_id: string,
): Map<string, number> | null {
  const perPo = poLineSupplierQty.get(po_id);
  if (!perPo) {
    return null;
  }
  const perSku = perPo.get(sku_id);
  return perSku ?? null;
}

// Remove up to `quantity` reserved each for a SKU line, attributing them to the
// suppliers that originally supplied the line (preferring `preferred_supplier`
// when given). Returns the quantities taken per supplier.
export function takePoLineSupplierQuantity(
  po_id: string,
  sku_id: string,
  quantity: number,
  preferred_supplier: string | null,
): Map<string, number> {
  const taken = planPoLineSupplierTake(
    po_id,
    sku_id,
    quantity,
    preferred_supplier,
  );
  applyPoLineSupplierTake(po_id, sku_id, taken);
  return taken;
}

// Plan (without mutating) how a quantity would be attributed to the suppliers
// that originally supplied a SKU line.
export function planPoLineSupplierTake(
  po_id: string,
  sku_id: string,
  quantity: number,
  preferred_supplier: string | null,
): Map<string, number> {
  const taken = new Map<string, number>();
  if (quantity <= 0) {
    return taken;
  }
  const perSku = getPoLineSupplierQuantities(po_id, sku_id);
  if (!perSku || perSku.size === 0) {
    return taken;
  }
  const order: string[] = [];
  if (preferred_supplier !== null && perSku.has(preferred_supplier)) {
    order.push(preferred_supplier);
  }
  for (const supplier_id of perSku.keys()) {
    if (!order.includes(supplier_id)) {
      order.push(supplier_id);
    }
  }
  let remaining = quantity;
  for (const supplier_id of order) {
    if (remaining <= 0) {
      break;
    }
    const available = perSku.get(supplier_id) ?? 0;
    if (available <= 0) {
      continue;
    }
    const take = Math.min(available, remaining);
    taken.set(supplier_id, (taken.get(supplier_id) ?? 0) + take);
    remaining -= take;
  }
  return taken;
}

export function applyPoLineSupplierTake(
  po_id: string,
  sku_id: string,
  taken: Map<string, number>,
): void {
  const perSku = getPoLineSupplierQuantities(po_id, sku_id);
  if (!perSku) {
    return;
  }
  for (const [supplier_id, quantity] of taken) {
    const available = perSku.get(supplier_id) ?? 0;
    perSku.set(supplier_id, Math.max(0, available - quantity));
  }
}

// Fallback supplier for a PO line when no supplier breakdown is recorded: the
// SKU's default registered supplier.
export function defaultLineSupplierId(sku_id: string): string | null {
  const sku = skus.get(sku_id);
  return sku ? sku.supplier_id : null;
}

export function dcAvailableBucket(dc_id: string): string {
  return `DC:${dc_id}:AVAILABLE`;
}

export function dcReservedBucket(dc_id: string): string {
  return `DC:${dc_id}:RESERVED`;
}

export function dcQuarantineBucket(dc_id: string): string {
  return `DC:${dc_id}:QUARANTINE`;
}

// Task 07: cross-dock dock buckets.
export function dcInboundDockBucket(dc_id: string): string {
  return `DC:${dc_id}:INBOUND_DOCK`;
}

export function dcOutboundStagingBucket(dc_id: string): string {
  return `DC:${dc_id}:OUTBOUND_STAGING`;
}

export function storeOnHandBucket(store_id: string): string {
  return `STORE:${store_id}:ON_HAND`;
}

export function vendorCreditBucket(supplier_id: string): string {
  return `VENDOR_CREDIT:${supplier_id}`;
}

export const STORE_IN_TRANSIT_BUCKET = "IN_TRANSIT";
export const LOSS_UNSELLABLE_BUCKET = "LOSS:UNSELLABLE";

function balanceKey(bucket: string, sku_id: string): string {
  return JSON.stringify([bucket, sku_id]);
}

export function getBalance(bucket: string, sku_id: string): number {
  return balances.get(balanceKey(bucket, sku_id)) ?? 0;
}

function addBalance(bucket: string, sku_id: string, delta: number): void {
  const key = balanceKey(bucket, sku_id);
  balances.set(key, (balances.get(key) ?? 0) + delta);
}

export function adjustBalance(
  bucket: string,
  sku_id: string,
  delta: number,
): void {
  addBalance(bucket, sku_id, delta);
}

export function setBalance(
  bucket: string,
  sku_id: string,
  value: number,
): void {
  balances.set(balanceKey(bucket, sku_id), value);
}

// Replay the append-only ledger to derive what a bucket's balance should be.
export function replayBucketBalance(bucket: string, sku_id: string): number {
  let total = 0;
  for (const movement of ledger) {
    if (movement.sku_id !== sku_id) {
      continue;
    }
    if (movement.to_bucket === bucket) {
      total += movement.quantity_each;
    }
    if (movement.from_bucket === bucket) {
      total -= movement.quantity_each;
    }
  }
  return total;
}

function freezeKey(dc_id: string, sku_id: string): string {
  return JSON.stringify([dc_id, sku_id]);
}

export function isFrozen(dc_id: string, sku_id: string): boolean {
  return frozenLocations.has(freezeKey(dc_id, sku_id));
}

export function freezeLocation(dc_id: string, sku_id: string): void {
  frozenLocations.add(freezeKey(dc_id, sku_id));
}

export function unfreezeLocation(dc_id: string, sku_id: string): void {
  frozenLocations.delete(freezeKey(dc_id, sku_id));
}

export function generateMovementId(prefix: string): string {
  let candidate = prefix;
  let suffix = 1;
  while (movementIds.has(candidate)) {
    candidate = `${prefix}#${suffix}`;
    suffix += 1;
  }
  return candidate;
}

export function recordMovement(
  movement_id: string,
  from_bucket: string,
  to_bucket: string,
  sku_id: string,
  quantity_each: number,
): void {
  movementIds.add(movement_id);
  ledger.push({
    movement_id,
    from_bucket,
    to_bucket,
    sku_id,
    quantity_each,
  });
  addBalance(from_bucket, sku_id, -quantity_each);
  addBalance(to_bucket, sku_id, quantity_each);
}

export function clonePo(po: StorePo): StorePo {
  const clone: StorePo = {
    po_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    status: po.status,
    total_cost: po.total_cost,
    lines: po.lines.map((line) => ({
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    })),
  };
  if (po.children !== undefined) {
    clone.children = [...po.children];
  }
  return clone;
}

export function cloneSupplierPo(spo: SupplierPo): SupplierPo {
  return {
    spo_id: spo.spo_id,
    supplier_id: spo.supplier_id,
    dc_id: spo.dc_id,
    sku_id: spo.sku_id,
    ordered_each: spo.ordered_each,
    received_each: spo.received_each,
    status: spo.status,
  };
}
