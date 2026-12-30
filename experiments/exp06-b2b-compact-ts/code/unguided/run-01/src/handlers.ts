// Operation handlers for all five parts.

import {
  addDaysIso,
  adjustBalance,
  allocationExpiresAt,
  allocations,
  allocationStatus,
  asRecord,
  chargeSupplierCredit,
  clonePo,
  cloneSupplierPo,
  clockState,
  crossDockCounters,
  dcAvailableBucket,
  dcInboundDockBucket,
  dcOutboundStagingBucket,
  dcQuarantineBucket,
  dcReservedBucket,
  dcs,
  dcTransfers,
  discrepancyReceiptIds,
  dispatchByIdemKey,
  dispatchByEventId,
  dispatchedShipmentByPo,
  effectiveCreditLimit,
  ENTITY_TYPE_VALUES,
  fail,
  freezeLocation,
  generateMovementId,
  getBalance,
  getSupplierCreditUsed,
  grnIds,
  IN_TRANSIT_INTER_DC_BUCKET,
  isFrozen,
  isNonEmptyString,
  isStrictInt,
  ledger,
  LOSS_UNSELLABLE_BUCKET,
  movementIds,
  applyPoLineSupplierTake,
  defaultLineSupplierId,
  pendingReceiptByPo,
  planPoLineSupplierTake,
  poChargedCredit,
  poExpiresAt,
  poLineSupplierQty,
  poLotAllocations,
  poParent,
  poUnitPrice,
  purchaseOrders,
  recordMovement,
  recordPoCharge,
  reducePoCharge,
  refundSupplierCredit,
  replayBucketBalance,
  requireDc,
  requireIsoDate,
  requireNonEmptyString,
  requireOneOfString,
  requireOptionalIsoDate,
  requirePositiveInt,
  requireSku,
  requireStore,
  requireStrictInt,
  requireSupplier,
  requireUnit,
  rmas,
  setBalance,
  setPoLineSupplierQuantities,
  setSupplierCreditOverride,
  takePoLineSupplierQuantity,
  lots,
  LOSS_EXPIRED_BUCKET,
  orderMultipleFor,
  resolvePack,
  skuOrderMultiples,
  skus,
  skuSupplierMoqs,
  storeDcAffinity,
  storeOnHandBucket,
  storeReceiptByIdemKey,
  storeReceiptByEventId,
  stores,
  STORE_IN_TRANSIT_BUCKET,
  supplierMoqFor,
  supplierPos,
  suppliers,
  TIER_VALUES,
  TIER_WEIGHTS,
  toEach,
  toEachWithPack,
  totalSupplierCreditUsedForStore,
  unfreezeLocation,
  vendorCreditBucket,
  vendorPackKey,
  vendorPacks,
} from "./core.ts";
import { emitEvent } from "./outbox.ts";
import type {
  Dc,
  DcTransfer,
  DispatchData,
  FairShareAllocation,
  FairShareAllocationEntry,
  LedgerMovement,
  Lot,
  PoLine,
  PendingReceipt,
  Rma,
  Sku,
  Store,
  StorePo,
  StoreReceiptData,
  Supplier,
  SupplierPo,
  VendorPack,
} from "./core.ts";

interface PendingAllocationRequest {
  store_id: string;
  tier: string;
  weight: number;
  requested_each: number;
}

// Task 10: aggregated PO line with its per-supplier quantity breakdown.
interface SupplierLine {
  sku_id: string;
  quantity_each: number;
  suppliers: Map<string, number>;
}

function optionalSupplierId(
  obj: Record<string, unknown>,
  field: string,
): string | null {
  const v = obj[field];
  if (v === undefined || v === null) {
    return null;
  }
  if (!isNonEmptyString(v)) {
    fail("VALIDATION_ERROR", `${field} must be a non-empty string`);
  }
  return v;
}

// Resolve the single SKU of a PO-like line list, or null when it spans more
// than one SKU.
function singleSkuId(lines: readonly { sku_id: string }[]): string | null {
  return lines.length === 1 ? lines[0].sku_id : null;
}

// ---------------------------------------------------------------------------
// Task 08 shared helpers: TTL parsing, as-of-date defaulting, release logic
// ---------------------------------------------------------------------------

function parseOptionalTtlDays(obj: Record<string, unknown>): number | null {
  const v = obj.ttl_days;
  if (v === undefined || v === null) {
    return null;
  }
  if (!isStrictInt(v) || v < 1) {
    fail("VALIDATION_ERROR", "ttl_days must be an integer >= 1");
  }
  if (clockState.now === null) {
    fail(
      "VALIDATION_ERROR",
      "ttl_days requires the business clock to be set",
    );
  }
  return v;
}

function expiresAtForTtlDays(ttl_days: number | null): string | null {
  if (ttl_days === null) {
    return null;
  }
  return addDaysIso(clockState.now as string, ttl_days);
}

// Resolve an optional as_of_date against the business clock. When either the
// explicit date or the clock is missing, fail instead of silently broadening
// expiry checks.
function resolveAsOfDateWithClock(obj: Record<string, unknown>): string {
  const explicit = requireOptionalIsoDate(obj, "as_of_date");
  if (explicit !== null) {
    return explicit;
  }
  if (clockState.now !== null) {
    return clockState.now;
  }
  fail(
    "VALIDATION_ERROR",
    "as_of_date is required when the business clock is not set",
  );
}

// Refund the exact per-supplier buckets that were charged for a PO (floored at
// 0 per bucket) and return the total amount actually refunded.
function refundPoCharges(po: StorePo): number {
  const charges = poChargedCredit.get(po.po_id);
  if (!charges) {
    return 0;
  }
  poChargedCredit.delete(po.po_id);
  let refunded = 0;
  for (const [supplier_id, amount] of charges) {
    refunded += refundSupplierCredit(po.store_id, supplier_id, amount);
  }
  return refunded;
}

function discardPoCharges(po_id: string): void {
  poChargedCredit.delete(po_id);
  poLineSupplierQty.delete(po_id);
}

// Check every supplier touched by a PO before charging any bucket.
function assertCreditHeadroom(
  store_id: string,
  costsBySupplier: Map<string, number>,
): void {
  for (const [supplier_id, cost] of costsBySupplier) {
    if (cost <= 0) {
      continue;
    }
    const used = getSupplierCreditUsed(store_id, supplier_id);
    const limit = effectiveCreditLimit(store_id, supplier_id);
    if (used + cost > limit) {
      fail(
        "CREDIT_LIMIT_EXCEEDED",
        `Credit limit exceeded for store '${store_id}' with supplier '${supplier_id}'`,
      );
    }
  }
}

// Charge every supplier bucket touched by a PO and record the per-PO amounts so
// the exact buckets can be refunded later.
function chargePoCredit(
  store_id: string,
  po_id: string,
  costsBySupplier: Map<string, number>,
): void {
  for (const [supplier_id, cost] of costsBySupplier) {
    if (cost <= 0) {
      continue;
    }
    chargeSupplierCredit(store_id, supplier_id, cost);
    recordPoCharge(po_id, supplier_id, cost);
  }
}

// Convert per-supplier quantities into per-supplier costs at a unit price.
function costsFromSupplierQuantities(
  quantitiesBySupplier: Map<string, number>,
  unit_price: number,
): Map<string, number> {
  const costs = new Map<string, number>();
  for (const [supplier_id, quantity] of quantitiesBySupplier) {
    if (quantity <= 0) {
      continue;
    }
    costs.set(supplier_id, (costs.get(supplier_id) ?? 0) + quantity * unit_price);
  }
  return costs;
}

function restorePoLotAllocations(po_id: string): void {
  const entries = poLotAllocations.get(po_id);
  if (!entries) {
    return;
  }
  for (const entry of entries) {
    const lot = lots.get(entry.lot_id);
    if (!lot) {
      continue;
    }
    const restore = Math.min(lot.reserved_each, entry.quantity_each);
    lot.reserved_each -= restore;
    lot.available_each += restore;
  }
  poLotAllocations.delete(po_id);
}

function releasePoLines(
  po: StorePo,
  from_bucket: string,
  prefix: string,
): number {
  const to_bucket = dcAvailableBucket(po.dc_id);
  let released = 0;
  for (let i = 0; i < po.lines.length; i += 1) {
    const line = po.lines[i];
    if (line.quantity_each <= 0) {
      continue;
    }
    const movement_id = generateMovementId(`${prefix}:${po.po_id}:${i}`);
    recordMovement(
      movement_id,
      from_bucket,
      to_bucket,
      line.sku_id,
      line.quantity_each,
    );
    released += line.quantity_each;
  }
  return released;
}

interface ReleaseOutcome {
  released_each: number;
  refunded_credit: number;
}

// Cancel (or otherwise fully release) a leaf PO whose status is RESERVED,
// STAGED, or BACKORDERED.
function cancelLeafPo(po: StorePo): ReleaseOutcome {
  let released_each = 0;
  let refunded_credit = 0;
  if (po.status === "RESERVED") {
    released_each = releasePoLines(
      po,
      dcReservedBucket(po.dc_id),
      "PO_CANCEL",
    );
    restorePoLotAllocations(po.po_id);
    refunded_credit = refundPoCharges(po);
  } else if (po.status === "STAGED") {
    released_each = releasePoLines(
      po,
      dcOutboundStagingBucket(po.dc_id),
      "PO_CANCEL",
    );
    restorePoLotAllocations(po.po_id);
    refunded_credit = refundPoCharges(po);
  } else if (po.status === "BACKORDERED") {
    // No stock movement or credit refund for backordered POs.
    discardPoCharges(po.po_id);
  } else {
    fail(
      "INVALID_STATE",
      `PO '${po.po_id}' is in status '${po.status}' and cannot be cancelled`,
    );
  }
  po.status = "CANCELLED";
  return { released_each, refunded_credit };
}

// ---------------------------------------------------------------------------
// Part 1: Core domain setup & UOM conversion
// ---------------------------------------------------------------------------

export function registerSupplier(req: Record<string, unknown>): Supplier {
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const name = requireNonEmptyString(req, "name");
  if (suppliers.has(supplier_id)) {
    fail("DUPLICATE_ID", `Supplier '${supplier_id}' already exists`);
  }
  const supplier: Supplier = { supplier_id, name };
  suppliers.set(supplier_id, supplier);
  return { supplier_id, name };
}

export function registerDc(req: Record<string, unknown>): Dc {
  const dc_id = requireNonEmptyString(req, "dc_id");
  const name = requireNonEmptyString(req, "name");
  const region = requireNonEmptyString(req, "region");
  if (dcs.has(dc_id)) {
    fail("DUPLICATE_ID", `DC '${dc_id}' already exists`);
  }
  const dc: Dc = { dc_id, name, region };
  dcs.set(dc_id, dc);
  return { dc_id, name, region };
}

export function registerStore(req: Record<string, unknown>): Store {
  const store_id = requireNonEmptyString(req, "store_id");
  const name = requireNonEmptyString(req, "name");
  const tier = requireOneOfString(req, "tier", TIER_VALUES);
  const credit_limit = requireStrictInt(req, "credit_limit");
  if (credit_limit < 0) {
    fail("VALIDATION_ERROR", "credit_limit must be >= 0");
  }
  if (stores.has(store_id)) {
    fail("DUPLICATE_ID", `Store '${store_id}' already exists`);
  }
  const store: Store = { store_id, name, tier, credit_limit };
  stores.set(store_id, store);
  return { store_id, name, tier, credit_limit };
}

// ---------------------------------------------------------------------------
// Task 10: per-supplier store credit administration
// ---------------------------------------------------------------------------

export function setSupplierCredit(req: Record<string, unknown>): {
  store_id: string;
  supplier_id: string;
  credit_limit: number;
} {
  const store_id = requireNonEmptyString(req, "store_id");
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const credit_limit = requireStrictInt(req, "credit_limit");
  if (credit_limit < 0) {
    fail("VALIDATION_ERROR", "credit_limit must be >= 0");
  }
  requireStore(store_id);
  requireSupplier(supplier_id);
  setSupplierCreditOverride(store_id, supplier_id, credit_limit);
  return { store_id, supplier_id, credit_limit };
}

export function getSupplierCredit(req: Record<string, unknown>): {
  store_id: string;
  supplier_id: string;
  credit_limit: number;
  credit_used: number;
  available_credit: number;
} {
  const store_id = requireNonEmptyString(req, "store_id");
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  requireStore(store_id);
  requireSupplier(supplier_id);
  const credit_limit = effectiveCreditLimit(store_id, supplier_id);
  const credit_used = getSupplierCreditUsed(store_id, supplier_id);
  return {
    store_id,
    supplier_id,
    credit_limit,
    credit_used,
    available_credit: credit_limit - credit_used,
  };
}

export function registerSku(req: Record<string, unknown>): Sku {
  const sku_id = requireNonEmptyString(req, "sku_id");
  const name = requireNonEmptyString(req, "name");
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const units_per_case = requireStrictInt(req, "units_per_case");
  const cases_per_pallet = requireStrictInt(req, "cases_per_pallet");
  if (units_per_case <= 0) {
    fail("VALIDATION_ERROR", "units_per_case must be > 0");
  }
  if (cases_per_pallet <= 0) {
    fail("VALIDATION_ERROR", "cases_per_pallet must be > 0");
  }
  if (skus.has(sku_id)) {
    fail("DUPLICATE_ID", `SKU '${sku_id}' already exists`);
  }
  if (!suppliers.has(supplier_id)) {
    fail("NOT_FOUND", `Supplier '${supplier_id}' not found`);
  }
  const sku: Sku = {
    sku_id,
    name,
    supplier_id,
    units_per_case,
    cases_per_pallet,
  };
  skus.set(sku_id, sku);
  return {
    sku_id,
    name,
    supplier_id,
    units_per_case,
    cases_per_pallet,
  };
}

export function convertUom(req: Record<string, unknown>): {
  sku_id: string;
  quantity_each: number;
  unit: "EACH";
} {
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  const supplier_id = optionalSupplierId(req, "supplier_id");
  const sku = requireSku(sku_id);
  const pack = resolvePack(sku, supplier_id);
  const quantity_each = toEachWithPack(quantity, unit, pack);
  return { sku_id, quantity_each, unit: "EACH" };
}

export function registerVendorPack(req: Record<string, unknown>): VendorPack {
  const sku_id = requireNonEmptyString(req, "sku_id");
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const units_per_case = requirePositiveInt(req, "units_per_case");
  const cases_per_pallet = requirePositiveInt(req, "cases_per_pallet");
  const sku = requireSku(sku_id);
  requireSupplier(supplier_id);
  const key = vendorPackKey(sku_id, supplier_id);
  if (supplier_id === sku.supplier_id || vendorPacks.has(key)) {
    fail(
      "DUPLICATE_ID",
      `A pack configuration already exists for SKU '${sku_id}' and supplier '${supplier_id}'`,
    );
  }
  const pack: VendorPack = {
    sku_id,
    supplier_id,
    units_per_case,
    cases_per_pallet,
  };
  vendorPacks.set(key, pack);
  return {
    sku_id: pack.sku_id,
    supplier_id: pack.supplier_id,
    units_per_case: pack.units_per_case,
    cases_per_pallet: pack.cases_per_pallet,
  };
}

export function setSkuOrderRules(req: Record<string, unknown>): {
  sku_id: string;
  order_multiple_each: number;
  supplier_moqs: Record<string, number>;
} {
  const sku_id = requireNonEmptyString(req, "sku_id");
  const sku = requireSku(sku_id);

  const rawMultiple = req.order_multiple_each;
  const rawSupplier = req.supplier_id;
  const rawMoq = req.moq_each;

  const hasMultiple = rawMultiple !== undefined && rawMultiple !== null;
  const hasSupplier = rawSupplier !== undefined && rawSupplier !== null;
  const hasMoq = rawMoq !== undefined && rawMoq !== null;

  if (hasSupplier !== hasMoq) {
    fail(
      "VALIDATION_ERROR",
      "supplier_id and moq_each must be provided together",
    );
  }
  if (!hasMultiple && !hasSupplier) {
    fail(
      "VALIDATION_ERROR",
      "Provide order_multiple_each and/or (supplier_id, moq_each)",
    );
  }

  let multiple: number | null = null;
  if (hasMultiple) {
    if (!isStrictInt(rawMultiple) || rawMultiple < 1) {
      fail("VALIDATION_ERROR", "order_multiple_each must be an integer >= 1");
    }
    multiple = rawMultiple;
  }

  let supplier_id: string | null = null;
  let moq: number | null = null;
  if (hasSupplier) {
    if (!isNonEmptyString(rawSupplier)) {
      fail("VALIDATION_ERROR", "supplier_id must be a non-empty string");
    }
    supplier_id = rawSupplier;
    resolvePack(sku, supplier_id);
    if (!isStrictInt(rawMoq) || rawMoq < 1) {
      fail("VALIDATION_ERROR", "moq_each must be an integer >= 1");
    }
    moq = rawMoq;
  }

  if (multiple !== null) {
    skuOrderMultiples.set(sku_id, multiple);
  }
  if (supplier_id !== null && moq !== null) {
    let perSkuMoqs = skuSupplierMoqs.get(sku_id);
    if (!perSkuMoqs) {
      perSkuMoqs = new Map<string, number>();
      skuSupplierMoqs.set(sku_id, perSkuMoqs);
    }
    perSkuMoqs.set(supplier_id, moq);
  }

  const supplier_moqs: Record<string, number> = {};
  const perSku = skuSupplierMoqs.get(sku_id);
  if (perSku) {
    for (const key of [...perSku.keys()].sort()) {
      supplier_moqs[key] = perSku.get(key) as number;
    }
  }
  return {
    sku_id,
    order_multiple_each: orderMultipleFor(sku_id),
    supplier_moqs,
  };
}

export function getEntity(req: Record<string, unknown>): unknown {
  const entity_type = requireOneOfString(req, "entity_type", ENTITY_TYPE_VALUES);
  const id = requireNonEmptyString(req, "id");
  if (entity_type === "supplier") {
    const supplier = requireSupplier(id);
    return { supplier_id: supplier.supplier_id, name: supplier.name };
  }
  if (entity_type === "dc") {
    const dc = requireDc(id);
    return { dc_id: dc.dc_id, name: dc.name, region: dc.region };
  }
  if (entity_type === "store") {
    const store = requireStore(id);
    return {
      store_id: store.store_id,
      name: store.name,
      tier: store.tier,
      credit_limit: store.credit_limit,
    };
  }
  const sku = requireSku(id);
  return {
    sku_id: sku.sku_id,
    name: sku.name,
    supplier_id: sku.supplier_id,
    units_per_case: sku.units_per_case,
    cases_per_pallet: sku.cases_per_pallet,
  };
}

// ---------------------------------------------------------------------------
// Part 2: Append-only stock ledger
// ---------------------------------------------------------------------------

export function stockIn(req: Record<string, unknown>): LedgerMovement {
  const movement_id = requireNonEmptyString(req, "movement_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  if (movementIds.has(movement_id)) {
    fail("DUPLICATE_ID", `Movement '${movement_id}' already exists`);
  }
  requireDc(dc_id);
  const sku = requireSku(sku_id);
  const quantity_each = toEach(quantity, unit, sku);
  const from_bucket = "EXTERNAL_VENDOR";
  const to_bucket = dcAvailableBucket(dc_id);
  recordMovement(movement_id, from_bucket, to_bucket, sku_id, quantity_each);
  return {
    movement_id,
    from_bucket,
    to_bucket,
    sku_id,
    quantity_each,
  };
}

export function stockOut(req: Record<string, unknown>): LedgerMovement {
  const movement_id = requireNonEmptyString(req, "movement_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  if (movementIds.has(movement_id)) {
    fail("DUPLICATE_ID", `Movement '${movement_id}' already exists`);
  }
  requireDc(dc_id);
  const sku = requireSku(sku_id);
  const quantity_each = toEach(quantity, unit, sku);
  const from_bucket = dcAvailableBucket(dc_id);
  const to_bucket = "OUTBOUND_CONSUMED";
  if (getBalance(from_bucket, sku_id) < quantity_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient available stock in '${from_bucket}' for SKU '${sku_id}'`,
    );
  }
  recordMovement(movement_id, from_bucket, to_bucket, sku_id, quantity_each);
  return {
    movement_id,
    from_bucket,
    to_bucket,
    sku_id,
    quantity_each,
  };
}

export function getBalanceOp(req: Record<string, unknown>): {
  bucket: string;
  sku_id: string;
  quantity_each: number;
} {
  const bucket = requireNonEmptyString(req, "bucket");
  const sku_id = requireNonEmptyString(req, "sku_id");
  requireSku(sku_id);
  return { bucket, sku_id, quantity_each: getBalance(bucket, sku_id) };
}

export function exportLedger(): { movements: LedgerMovement[] } {
  return {
    movements: ledger.map((m) => ({
      movement_id: m.movement_id,
      from_bucket: m.from_bucket,
      to_bucket: m.to_bucket,
      sku_id: m.sku_id,
      quantity_each: m.quantity_each,
    })),
  };
}

// ---------------------------------------------------------------------------
// Part 1 (Task 02): Ledger reconciliation & drift handling
// ---------------------------------------------------------------------------

export function injectBalanceDrift(req: Record<string, unknown>): {
  bucket: string;
  sku_id: string;
  materialized_each: number;
} {
  const bucket = requireNonEmptyString(req, "bucket");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const delta_each = requireStrictInt(req, "delta_each");
  if (delta_each === 0) {
    fail("VALIDATION_ERROR", "delta_each must be non-zero");
  }
  requireSku(sku_id);
  adjustBalance(bucket, sku_id, delta_each);
  return {
    bucket,
    sku_id,
    materialized_each: getBalance(bucket, sku_id),
  };
}

export function reconcileSku(req: Record<string, unknown>): {
  dc_id: string;
  sku_id: string;
  drift_detected: boolean;
  frozen: boolean;
  available_materialized: number;
  available_replayed: number;
  reserved_materialized: number;
  reserved_replayed: number;
} {
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  requireDc(dc_id);
  requireSku(sku_id);

  const availBucket = dcAvailableBucket(dc_id);
  const resBucket = dcReservedBucket(dc_id);

  const available_materialized = getBalance(availBucket, sku_id);
  const available_replayed = replayBucketBalance(availBucket, sku_id);
  const reserved_materialized = getBalance(resBucket, sku_id);
  const reserved_replayed = replayBucketBalance(resBucket, sku_id);

  const drift_detected =
    available_materialized !== available_replayed ||
    reserved_materialized !== reserved_replayed;
  if (drift_detected) {
    freezeLocation(dc_id, sku_id);
  }

  return {
    dc_id,
    sku_id,
    drift_detected,
    frozen: isFrozen(dc_id, sku_id),
    available_materialized,
    available_replayed,
    reserved_materialized,
    reserved_replayed,
  };
}

export function rebuildProjection(req: Record<string, unknown>): {
  dc_id: string;
  sku_id: string;
  frozen: false;
  available_each: number;
  reserved_each: number;
} {
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  requireDc(dc_id);
  requireSku(sku_id);

  const availBucket = dcAvailableBucket(dc_id);
  const resBucket = dcReservedBucket(dc_id);

  const available_each = replayBucketBalance(availBucket, sku_id);
  const reserved_each = replayBucketBalance(resBucket, sku_id);
  setBalance(availBucket, sku_id, available_each);
  setBalance(resBucket, sku_id, reserved_each);
  unfreezeLocation(dc_id, sku_id);

  return {
    dc_id,
    sku_id,
    frozen: false,
    available_each,
    reserved_each,
  };
}

// ---------------------------------------------------------------------------
// Part 2 (Task 02): Multi-DC affinity routing
// ---------------------------------------------------------------------------

export function setStoreDcAffinity(req: Record<string, unknown>): {
  store_id: string;
  dc_priority: string[];
} {
  const store_id = requireNonEmptyString(req, "store_id");
  requireStore(store_id);

  const rawPriority = req.dc_priority;
  if (!Array.isArray(rawPriority) || rawPriority.length === 0) {
    fail("VALIDATION_ERROR", "dc_priority must be a non-empty array");
  }

  const seen = new Set<string>();
  const priority: string[] = [];
  for (let i = 0; i < rawPriority.length; i += 1) {
    const entry = rawPriority[i];
    if (!isNonEmptyString(entry)) {
      fail("VALIDATION_ERROR", `dc_priority[${i}] must be a non-empty string`);
    }
    if (seen.has(entry)) {
      fail(
        "VALIDATION_ERROR",
        `dc_priority contains duplicate DC '${entry}'`,
      );
    }
    seen.add(entry);
    requireDc(entry);
    priority.push(entry);
  }

  storeDcAffinity.set(store_id, priority);
  return { store_id, dc_priority: [...priority] };
}

// ---------------------------------------------------------------------------
// Part 3: Store replenishment PO submission engine
// ---------------------------------------------------------------------------

export function submitPo(req: Record<string, unknown>): StorePo {
  const po_id = requireNonEmptyString(req, "po_id");
  const store_id = requireNonEmptyString(req, "store_id");

  const rawDcId = req.dc_id;
  let explicitDcId: string | null = null;
  if (rawDcId !== undefined && rawDcId !== null) {
    if (!isNonEmptyString(rawDcId)) {
      fail("VALIDATION_ERROR", "dc_id must be a non-empty string");
    }
    explicitDcId = rawDcId;
  }

  let allow_split = false;
  if (req.allow_split !== undefined) {
    if (typeof req.allow_split !== "boolean") {
      fail("VALIDATION_ERROR", "allow_split must be a boolean");
    }
    allow_split = req.allow_split;
  }

  const ttl_days = parseOptionalTtlDays(req);
  const expiresAt = expiresAtForTtlDays(ttl_days);

  const unit_price = requireStrictInt(req, "unit_price");
  if (unit_price < 0) {
    fail("VALIDATION_ERROR", "unit_price must be >= 0");
  }
  if (purchaseOrders.has(po_id)) {
    fail("DUPLICATE_ID", `PO '${po_id}' already exists`);
  }
  requireStore(store_id);
  if (explicitDcId !== null) {
    requireDc(explicitDcId);
  }

  const rawLines = req.lines;
  if (!Array.isArray(rawLines) || rawLines.length === 0) {
    fail("VALIDATION_ERROR", "lines must be a non-empty array");
  }

  // Task 10: lines are attributed to their effective supplier (line.supplier_id
  // when provided, otherwise the SKU's default supplier). PO lines stay merged
  // per SKU, while per-supplier quantities are tracked for credit accounting.
  const aggregated: SupplierLine[] = [];
  const indexBySku = new Map<string, number>();
  for (let i = 0; i < rawLines.length; i += 1) {
    const lineObj = asRecord(rawLines[i], `lines[${i}]`);
    const sku_id = requireNonEmptyString(lineObj, "sku_id");
    const quantity = requirePositiveInt(lineObj, "quantity");
    const unit = requireUnit(lineObj, "unit");
    const supplier_id = optionalSupplierId(lineObj, "supplier_id");
    const sku = requireSku(sku_id);
    const pack = resolvePack(sku, supplier_id);
    const quantity_each = toEachWithPack(quantity, unit, pack);
    const lineSupplier = supplier_id === null ? sku.supplier_id : supplier_id;
    const existingIndex = indexBySku.get(sku_id);
    if (existingIndex === undefined) {
      indexBySku.set(sku_id, aggregated.length);
      aggregated.push({
        sku_id,
        quantity_each,
        suppliers: new Map<string, number>([[lineSupplier, quantity_each]]),
      });
    } else {
      aggregated[existingIndex].quantity_each += quantity_each;
      const perSupplier = aggregated[existingIndex].suppliers;
      perSupplier.set(
        lineSupplier,
        (perSupplier.get(lineSupplier) ?? 0) + quantity_each,
      );
    }
  }

  for (const line of aggregated) {
    const mult = orderMultipleFor(line.sku_id);
    if (line.quantity_each % mult !== 0) {
      fail(
        "VALIDATION_ERROR",
        `Aggregated quantity ${line.quantity_each} for SKU '${line.sku_id}' is not a multiple of order_multiple_each ${mult}`,
      );
    }
  }

  let totalQuantityEach = 0;
  for (const line of aggregated) {
    totalQuantityEach += line.quantity_each;
  }
  const total_cost = totalQuantityEach * unit_price;

  const totalQtyBySupplier = new Map<string, number>();
  for (const line of aggregated) {
    for (const [supplier_id, quantity_each] of line.suppliers) {
      totalQtyBySupplier.set(
        supplier_id,
        (totalQtyBySupplier.get(supplier_id) ?? 0) + quantity_each,
      );
    }
  }
  const totalCostBySupplier = costsFromSupplierQuantities(
    totalQtyBySupplier,
    unit_price,
  );
  // Every touched supplier bucket must have headroom before anything is charged.
  assertCreditHeadroom(store_id, totalCostBySupplier);

  let affinity: string[] | null = null;
  if (explicitDcId === null) {
    const configured = storeDcAffinity.get(store_id);
    if (!configured || configured.length === 0) {
      fail(
        "VALIDATION_ERROR",
        `Store '${store_id}' has no DC affinity configured`,
      );
    }
    affinity = configured;
  }

  const anySkuFrozenAt = (dc: string): boolean =>
    aggregated.some((line) => isFrozen(dc, line.sku_id));

  const canFulfillAllAt = (dc: string): boolean => {
    const availBucket = dcAvailableBucket(dc);
    const demanded = new Map<string, number>();
    for (const line of aggregated) {
      const wanted = (demanded.get(line.sku_id) ?? 0) + line.quantity_each;
      demanded.set(line.sku_id, wanted);
      if (getBalance(availBucket, line.sku_id) < wanted) {
        return false;
      }
    }
    return true;
  };

  const totalImmediateAt = (dc: string): number => {
    const availBucket = dcAvailableBucket(dc);
    const remainingAvail = new Map<string, number>();
    let total = 0;
    for (const line of aggregated) {
      const available = remainingAvail.has(line.sku_id)
        ? (remainingAvail.get(line.sku_id) as number)
        : getBalance(availBucket, line.sku_id);
      const mult = orderMultipleFor(line.sku_id);
      const cap = Math.min(Math.max(0, available), line.quantity_each);
      const immediate = Math.floor(cap / mult) * mult;
      remainingAvail.set(line.sku_id, Math.max(0, available - immediate));
      total += immediate;
    }
    return total;
  };

  let chosenDc: string;
  if (explicitDcId !== null) {
    chosenDc = explicitDcId;
  } else if (!allow_split) {
    let candidate: string | null = null;
    for (const dc of affinity as string[]) {
      if (anySkuFrozenAt(dc)) {
        continue;
      }
      if (canFulfillAllAt(dc)) {
        candidate = dc;
        break;
      }
    }
    if (candidate === null) {
      fail("NO_ELIGIBLE_DC", `No eligible DC found for store '${store_id}'`);
    }
    chosenDc = candidate;
  } else {
    let candidate: string | null = null;
    let bestScore = -1;
    for (const dc of affinity as string[]) {
      if (anySkuFrozenAt(dc)) {
        continue;
      }
      const score = totalImmediateAt(dc);
      if (score > bestScore) {
        bestScore = score;
        candidate = dc;
      }
    }
    if (candidate === null) {
      fail("NO_ELIGIBLE_DC", `No eligible DC found for store '${store_id}'`);
    }
    chosenDc = candidate;
  }

  if (anySkuFrozenAt(chosenDc)) {
    fail("SKU_FROZEN", `A PO SKU is frozen at DC '${chosenDc}'`);
  }

  const availBucket = dcAvailableBucket(chosenDc);
  const resBucket = dcReservedBucket(chosenDc);

  const supplierEntries = (
    lines: SupplierLine[],
  ): { sku_id: string; supplier_id: string; quantity_each: number }[] => {
    const entries: {
      sku_id: string;
      supplier_id: string;
      quantity_each: number;
    }[] = [];
    for (const line of lines) {
      for (const [supplier_id, quantity_each] of line.suppliers) {
        if (quantity_each > 0) {
          entries.push({ sku_id: line.sku_id, supplier_id, quantity_each });
        }
      }
    }
    return entries;
  };

  if (!allow_split) {
    for (const line of aggregated) {
      if (getBalance(availBucket, line.sku_id) < line.quantity_each) {
        fail(
          "INSUFFICIENT_STOCK",
          `Insufficient available stock in '${availBucket}' for SKU '${line.sku_id}'`,
        );
      }
    }

    for (let i = 0; i < aggregated.length; i += 1) {
      const line = aggregated[i];
      const movement_id = generateMovementId(`PO_RESERVE:${po_id}:${i}`);
      recordMovement(
        movement_id,
        availBucket,
        resBucket,
        line.sku_id,
        line.quantity_each,
      );
    }

    chargePoCredit(store_id, po_id, totalCostBySupplier);
    setPoLineSupplierQuantities(po_id, supplierEntries(aggregated));

    const po: StorePo = {
      po_id,
      store_id,
      dc_id: chosenDc,
      status: "RESERVED",
      total_cost,
      lines: aggregated.map((line) => ({
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      })),
    };
    purchaseOrders.set(po_id, po);
    poUnitPrice.set(po_id, unit_price);
    if (expiresAt !== null) {
      poExpiresAt.set(po_id, expiresAt);
    }
    emitEvent(
      "PO_RESERVED",
      po_id,
      store_id,
      chosenDc,
      singleSkuId(aggregated),
      totalQuantityEach,
      total_cost,
    );
    return clonePo(po);
  }

  // allow_split === true: compute immediate vs backordered quantities per SKU
  // line, then attribute each portion back to the suppliers of that line.
  interface SplitGroup {
    sku_id: string;
    quantity_each: number;
    supplier_id: string;
  }
  const immediateGroups: SplitGroup[] = [];
  const backorderGroups: SplitGroup[] = [];
  let immediateTotalEach = 0;
  let backorderTotalEach = 0;
  for (const line of aggregated) {
    const available = getBalance(availBucket, line.sku_id);
    const mult = orderMultipleFor(line.sku_id);
    const cap = Math.min(Math.max(0, available), line.quantity_each);
    const immediate = Math.floor(cap / mult) * mult;
    const backorder = line.quantity_each - immediate;
    immediateTotalEach += immediate;
    backorderTotalEach += backorder;
    let immediateLeft = immediate;
    for (const [supplier_id, quantity] of line.suppliers) {
      if (quantity <= 0) {
        continue;
      }
      const take = Math.min(quantity, immediateLeft);
      if (take > 0) {
        immediateGroups.push({
          sku_id: line.sku_id,
          quantity_each: take,
          supplier_id,
        });
        immediateLeft -= take;
      }
      const remainder = quantity - take;
      if (remainder > 0) {
        backorderGroups.push({
          sku_id: line.sku_id,
          quantity_each: remainder,
          supplier_id,
        });
      }
    }
  }
  const mergeGroups = (groups: SplitGroup[]): PoLine[] => {
    const merged: PoLine[] = [];
    const index = new Map<string, number>();
    for (const group of groups) {
      const at = index.get(group.sku_id);
      if (at === undefined) {
        index.set(group.sku_id, merged.length);
        merged.push({
          sku_id: group.sku_id,
          quantity_each: group.quantity_each,
        });
      } else {
        merged[at].quantity_each += group.quantity_each;
      }
    }
    return merged;
  };
  const immediateLines = mergeGroups(immediateGroups);
  const backorderLines = mergeGroups(backorderGroups);
  const immediateCost = immediateTotalEach * unit_price;
  const backorderCost = backorderTotalEach * unit_price;

  const immediateQtyBySupplier = new Map<string, number>();
  for (const group of immediateGroups) {
    immediateQtyBySupplier.set(
      group.supplier_id,
      (immediateQtyBySupplier.get(group.supplier_id) ?? 0) + group.quantity_each,
    );
  }
  const immediateCostBySupplier = costsFromSupplierQuantities(
    immediateQtyBySupplier,
    unit_price,
  );

  if (backorderLines.length === 0) {
    // Full availability: single RESERVED PO.
    for (let i = 0; i < aggregated.length; i += 1) {
      const line = aggregated[i];
      const movement_id = generateMovementId(`PO_RESERVE:${po_id}:${i}`);
      recordMovement(
        movement_id,
        availBucket,
        resBucket,
        line.sku_id,
        line.quantity_each,
      );
    }
    chargePoCredit(store_id, po_id, totalCostBySupplier);
    setPoLineSupplierQuantities(po_id, supplierEntries(aggregated));
    const po: StorePo = {
      po_id,
      store_id,
      dc_id: chosenDc,
      status: "RESERVED",
      total_cost,
      lines: aggregated.map((line) => ({
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      })),
    };
    purchaseOrders.set(po_id, po);
    poUnitPrice.set(po_id, unit_price);
    if (expiresAt !== null) {
      poExpiresAt.set(po_id, expiresAt);
    }
    emitEvent(
      "PO_RESERVED",
      po_id,
      store_id,
      chosenDc,
      singleSkuId(aggregated),
      totalQuantityEach,
      total_cost,
    );
    return clonePo(po);
  }

  if (immediateLines.length === 0) {
    // Zero availability: single BACKORDERED PO, zero ledger and credit effects.
    const po: StorePo = {
      po_id,
      store_id,
      dc_id: chosenDc,
      status: "BACKORDERED",
      total_cost: 0,
      lines: aggregated.map((line) => ({
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      })),
    };
    purchaseOrders.set(po_id, po);
    poUnitPrice.set(po_id, unit_price);
    setPoLineSupplierQuantities(po_id, supplierEntries(aggregated));
    return clonePo(po);
  }

  // Partial availability: split into immediate (A) and backorder (B) children.
  const childAId = `${po_id}-A`;
  const childBId = `${po_id}-B`;
  if (purchaseOrders.has(childAId)) {
    fail("DUPLICATE_ID", `PO '${childAId}' already exists`);
  }
  if (purchaseOrders.has(childBId)) {
    fail("DUPLICATE_ID", `PO '${childBId}' already exists`);
  }

  const childA: StorePo = {
    po_id: childAId,
    store_id,
    dc_id: chosenDc,
    status: "RESERVED",
    total_cost: immediateCost,
    lines: immediateLines.map((line) => ({
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    })),
  };
  const childB: StorePo = {
    po_id: childBId,
    store_id,
    dc_id: chosenDc,
    status: "BACKORDERED",
    total_cost: backorderCost,
    lines: backorderLines.map((line) => ({
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    })),
  };
  const root: StorePo = {
    po_id,
    store_id,
    dc_id: chosenDc,
    status: "SPLIT",
    total_cost: immediateCost,
    lines: aggregated.map((line) => ({
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    })),
    children: [childAId, childBId],
  };

  for (let i = 0; i < immediateLines.length; i += 1) {
    const line = immediateLines[i];
    const movement_id = generateMovementId(`PO_RESERVE:${childAId}:${i}`);
    recordMovement(
      movement_id,
      availBucket,
      resBucket,
      line.sku_id,
      line.quantity_each,
    );
  }
  chargePoCredit(store_id, childAId, immediateCostBySupplier);
  setPoLineSupplierQuantities(childAId, immediateGroups);
  setPoLineSupplierQuantities(childBId, backorderGroups);
  setPoLineSupplierQuantities(po_id, supplierEntries(aggregated));
  purchaseOrders.set(childAId, childA);
  purchaseOrders.set(childBId, childB);
  purchaseOrders.set(po_id, root);
  poUnitPrice.set(childAId, unit_price);
  poUnitPrice.set(childBId, unit_price);
  poUnitPrice.set(po_id, unit_price);
  poParent.set(childAId, po_id);
  poParent.set(childBId, po_id);
  if (expiresAt !== null) {
    poExpiresAt.set(childAId, expiresAt);
  }
  emitEvent(
    "PO_RESERVED",
    childAId,
    store_id,
    chosenDc,
    singleSkuId(immediateLines),
    immediateTotalEach,
    immediateCost,
  );
  return clonePo(root);
}

export function getPo(req: Record<string, unknown>): StorePo {
  const po_id = requireNonEmptyString(req, "po_id");
  const po = purchaseOrders.get(po_id);
  if (!po) {
    fail("NOT_FOUND", `PO '${po_id}' not found`);
  }
  return clonePo(po);
}

// ---------------------------------------------------------------------------
// Task 08 Part 1: PO cancellation, decrease-only amendment, alloc release
// ---------------------------------------------------------------------------

const CANCELLABLE_PO_STATUSES: readonly string[] = [
  "RESERVED",
  "STAGED",
  "BACKORDERED",
  "SPLIT",
  "PARTIALLY_CANCELLED",
];

export function cancelPo(req: Record<string, unknown>): {
  po_id: string;
  status: "CANCELLED";
  released_each: number;
  refunded_credit: number;
} {
  const po_id = requireNonEmptyString(req, "po_id");
  requireNonEmptyString(req, "reason");

  const po = purchaseOrders.get(po_id);
  if (!po) {
    fail("NOT_FOUND", `PO '${po_id}' not found`);
  }
  if (!CANCELLABLE_PO_STATUSES.includes(po.status)) {
    fail(
      "INVALID_STATE",
      `PO '${po_id}' is in status '${po.status}' and cannot be cancelled`,
    );
  }

  let released_each = 0;
  let refunded_credit = 0;

  if (po.status === "SPLIT" || po.status === "PARTIALLY_CANCELLED") {
    // Validate every non-cancelled child before mutating anything so the
    // cascade stays atomic.
    const toCancel: StorePo[] = [];
    const childIds = po.children ?? [];
    for (const childId of childIds) {
      const child = purchaseOrders.get(childId);
      if (!child) {
        fail("NOT_FOUND", `Child PO '${childId}' not found`);
      }
      if (child.status === "CANCELLED") {
        continue;
      }
      if (
        child.status !== "RESERVED" &&
        child.status !== "STAGED" &&
        child.status !== "BACKORDERED"
      ) {
        fail(
          "INVALID_STATE",
          `Child PO '${childId}' is in status '${child.status}' and cannot be cancelled`,
        );
      }
      toCancel.push(child);
    }
    for (const child of toCancel) {
      const outcome = cancelLeafPo(child);
      released_each += outcome.released_each;
      refunded_credit += outcome.refunded_credit;
      emitEvent(
        "PO_CANCELLED",
        child.po_id,
        child.store_id,
        child.dc_id,
        singleSkuId(child.lines),
        outcome.released_each,
        outcome.refunded_credit,
      );
    }
    po.status = "CANCELLED";
  } else {
    const outcome = cancelLeafPo(po);
    released_each = outcome.released_each;
    refunded_credit = outcome.refunded_credit;
    emitEvent(
      "PO_CANCELLED",
      po.po_id,
      po.store_id,
      po.dc_id,
      singleSkuId(po.lines),
      outcome.released_each,
      outcome.refunded_credit,
    );

    const parentId = poParent.get(po_id);
    if (parentId !== undefined) {
      const root = purchaseOrders.get(parentId);
      if (root && root.status !== "CANCELLED") {
        const childIds = root.children ?? [];
        let allCancelled = true;
        for (const childId of childIds) {
          const child = purchaseOrders.get(childId);
          if (!child || child.status !== "CANCELLED") {
            allCancelled = false;
            break;
          }
        }
        root.status = allCancelled ? "CANCELLED" : "PARTIALLY_CANCELLED";
      }
    }
  }

  return {
    po_id,
    status: "CANCELLED",
    released_each,
    refunded_credit,
  };
}

export function amendPo(req: Record<string, unknown>): {
  po_id: string;
  status: "RESERVED";
  released_each: number;
  refunded_credit: number;
  total_cost: number;
  lines: PoLine[];
} {
  const po_id = requireNonEmptyString(req, "po_id");
  const po = purchaseOrders.get(po_id);
  if (!po) {
    fail("NOT_FOUND", `PO '${po_id}' not found`);
  }
  if (po.status !== "RESERVED") {
    fail(
      "INVALID_STATE",
      `PO '${po_id}' is in status '${po.status}', expected 'RESERVED'`,
    );
  }
  if (po.children !== undefined) {
    fail(
      "INVALID_STATE",
      `PO '${po_id}' is a split root and cannot be amended`,
    );
  }
  const lotEntries = poLotAllocations.get(po_id);
  if (lotEntries !== undefined && lotEntries.length > 0) {
    fail(
      "INVALID_STATE",
      `PO '${po_id}' is a FEFO lot-allocated PO and cannot be amended`,
    );
  }

  const rawLines = req.lines;
  if (!Array.isArray(rawLines) || rawLines.length === 0) {
    fail("VALIDATION_ERROR", "lines must be a non-empty array");
  }

  const amendedBySku = new Map<string, number>();
  for (let i = 0; i < rawLines.length; i += 1) {
    const lineObj = asRecord(rawLines[i], `lines[${i}]`);
    const sku_id = requireNonEmptyString(lineObj, "sku_id");
    const quantity = requirePositiveInt(lineObj, "quantity");
    const unit = requireUnit(lineObj, "unit");
    const supplier_id = optionalSupplierId(lineObj, "supplier_id");
    const sku = requireSku(sku_id);
    const pack = resolvePack(sku, supplier_id);
    const quantity_each = toEachWithPack(quantity, unit, pack);
    amendedBySku.set(sku_id, (amendedBySku.get(sku_id) ?? 0) + quantity_each);
  }

  const existingBySku = new Map<string, number>();
  let oldTotalEach = 0;
  for (const line of po.lines) {
    existingBySku.set(
      line.sku_id,
      (existingBySku.get(line.sku_id) ?? 0) + line.quantity_each,
    );
    oldTotalEach += line.quantity_each;
  }

  let newTotalEach = 0;
  for (const [sku_id, quantity_each] of amendedBySku) {
    const existingQuantity = existingBySku.get(sku_id);
    if (existingQuantity === undefined) {
      fail(
        "VALIDATION_ERROR",
        `Amendment introduces new SKU '${sku_id}' not present on PO '${po_id}'`,
      );
    }
    if (quantity_each > existingQuantity) {
      fail(
        "VALIDATION_ERROR",
        `Amendment increases quantity for SKU '${sku_id}' from ${existingQuantity} to ${quantity_each}`,
      );
    }
    if (quantity_each > 0) {
      const mult = orderMultipleFor(sku_id);
      if (quantity_each % mult !== 0) {
        fail(
          "VALIDATION_ERROR",
          `Amended quantity ${quantity_each} for SKU '${sku_id}' is not a multiple of order_multiple_each ${mult}`,
        );
      }
    }
    newTotalEach += quantity_each;
  }

  if (newTotalEach === 0) {
    fail("VALIDATION_ERROR", "Amendment cannot reduce total quantity to zero");
  }
  if (oldTotalEach - newTotalEach <= 0) {
    fail("VALIDATION_ERROR", "Amendment must make a net quantity reduction");
  }

  const unit_price = poUnitPrice.get(po_id) ?? 0;
  const from_bucket = dcReservedBucket(po.dc_id);
  const to_bucket = dcAvailableBucket(po.dc_id);

  let released_each = 0;
  const newLines: PoLine[] = [];
  const releaseQtyBySupplier = new Map<string, number>();
  for (let i = 0; i < po.lines.length; i += 1) {
    const line = po.lines[i];
    const amendedQuantity = amendedBySku.get(line.sku_id) ?? 0;
    const delta = line.quantity_each - amendedQuantity;
    if (delta > 0) {
      const movement_id = generateMovementId(
        `PO_AMEND:${po_id}:${line.sku_id}`,
      );
      recordMovement(
        movement_id,
        from_bucket,
        to_bucket,
        line.sku_id,
        delta,
      );
      released_each += delta;
      // Refund the suppliers that originally supplied the released quantity.
      const taken = takePoLineSupplierQuantity(po_id, line.sku_id, delta, null);
      for (const [supplier_id, quantity_each] of taken) {
        releaseQtyBySupplier.set(
          supplier_id,
          (releaseQtyBySupplier.get(supplier_id) ?? 0) + quantity_each,
        );
      }
    }
    if (amendedQuantity > 0) {
      newLines.push({ sku_id: line.sku_id, quantity_each: amendedQuantity });
    }
  }

  let refunded_credit = 0;
  for (const [supplier_id, quantity_each] of releaseQtyBySupplier) {
    const amount = quantity_each * unit_price;
    refunded_credit += refundSupplierCredit(po.store_id, supplier_id, amount);
    reducePoCharge(po_id, supplier_id, amount);
  }
  po.lines = newLines;
  po.total_cost = newTotalEach * unit_price;
  emitEvent(
    "PO_AMENDED",
    po.po_id,
    po.store_id,
    po.dc_id,
    singleSkuId(newLines),
    released_each,
    refunded_credit,
  );

  return {
    po_id,
    status: "RESERVED",
    released_each,
    refunded_credit,
    total_cost: po.total_cost,
    lines: newLines.map((line) => ({
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    })),
  };
}

export function releaseAllocation(req: Record<string, unknown>): {
  allocation_id: string;
  dc_id: string;
  sku_id: string;
  released_each: number;
  status: "RELEASED";
} {
  const allocation_id = requireNonEmptyString(req, "allocation_id");
  const record = allocations.get(allocation_id);
  if (!record) {
    fail("NOT_FOUND", `Allocation '${allocation_id}' not found`);
  }
  const currentStatus = allocationStatus.get(allocation_id) ?? "ACTIVE";
  if (currentStatus !== "ACTIVE") {
    fail(
      "INVALID_STATE",
      `Allocation '${allocation_id}' is in status '${currentStatus}' and cannot be released`,
    );
  }

  const from_bucket = dcReservedBucket(record.dc_id);
  const to_bucket = dcAvailableBucket(record.dc_id);
  let released_each = 0;
  for (let i = 0; i < record.allocations.length; i += 1) {
    const entry = record.allocations[i];
    if (entry.allocated_each <= 0) {
      continue;
    }
    const movement_id = generateMovementId(
      `ALLOC_RELEASE:${allocation_id}:${i}`,
    );
    recordMovement(
      movement_id,
      from_bucket,
      to_bucket,
      record.sku_id,
      entry.allocated_each,
    );
    released_each += entry.allocated_each;
  }
  allocationStatus.set(allocation_id, "RELEASED");

  return {
    allocation_id,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    released_each,
    status: "RELEASED",
  };
}

// ---------------------------------------------------------------------------
// Part 4: Inbound supplier receiving
// ---------------------------------------------------------------------------

export function createSupplierPo(req: Record<string, unknown>): SupplierPo {
  const spo_id = requireNonEmptyString(req, "spo_id");
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  if (supplierPos.has(spo_id)) {
    fail("DUPLICATE_ID", `Supplier PO '${spo_id}' already exists`);
  }
  requireSupplier(supplier_id);
  requireDc(dc_id);
  const sku = requireSku(sku_id);
  if (
    sku.supplier_id !== supplier_id &&
    !vendorPacks.has(vendorPackKey(sku_id, supplier_id))
  ) {
    fail(
      "VALIDATION_ERROR",
      `SKU '${sku_id}' is not supplied by supplier '${supplier_id}'`,
    );
  }
  const pack = resolvePack(sku, supplier_id);
  const ordered_each = toEachWithPack(quantity, unit, pack);
  const moq = supplierMoqFor(sku_id, supplier_id);
  if (ordered_each < moq) {
    fail(
      "VALIDATION_ERROR",
      `Ordered quantity ${ordered_each} is below the MOQ ${moq} for SKU '${sku_id}' and supplier '${supplier_id}'`,
    );
  }
  if (ordered_each % pack.units_per_case !== 0) {
    fail(
      "VALIDATION_ERROR",
      `Ordered quantity ${ordered_each} is not a whole multiple of units_per_case ${pack.units_per_case} for SKU '${sku_id}'`,
    );
  }
  const spo: SupplierPo = {
    spo_id,
    supplier_id,
    dc_id,
    sku_id,
    ordered_each,
    received_each: 0,
    status: "CREATED",
  };
  supplierPos.set(spo_id, spo);
  return cloneSupplierPo(spo);
}

export function acknowledgeSupplierPo(
  req: Record<string, unknown>,
): SupplierPo {
  const spo_id = requireNonEmptyString(req, "spo_id");
  const spo = supplierPos.get(spo_id);
  if (!spo) {
    fail("NOT_FOUND", `Supplier PO '${spo_id}' not found`);
  }
  if (spo.status !== "CREATED") {
    fail(
      "INVALID_STATE",
      `Supplier PO '${spo_id}' is in status '${spo.status}', expected 'CREATED'`,
    );
  }
  spo.status = "ACKNOWLEDGED";
  return cloneSupplierPo(spo);
}

export function receiveSupplierGoods(req: Record<string, unknown>): {
  grn_id: string;
  spo_id: string;
  dc_id: string;
  sku_id: string;
  received_each: number;
  total_received_each: number;
  status: string;
} {
  const grn_id = requireNonEmptyString(req, "grn_id");
  const spo_id = requireNonEmptyString(req, "spo_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  if (grnIds.has(grn_id)) {
    fail("DUPLICATE_ID", `GRN '${grn_id}' already exists`);
  }
  const spo = supplierPos.get(spo_id);
  if (!spo) {
    fail("NOT_FOUND", `Supplier PO '${spo_id}' not found`);
  }
  if (spo.status !== "ACKNOWLEDGED" && spo.status !== "PARTIALLY_RECEIVED") {
    fail(
      "INVALID_STATE",
      `Supplier PO '${spo_id}' is in status '${spo.status}', expected 'ACKNOWLEDGED' or 'PARTIALLY_RECEIVED'`,
    );
  }
  const sku = requireSku(spo.sku_id);
  const pack = resolvePack(sku, spo.supplier_id);
  const quantity_each = toEachWithPack(quantity, unit, pack);
  if (spo.received_each + quantity_each > spo.ordered_each) {
    fail(
      "OVER_RECEIPT",
      `Receiving ${quantity_each} each would exceed ordered quantity ${spo.ordered_each}`,
    );
  }
  const movement_id = generateMovementId(`GRN:${grn_id}`);
  recordMovement(
    movement_id,
    "EXTERNAL_VENDOR",
    dcAvailableBucket(spo.dc_id),
    spo.sku_id,
    quantity_each,
  );
  grnIds.add(grn_id);
  spo.received_each += quantity_each;
  spo.status =
    spo.received_each >= spo.ordered_each ? "RECEIVED" : "PARTIALLY_RECEIVED";
  emitEvent(
    "SPO_RECEIVED",
    spo.spo_id,
    null,
    spo.dc_id,
    spo.sku_id,
    quantity_each,
    0,
  );
  return {
    grn_id,
    spo_id,
    dc_id: spo.dc_id,
    sku_id: spo.sku_id,
    received_each: quantity_each,
    total_received_each: spo.received_each,
    status: spo.status,
  };
}

// ---------------------------------------------------------------------------
// Task 07: direct dock-to-staging cross-docking
// ---------------------------------------------------------------------------

export function receiveCrossDock(req: Record<string, unknown>): {
  grn_id: string;
  spo_id: string;
  dc_id: string;
  sku_id: string;
  target_po_id: string;
  staged_po_id: string;
  staged_each: number;
  remaining_backorder_each: number;
  spo_status: string;
} {
  const grn_id = requireNonEmptyString(req, "grn_id");
  const spo_id = requireNonEmptyString(req, "spo_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  const target_po_id = requireNonEmptyString(req, "target_po_id");

  if (grnIds.has(grn_id)) {
    fail("DUPLICATE_ID", `GRN '${grn_id}' already exists`);
  }
  const spo = supplierPos.get(spo_id);
  if (!spo) {
    fail("NOT_FOUND", `Supplier PO '${spo_id}' not found`);
  }
  if (spo.status !== "ACKNOWLEDGED" && spo.status !== "PARTIALLY_RECEIVED") {
    fail(
      "INVALID_STATE",
      `Supplier PO '${spo_id}' is in status '${spo.status}', expected 'ACKNOWLEDGED' or 'PARTIALLY_RECEIVED'`,
    );
  }

  const target_po = purchaseOrders.get(target_po_id);
  if (!target_po) {
    fail("NOT_FOUND", `PO '${target_po_id}' not found`);
  }
  if (target_po.status !== "BACKORDERED") {
    fail(
      "INVALID_STATE",
      `PO '${target_po_id}' is in status '${target_po.status}', expected 'BACKORDERED'`,
    );
  }

  const sku = requireSku(spo.sku_id);
  const pack = resolvePack(sku, spo.supplier_id);
  const quantity_each = toEachWithPack(quantity, unit, pack);

  if (target_po.dc_id !== spo.dc_id) {
    fail(
      "VALIDATION_ERROR",
      `PO '${target_po_id}' does not belong to DC '${spo.dc_id}'`,
    );
  }
  const matchingLines = target_po.lines.filter(
    (line) => line.sku_id === spo.sku_id,
  );
  if (matchingLines.length !== 1) {
    fail(
      "VALIDATION_ERROR",
      `PO '${target_po_id}' must have exactly one line for SKU '${spo.sku_id}' at DC '${spo.dc_id}'`,
    );
  }
  const targetLine = matchingLines[0];

  if (isFrozen(spo.dc_id, spo.sku_id)) {
    fail(
      "SKU_FROZEN",
      `SKU '${spo.sku_id}' is frozen at DC '${spo.dc_id}'`,
    );
  }
  if (spo.received_each + quantity_each > spo.ordered_each) {
    fail(
      "OVER_RECEIPT",
      `Receiving ${quantity_each} each would exceed ordered quantity ${spo.ordered_each}`,
    );
  }
  const target_line_each = targetLine.quantity_each;
  if (quantity_each > target_line_each) {
    fail(
      "VALIDATION_ERROR",
      `Cross-dock quantity ${quantity_each} exceeds the backordered PO line quantity ${target_line_each}`,
    );
  }

  requireStore(target_po.store_id);
  const unit_price = poUnitPrice.get(target_po_id) ?? 0;
  // Attribute the cross-docked quantity to the supplier(s) that originally
  // supplied the backordered line, preferring the delivering supplier.
  let creditQtyBySupplier = planPoLineSupplierTake(
    target_po_id,
    spo.sku_id,
    quantity_each,
    spo.supplier_id,
  );
  if (creditQtyBySupplier.size === 0) {
    const fallback =
      defaultLineSupplierId(spo.sku_id) ?? spo.supplier_id;
    creditQtyBySupplier = new Map<string, number>([
      [fallback, quantity_each],
    ]);
  }
  const creditCostBySupplier = costsFromSupplierQuantities(
    creditQtyBySupplier,
    unit_price,
  );
  assertCreditHeadroom(target_po.store_id, creditCostBySupplier);

  // Plan the staged PO identity before mutating anything so that the operation
  // stays atomic.
  const remaining = target_line_each - quantity_each;
  let staged_po_id = target_po_id;
  if (remaining > 0) {
    const next = (crossDockCounters.get(target_po_id) ?? 0) + 1;
    const child_id = `${target_po_id}-CD-${next}`;
    if (purchaseOrders.has(child_id)) {
      fail("DUPLICATE_ID", `PO '${child_id}' already exists`);
    }
    crossDockCounters.set(target_po_id, next);
    staged_po_id = child_id;
  }

  const dc_id = spo.dc_id;
  const inbound_dock = dcInboundDockBucket(dc_id);
  const outbound_staging = dcOutboundStagingBucket(dc_id);

  const dock_movement_id = generateMovementId(`CROSS_DOCK:${grn_id}:0`);
  recordMovement(
    dock_movement_id,
    "EXTERNAL_VENDOR",
    inbound_dock,
    spo.sku_id,
    quantity_each,
  );
  const staging_movement_id = generateMovementId(`CROSS_DOCK:${grn_id}:1`);
  recordMovement(
    staging_movement_id,
    inbound_dock,
    outbound_staging,
    spo.sku_id,
    quantity_each,
  );
  grnIds.add(grn_id);

  spo.received_each += quantity_each;
  spo.status =
    spo.received_each >= spo.ordered_each ? "RECEIVED" : "PARTIALLY_RECEIVED";

  applyPoLineSupplierTake(target_po_id, spo.sku_id, creditQtyBySupplier);

  if (remaining === 0) {
    target_po.status = "STAGED";
    chargePoCredit(target_po.store_id, target_po_id, creditCostBySupplier);
  } else {
    targetLine.quantity_each = remaining;
    target_po.total_cost =
      target_po.total_cost > 0 ? remaining * unit_price : 0;
    const child: StorePo = {
      po_id: staged_po_id,
      store_id: target_po.store_id,
      dc_id: target_po.dc_id,
      status: "STAGED",
      total_cost: quantity_each * unit_price,
      lines: [{ sku_id: spo.sku_id, quantity_each }],
    };
    purchaseOrders.set(staged_po_id, child);
    poUnitPrice.set(staged_po_id, unit_price);
    setPoLineSupplierQuantities(
      staged_po_id,
      [...creditQtyBySupplier].map(([supplier_id, quantityEach]) => ({
        sku_id: spo.sku_id,
        supplier_id,
        quantity_each: quantityEach,
      })),
    );
    chargePoCredit(target_po.store_id, staged_po_id, creditCostBySupplier);
  }
  emitEvent(
    "PO_STAGED",
    staged_po_id,
    target_po.store_id,
    dc_id,
    spo.sku_id,
    quantity_each,
    quantity_each * unit_price,
  );

  return {
    grn_id,
    spo_id,
    dc_id,
    sku_id: spo.sku_id,
    target_po_id,
    staged_po_id,
    staged_each: quantity_each,
    remaining_backorder_each: remaining,
    spo_status: spo.status,
  };
}

// ---------------------------------------------------------------------------
// Part 5: WMS shipment event ingestion & idempotency
// ---------------------------------------------------------------------------

export function ingestWmsDispatch(
  req: Record<string, unknown>,
): DispatchData {
  const event_id = requireNonEmptyString(req, "event_id");
  const idempotency_key = requireNonEmptyString(req, "idempotency_key");
  const po_id = requireNonEmptyString(req, "po_id");
  const shipment_id = requireNonEmptyString(req, "shipment_id");

  const cached =
    dispatchByEventId.get(event_id) ?? dispatchByIdemKey.get(idempotency_key);
  if (cached) {
    return { ...cached };
  }

  const po = purchaseOrders.get(po_id);
  if (!po) {
    fail("NOT_FOUND", `PO '${po_id}' not found`);
  }

  if (po.status === "RECEIPT_PENDING_DISPATCH") {
    // Out-of-order receipt already arrived: validate the shipment, then
    // execute both ledger legs (DC reserved -> in transit -> store on hand).
    const pending = pendingReceiptByPo.get(po_id);
    if (!pending) {
      fail(
        "INVALID_STATE",
        `PO '${po_id}' has no pending receipt to reconcile`,
      );
    }
    if (pending.shipment_id !== shipment_id) {
      fail(
        "SHIPMENT_MISMATCH",
        `shipment_id '${shipment_id}' does not match pending receipt shipment '${pending.shipment_id}' for PO '${po_id}'`,
      );
    }
    const from_bucket = dcReservedBucket(po.dc_id);
    const store_bucket = storeOnHandBucket(po.store_id);
    let total_dispatched_each = 0;
    for (let i = 0; i < po.lines.length; i += 1) {
      const line = po.lines[i];
      const dispatch_movement_id = generateMovementId(
        `WMS_DISPATCH:${event_id}:${i}`,
      );
      recordMovement(
        dispatch_movement_id,
        from_bucket,
        STORE_IN_TRANSIT_BUCKET,
        line.sku_id,
        line.quantity_each,
      );
      const deliver_movement_id = generateMovementId(
        `WMS_DISPATCH_DELIVER:${event_id}:${i}`,
      );
      recordMovement(
        deliver_movement_id,
        STORE_IN_TRANSIT_BUCKET,
        store_bucket,
        line.sku_id,
        line.quantity_each,
      );
      total_dispatched_each += line.quantity_each;
    }
    po.status = "DELIVERED";
    pendingReceiptByPo.delete(po_id);
    emitEvent(
      "PO_DISPATCHED",
      po.po_id,
      po.store_id,
      po.dc_id,
      singleSkuId(po.lines),
      total_dispatched_each,
      po.total_cost,
    );

    const data: DispatchData = {
      event_id,
      idempotency_key,
      po_id,
      shipment_id,
      dc_id: po.dc_id,
      status: "DELIVERED",
      total_dispatched_each,
    };
    dispatchByEventId.set(event_id, data);
    dispatchByIdemKey.set(idempotency_key, data);
    return { ...data };
  }

  if (po.status !== "RESERVED" && po.status !== "STAGED") {
    fail(
      "INVALID_STATE",
      `PO '${po_id}' is in status '${po.status}', expected 'RESERVED' or 'STAGED'`,
    );
  }

  const from_bucket =
    po.status === "STAGED"
      ? dcOutboundStagingBucket(po.dc_id)
      : dcReservedBucket(po.dc_id);
  let total_dispatched_each = 0;
  for (let i = 0; i < po.lines.length; i += 1) {
    const line = po.lines[i];
    const movement_id = generateMovementId(`WMS_DISPATCH:${event_id}:${i}`);
    recordMovement(movement_id, from_bucket, "IN_TRANSIT", line.sku_id, line.quantity_each);
    total_dispatched_each += line.quantity_each;
  }
  po.status = "DISPATCHED";
  dispatchedShipmentByPo.set(po_id, shipment_id);
  emitEvent(
    "PO_DISPATCHED",
    po.po_id,
    po.store_id,
    po.dc_id,
    singleSkuId(po.lines),
    total_dispatched_each,
    po.total_cost,
  );

  const data: DispatchData = {
    event_id,
    idempotency_key,
    po_id,
    shipment_id,
    dc_id: po.dc_id,
    status: "DISPATCHED",
    total_dispatched_each,
  };
  dispatchByEventId.set(event_id, data);
  dispatchByIdemKey.set(idempotency_key, data);
  return { ...data };
}

export function ingestStoreReceipt(
  req: Record<string, unknown>,
): StoreReceiptData {
  const event_id = requireNonEmptyString(req, "event_id");
  const idempotency_key = requireNonEmptyString(req, "idempotency_key");
  const po_id = requireNonEmptyString(req, "po_id");
  const shipment_id = requireNonEmptyString(req, "shipment_id");

  const cached =
    storeReceiptByEventId.get(event_id) ??
    storeReceiptByIdemKey.get(idempotency_key);
  if (cached) {
    return { ...cached };
  }

  const po = purchaseOrders.get(po_id);
  if (!po) {
    fail("NOT_FOUND", `PO '${po_id}' not found`);
  }

  let total_received_each = 0;
  for (const line of po.lines) {
    total_received_each += line.quantity_each;
  }

  if (po.status === "DISPATCHED") {
    const dispatchedShipment = dispatchedShipmentByPo.get(po_id);
    if (dispatchedShipment === undefined || dispatchedShipment !== shipment_id) {
      fail(
        "SHIPMENT_MISMATCH",
        `shipment_id '${shipment_id}' does not match dispatched shipment for PO '${po_id}'`,
      );
    }
    const store_bucket = storeOnHandBucket(po.store_id);
    for (let i = 0; i < po.lines.length; i += 1) {
      const line = po.lines[i];
      if (getBalance(STORE_IN_TRANSIT_BUCKET, line.sku_id) < line.quantity_each) {
        fail(
          "INSUFFICIENT_STOCK",
          `Insufficient in-transit stock for SKU '${line.sku_id}'`,
        );
      }
    }
    for (let i = 0; i < po.lines.length; i += 1) {
      const line = po.lines[i];
      const movement_id = generateMovementId(`STORE_RECEIPT:${event_id}:${i}`);
      recordMovement(
        movement_id,
        STORE_IN_TRANSIT_BUCKET,
        store_bucket,
        line.sku_id,
        line.quantity_each,
      );
    }
    po.status = "DELIVERED";
    emitEvent(
      "GOODS_RECEIVED",
      po.po_id,
      po.store_id,
      po.dc_id,
      singleSkuId(po.lines),
      total_received_each,
      po.total_cost,
    );

    const data: StoreReceiptData = {
      event_id,
      idempotency_key,
      po_id,
      shipment_id,
      store_id: po.store_id,
      status: "DELIVERED",
      total_received_each,
      anomaly: null,
    };
    storeReceiptByEventId.set(event_id, data);
    storeReceiptByIdemKey.set(idempotency_key, data);
    return { ...data };
  }

  if (po.status === "RESERVED") {
    // Out-of-order: record the pending receipt without touching the ledger.
    const pending: PendingReceipt = { po_id, shipment_id };
    pendingReceiptByPo.set(po_id, pending);
    po.status = "RECEIPT_PENDING_DISPATCH";

    const data: StoreReceiptData = {
      event_id,
      idempotency_key,
      po_id,
      shipment_id,
      store_id: po.store_id,
      status: "RECEIPT_PENDING_DISPATCH",
      total_received_each,
      anomaly: "OUT_OF_ORDER_RECEIPT",
    };
    storeReceiptByEventId.set(event_id, data);
    storeReceiptByIdemKey.set(idempotency_key, data);
    return { ...data };
  }

  fail(
    "INVALID_STATE",
    `PO '${po_id}' is in status '${po.status}', expected 'RESERVED' or 'DISPATCHED'`,
  );
}

// ---------------------------------------------------------------------------
// Task 05 Part 2: Store receipt discrepancies & reverse logistics (RMA)
// ---------------------------------------------------------------------------

export function recordStoreDiscrepancyReceipt(req: Record<string, unknown>): {
  receipt_id: string;
  po_id: string;
  store_id: string;
  sku_id: string;
  shipped_each: number;
  good_each: number;
  damaged_each: number;
  short_each: number;
  status: string;
} {
  const receipt_id = requireNonEmptyString(req, "receipt_id");
  const po_id = requireNonEmptyString(req, "po_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const good_each = requireStrictInt(req, "good_each");
  const damaged_each = requireStrictInt(req, "damaged_each");

  if (good_each < 0) {
    fail("VALIDATION_ERROR", "good_each must be >= 0");
  }
  if (damaged_each < 0) {
    fail("VALIDATION_ERROR", "damaged_each must be >= 0");
  }
  if (discrepancyReceiptIds.has(receipt_id)) {
    fail("DUPLICATE_ID", `Receipt '${receipt_id}' already exists`);
  }

  const po = purchaseOrders.get(po_id);
  if (!po) {
    fail("NOT_FOUND", `PO '${po_id}' not found`);
  }
  if (po.status !== "DISPATCHED") {
    fail(
      "INVALID_STATE",
      `PO '${po_id}' is in status '${po.status}', expected 'DISPATCHED'`,
    );
  }

  const line = po.lines.find((l) => l.sku_id === sku_id);
  if (!line) {
    fail("NOT_FOUND", `PO '${po_id}' has no line for SKU '${sku_id}'`);
  }
  const shipped_each = line.quantity_each;
  if (good_each + damaged_each > shipped_each) {
    fail(
      "VALIDATION_ERROR",
      `good_each + damaged_each exceeds shipped quantity ${shipped_each}`,
    );
  }

  const short_each = shipped_each - good_each - damaged_each;
  const loss_each = damaged_each + short_each;

  if (getBalance(STORE_IN_TRANSIT_BUCKET, sku_id) < good_each + loss_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient in-transit stock for SKU '${sku_id}'`,
    );
  }

  const store_bucket = storeOnHandBucket(po.store_id);
  if (good_each > 0) {
    const movement_id = generateMovementId(`DISCREPANCY_GOOD:${receipt_id}`);
    recordMovement(
      movement_id,
      STORE_IN_TRANSIT_BUCKET,
      store_bucket,
      sku_id,
      good_each,
    );
  }
  if (loss_each > 0) {
    const movement_id = generateMovementId(`DISCREPANCY_LOSS:${receipt_id}`);
    recordMovement(
      movement_id,
      STORE_IN_TRANSIT_BUCKET,
      LOSS_UNSELLABLE_BUCKET,
      sku_id,
      loss_each,
    );
  }

  discrepancyReceiptIds.add(receipt_id);
  const status = loss_each > 0 ? "DELIVERED_WITH_DISCREPANCY" : "DELIVERED";
  po.status = status;
  const unit_price = poUnitPrice.get(po_id) ?? 0;
  emitEvent(
    "DISCREPANCY_RECORDED",
    po.po_id,
    po.store_id,
    po.dc_id,
    sku_id,
    loss_each,
    loss_each * unit_price,
  );

  return {
    receipt_id,
    po_id,
    store_id: po.store_id,
    sku_id,
    shipped_each,
    good_each,
    damaged_each,
    short_each,
    status,
  };
}

export function cloneRma(rma: Rma): Rma {
  return {
    rma_id: rma.rma_id,
    store_id: rma.store_id,
    dc_id: rma.dc_id,
    sku_id: rma.sku_id,
    quantity_each: rma.quantity_each,
    total_credit: rma.total_credit,
    reason: rma.reason,
    status: rma.status,
  };
}

export function createRma(req: Record<string, unknown>): Rma {
  const rma_id = requireNonEmptyString(req, "rma_id");
  const store_id = requireNonEmptyString(req, "store_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  const unit_credit = requireStrictInt(req, "unit_credit");
  const reason = requireNonEmptyString(req, "reason");

  if (unit_credit < 0) {
    fail("VALIDATION_ERROR", "unit_credit must be >= 0");
  }
  if (rmas.has(rma_id)) {
    fail("DUPLICATE_ID", `RMA '${rma_id}' already exists`);
  }
  requireStore(store_id);
  requireDc(dc_id);
  const sku = requireSku(sku_id);

  const quantity_each = toEach(quantity, unit, sku);
  const from_bucket = storeOnHandBucket(store_id);
  if (getBalance(from_bucket, sku_id) < quantity_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient on-hand stock in '${from_bucket}' for SKU '${sku_id}'`,
    );
  }

  const to_bucket = dcQuarantineBucket(dc_id);
  const movement_id = generateMovementId(`RMA_CREATE:${rma_id}`);
  recordMovement(
    movement_id,
    from_bucket,
    to_bucket,
    sku_id,
    quantity_each,
  );

  const total_credit = quantity_each * unit_credit;
  const rma: Rma = {
    rma_id,
    store_id,
    dc_id,
    sku_id,
    quantity_each,
    total_credit,
    reason,
    status: "IN_QUARANTINE",
  };
  rmas.set(rma_id, rma);
  emitEvent(
    "RMA_CREATED",
    rma_id,
    store_id,
    dc_id,
    sku_id,
    quantity_each,
    total_credit,
  );
  return cloneRma(rma);
}

export function disposeRma(req: Record<string, unknown>): Rma & {
  store_credit_used: number;
} {
  const rma_id = requireNonEmptyString(req, "rma_id");
  const disposition = requireOneOfString(req, "disposition", [
    "RESTOCK",
    "RETURN_TO_VENDOR",
  ]);

  const rma = rmas.get(rma_id);
  if (!rma) {
    fail("NOT_FOUND", `RMA '${rma_id}' not found`);
  }
  if (rma.status !== "IN_QUARANTINE") {
    fail(
      "INVALID_STATE",
      `RMA '${rma_id}' is in status '${rma.status}', expected 'IN_QUARANTINE'`,
    );
  }

  const from_bucket = dcQuarantineBucket(rma.dc_id);
  if (getBalance(from_bucket, rma.sku_id) < rma.quantity_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient quarantined stock in '${from_bucket}' for SKU '${rma.sku_id}'`,
    );
  }

  if (disposition === "RESTOCK") {
    if (isFrozen(rma.dc_id, rma.sku_id)) {
      fail(
        "SKU_FROZEN",
        `SKU '${rma.sku_id}' is frozen at DC '${rma.dc_id}'`,
      );
    }
    const to_bucket = dcAvailableBucket(rma.dc_id);
    const movement_id = generateMovementId(`RMA_RESTOCK:${rma_id}`);
    recordMovement(
      movement_id,
      from_bucket,
      to_bucket,
      rma.sku_id,
      rma.quantity_each,
    );
    rma.status = "RESTOCKED";
  } else {
    const sku = requireSku(rma.sku_id);
    const to_bucket = vendorCreditBucket(sku.supplier_id);
    const movement_id = generateMovementId(`RMA_VENDOR_RETURN:${rma_id}`);
    recordMovement(
      movement_id,
      from_bucket,
      to_bucket,
      rma.sku_id,
      rma.quantity_each,
    );
    rma.status = "RETURNED_TO_VENDOR";
  }

  const rmaSku = requireSku(rma.sku_id);
  // RMAs are refunded against the SKU's default supplier bucket.
  refundSupplierCredit(rma.store_id, rmaSku.supplier_id, rma.total_credit);
  const store_credit_used = totalSupplierCreditUsedForStore(rma.store_id);
  emitEvent(
    "RMA_DISPOSED",
    rma.rma_id,
    rma.store_id,
    rma.dc_id,
    rma.sku_id,
    rma.quantity_each,
    rma.total_credit,
  );

  return { ...cloneRma(rma), store_credit_used };
}

// ---------------------------------------------------------------------------
// Part 6 (Task 03): Inter-DC stock transfers
// ---------------------------------------------------------------------------

export function initiateDcTransfer(req: Record<string, unknown>): DcTransfer {
  const transfer_id = requireNonEmptyString(req, "transfer_id");
  const from_dc_id = requireNonEmptyString(req, "from_dc_id");
  const to_dc_id = requireNonEmptyString(req, "to_dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");

  if (dcTransfers.has(transfer_id)) {
    fail("DUPLICATE_ID", `Transfer '${transfer_id}' already exists`);
  }
  if (from_dc_id === to_dc_id) {
    fail("VALIDATION_ERROR", "from_dc_id and to_dc_id must be distinct");
  }
  requireDc(from_dc_id);
  requireDc(to_dc_id);
  const sku = requireSku(sku_id);
  const quantity_each = toEach(quantity, unit, sku);

  const fromFrozen = isFrozen(from_dc_id, sku_id);
  const toFrozen = isFrozen(to_dc_id, sku_id);
  if (fromFrozen || toFrozen) {
    const frozenDc = fromFrozen ? from_dc_id : to_dc_id;
    fail("SKU_FROZEN", `SKU '${sku_id}' is frozen at DC '${frozenDc}'`);
  }

  const fromBucket = dcAvailableBucket(from_dc_id);
  if (getBalance(fromBucket, sku_id) < quantity_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient available stock in '${fromBucket}' for SKU '${sku_id}'`,
    );
  }

  const movement_id = generateMovementId(`DC_TRANSFER_INIT:${transfer_id}`);
  recordMovement(
    movement_id,
    fromBucket,
    IN_TRANSIT_INTER_DC_BUCKET,
    sku_id,
    quantity_each,
  );

  const transfer: DcTransfer = {
    transfer_id,
    from_dc_id,
    to_dc_id,
    sku_id,
    quantity_each,
    status: "IN_TRANSIT",
  };
  dcTransfers.set(transfer_id, transfer);
  return { ...transfer };
}

export function completeDcTransfer(req: Record<string, unknown>): DcTransfer {
  const transfer_id = requireNonEmptyString(req, "transfer_id");
  const transfer = dcTransfers.get(transfer_id);
  if (!transfer) {
    fail("NOT_FOUND", `Transfer '${transfer_id}' not found`);
  }
  if (transfer.status !== "IN_TRANSIT") {
    fail(
      "INVALID_STATE",
      `Transfer '${transfer_id}' is in status '${transfer.status}', expected 'IN_TRANSIT'`,
    );
  }
  if (isFrozen(transfer.to_dc_id, transfer.sku_id)) {
    fail(
      "SKU_FROZEN",
      `SKU '${transfer.sku_id}' is frozen at DC '${transfer.to_dc_id}'`,
    );
  }

  const toBucket = dcAvailableBucket(transfer.to_dc_id);
  const movement_id = generateMovementId(
    `DC_TRANSFER_COMPLETE:${transfer_id}`,
  );
  recordMovement(
    movement_id,
    IN_TRANSIT_INTER_DC_BUCKET,
    toBucket,
    transfer.sku_id,
    transfer.quantity_each,
  );
  transfer.status = "COMPLETED";
  return { ...transfer };
}

export function getTransfer(req: Record<string, unknown>): DcTransfer {
  const transfer_id = requireNonEmptyString(req, "transfer_id");
  const transfer = dcTransfers.get(transfer_id);
  if (!transfer) {
    fail("NOT_FOUND", `Transfer '${transfer_id}' not found`);
  }
  return { ...transfer };
}

// ---------------------------------------------------------------------------
// Part 7 (Task 03): Priority fair-share allocation
// ---------------------------------------------------------------------------

export function allocateFairShare(
  req: Record<string, unknown>,
): FairShareAllocation {
  const allocation_id = requireNonEmptyString(req, "allocation_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");

  if (allocations.has(allocation_id)) {
    fail("DUPLICATE_ID", `Allocation '${allocation_id}' already exists`);
  }
  requireDc(dc_id);
  const sku = requireSku(sku_id);
  if (isFrozen(dc_id, sku_id)) {
    fail("SKU_FROZEN", `SKU '${sku_id}' is frozen at DC '${dc_id}'`);
  }

  const ttl_days = parseOptionalTtlDays(req);
  const expiresAt = expiresAtForTtlDays(ttl_days);

  const rawRequests = req.requests;
  if (!Array.isArray(rawRequests) || rawRequests.length === 0) {
    fail("VALIDATION_ERROR", "requests must be a non-empty array");
  }

  const pending: PendingAllocationRequest[] = [];
  const seenStores = new Set<string>();
  for (let i = 0; i < rawRequests.length; i += 1) {
    const entry = asRecord(rawRequests[i], `requests[${i}]`);
    const store_id = requireNonEmptyString(entry, "store_id");
    const quantity = requirePositiveInt(entry, "quantity");
    const unit = requireUnit(entry, "unit");
    if (seenStores.has(store_id)) {
      fail(
        "VALIDATION_ERROR",
        `requests contains duplicate store '${store_id}'`,
      );
    }
    seenStores.add(store_id);
    const store = requireStore(store_id);
    const weight = TIER_WEIGHTS[store.tier] ?? 1;
    pending.push({
      store_id,
      tier: store.tier,
      weight,
      requested_each: toEach(quantity, unit, sku),
    });
  }

  const mult = orderMultipleFor(sku_id);
  for (const p of pending) {
    if (p.requested_each % mult !== 0) {
      fail(
        "VALIDATION_ERROR",
        `Requested quantity ${p.requested_each} for SKU '${sku_id}' is not a multiple of order_multiple_each ${mult}`,
      );
    }
  }

  const availBucket = dcAvailableBucket(dc_id);
  const resBucket = dcReservedBucket(dc_id);
  const available = Math.max(0, getBalance(availBucket, sku_id));
  const poolUnits = Math.floor(available / mult);
  const reqUnits: number[] = pending.map((p) => p.requested_each / mult);
  const allocatedUnits: number[] = pending.map(() => 0);

  let totalRequestedUnits = 0;
  for (const units of reqUnits) {
    totalRequestedUnits += units;
  }

  if (totalRequestedUnits <= poolUnits) {
    for (let i = 0; i < pending.length; i += 1) {
      allocatedUnits[i] = reqUnits[i];
    }
  } else {
    let remainingPool = poolUnits;

    // Iterative weighted floor allocation in whole order multiples.
    while (remainingPool > 0) {
      const activeIdx: number[] = [];
      let activeWeightSum = 0;
      for (let i = 0; i < pending.length; i += 1) {
        if (reqUnits[i] - allocatedUnits[i] > 0) {
          activeIdx.push(i);
          activeWeightSum += pending[i].weight;
        }
      }
      if (activeIdx.length === 0 || activeWeightSum === 0) {
        break;
      }

      const shares = new Map<number, number>();
      let roundTotal = 0;
      for (const i of activeIdx) {
        const need = reqUnits[i] - allocatedUnits[i];
        const rawShare = Math.floor(
          (remainingPool * pending[i].weight) / activeWeightSum,
        );
        const share = Math.min(rawShare, need, remainingPool - roundTotal);
        if (share > 0) {
          shares.set(i, share);
          roundTotal += share;
        }
      }
      if (roundTotal === 0) {
        break;
      }
      for (const [i, share] of shares) {
        allocatedUnits[i] += share;
      }
      remainingPool -= roundTotal;
    }

    // Leftover single units go to unsatisfied stores by
    // (-tier_weight, store_id) priority.
    if (remainingPool > 0) {
      const priorityOrder = pending
        .map((_p, i) => i)
        .filter((i) => reqUnits[i] - allocatedUnits[i] > 0)
        .sort((a, b) => {
          const wa = pending[a].weight;
          const wb = pending[b].weight;
          if (wa !== wb) {
            return wb - wa;
          }
          const sa = pending[a].store_id;
          const sb = pending[b].store_id;
          return sa < sb ? -1 : sa > sb ? 1 : 0;
        });
      while (remainingPool > 0) {
        let progressed = false;
        for (const i of priorityOrder) {
          if (remainingPool <= 0) {
            break;
          }
          if (reqUnits[i] - allocatedUnits[i] <= 0) {
            continue;
          }
          allocatedUnits[i] += 1;
          remainingPool -= 1;
          progressed = true;
        }
        if (!progressed) {
          break;
        }
      }
    }
  }

  const allocated: number[] = allocatedUnits.map((units) => units * mult);

  const allocationEntries: FairShareAllocationEntry[] = [];
  let totalAllocated = 0;
  for (let i = 0; i < pending.length; i += 1) {
    const granted = allocated[i];
    allocationEntries.push({
      store_id: pending[i].store_id,
      tier: pending[i].tier,
      requested_each: pending[i].requested_each,
      allocated_each: granted,
    });
    if (granted > 0) {
      const movement_id = generateMovementId(`ALLOCATE:${allocation_id}:${i}`);
      recordMovement(movement_id, availBucket, resBucket, sku_id, granted);
      totalAllocated += granted;
    }
  }

  const record: FairShareAllocation = {
    allocation_id,
    dc_id,
    sku_id,
    total_allocated_each: totalAllocated,
    allocations: allocationEntries,
  };
  allocations.set(allocation_id, record);
  allocationStatus.set(allocation_id, "ACTIVE");
  if (expiresAt !== null) {
    allocationExpiresAt.set(allocation_id, expiresAt);
  }
  return {
    allocation_id: record.allocation_id,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    total_allocated_each: record.total_allocated_each,
    allocations: record.allocations.map((a) => ({ ...a })),
  };
}

// ---------------------------------------------------------------------------
// Part 8 (Task 04): Batch & FEFO lot management
// ---------------------------------------------------------------------------

function compareLotByExpiryThenId(a: Lot, b: Lot): number {
  if (a.expiry_date !== b.expiry_date) {
    return a.expiry_date < b.expiry_date ? -1 : 1;
  }
  if (a.lot_id !== b.lot_id) {
    return a.lot_id < b.lot_id ? -1 : 1;
  }
  return 0;
}

function compareByLotId(a: Lot, b: Lot): number {
  if (a.lot_id !== b.lot_id) {
    return a.lot_id < b.lot_id ? -1 : 1;
  }
  return 0;
}

export function receiveLot(req: Record<string, unknown>): {
  lot_id: string;
  dc_id: string;
  sku_id: string;
  expiry_date: string;
  available_each: number;
  reserved_each: number;
  expired_each: number;
} {
  const lot_id = requireNonEmptyString(req, "lot_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  const expiry_date = requireIsoDate(req, "expiry_date");

  if (lots.has(lot_id)) {
    fail("DUPLICATE_ID", `Lot '${lot_id}' already exists`);
  }
  requireDc(dc_id);
  const sku = requireSku(sku_id);
  if (isFrozen(dc_id, sku_id)) {
    fail("SKU_FROZEN", `SKU '${sku_id}' is frozen at DC '${dc_id}'`);
  }
  const supplier_id = optionalSupplierId(req, "supplier_id");
  const pack = resolvePack(sku, supplier_id);

  const quantity_each = toEachWithPack(quantity, unit, pack);
  const movement_id = generateMovementId(`LOT_RECEIVE:${lot_id}`);
  recordMovement(
    movement_id,
    "EXTERNAL_VENDOR",
    dcAvailableBucket(dc_id),
    sku_id,
    quantity_each,
  );

  const lot: Lot = {
    lot_id,
    dc_id,
    sku_id,
    expiry_date,
    available_each: quantity_each,
    reserved_each: 0,
    expired_each: 0,
  };
  lots.set(lot_id, lot);

  return {
    lot_id: lot.lot_id,
    dc_id: lot.dc_id,
    sku_id: lot.sku_id,
    expiry_date: lot.expiry_date,
    available_each: lot.available_each,
    reserved_each: lot.reserved_each,
    expired_each: lot.expired_each,
  };
}

export function reserveFefoPo(req: Record<string, unknown>): {
  po_id: string;
  store_id: string;
  dc_id: string;
  sku_id: string;
  status: string;
  total_cost: number;
  quantity_each: number;
  lot_allocations: { lot_id: string; expiry_date: string; quantity_each: number }[];
} {
  const po_id = requireNonEmptyString(req, "po_id");
  const store_id = requireNonEmptyString(req, "store_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  const unit_price = requireStrictInt(req, "unit_price");
  if (unit_price < 0) {
    fail("VALIDATION_ERROR", "unit_price must be >= 0");
  }
  const as_of_date = resolveAsOfDateWithClock(req);
  const ttl_days = parseOptionalTtlDays(req);
  const expiresAt = expiresAtForTtlDays(ttl_days);

  if (purchaseOrders.has(po_id)) {
    fail("DUPLICATE_ID", `PO '${po_id}' already exists`);
  }
  requireStore(store_id);
  requireDc(dc_id);
  const sku = requireSku(sku_id);
  if (isFrozen(dc_id, sku_id)) {
    fail("SKU_FROZEN", `SKU '${sku_id}' is frozen at DC '${dc_id}'`);
  }

  const quantity_each = toEach(quantity, unit, sku);
  const mult = orderMultipleFor(sku_id);
  if (quantity_each % mult !== 0) {
    fail(
      "VALIDATION_ERROR",
      `Quantity ${quantity_each} for SKU '${sku_id}' is not a multiple of order_multiple_each ${mult}`,
    );
  }
  const total_cost = quantity_each * unit_price;

  const fefoSupplierCosts = new Map<string, number>([
    [sku.supplier_id, total_cost],
  ]);
  assertCreditHeadroom(store_id, fefoSupplierCosts);

  const eligible = [...lots.values()]
    .filter(
      (lot) =>
        lot.dc_id === dc_id &&
        lot.sku_id === sku_id &&
        lot.available_each > 0 &&
        lot.expiry_date > as_of_date,
    )
    .sort(compareLotByExpiryThenId);

  let eligibleTotal = 0;
  for (const lot of eligible) {
    eligibleTotal += lot.available_each;
  }
  if (eligibleTotal < quantity_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient eligible lot stock at DC '${dc_id}' for SKU '${sku_id}'`,
    );
  }

  // Plan the allocation first so the operation is atomic.
  const planned: { lot: Lot; quantity_each: number }[] = [];
  let remaining = quantity_each;
  for (const lot of eligible) {
    if (remaining <= 0) {
      break;
    }
    const take = Math.min(lot.available_each, remaining);
    if (take > 0) {
      planned.push({ lot, quantity_each: take });
      remaining -= take;
    }
  }

  const availBucket = dcAvailableBucket(dc_id);
  const resBucket = dcReservedBucket(dc_id);
  for (let i = 0; i < planned.length; i += 1) {
    const entry = planned[i];
    entry.lot.available_each -= entry.quantity_each;
    entry.lot.reserved_each += entry.quantity_each;
    const movement_id = generateMovementId(`FEFO_RESERVE:${po_id}:${i}`);
    recordMovement(
      movement_id,
      availBucket,
      resBucket,
      sku_id,
      entry.quantity_each,
    );
  }

  chargePoCredit(store_id, po_id, fefoSupplierCosts);
  setPoLineSupplierQuantities(po_id, [
    { sku_id, supplier_id: sku.supplier_id, quantity_each },
  ]);

  const po: StorePo = {
    po_id,
    store_id,
    dc_id,
    status: "RESERVED",
    total_cost,
    lines: [{ sku_id, quantity_each }],
  };
  purchaseOrders.set(po_id, po);
  poUnitPrice.set(po_id, unit_price);
  poLotAllocations.set(
    po_id,
    planned.map((entry) => ({
      lot_id: entry.lot.lot_id,
      quantity_each: entry.quantity_each,
    })),
  );
  if (expiresAt !== null) {
    poExpiresAt.set(po_id, expiresAt);
  }
  emitEvent(
    "PO_RESERVED",
    po_id,
    store_id,
    dc_id,
    sku_id,
    quantity_each,
    total_cost,
  );

  return {
    po_id,
    store_id,
    dc_id,
    sku_id,
    status: "RESERVED",
    total_cost,
    quantity_each,
    lot_allocations: planned.map((entry) => ({
      lot_id: entry.lot.lot_id,
      expiry_date: entry.lot.expiry_date,
      quantity_each: entry.quantity_each,
    })),
  };
}

export function quarantineExpiredLots(req: Record<string, unknown>): {
  dc_id: string;
  sku_id: string;
  as_of_date: string;
  quarantined_each: number;
  lots: { lot_id: string; quarantined_each: number }[];
} {
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const as_of_date = resolveAsOfDateWithClock(req);

  requireDc(dc_id);
  requireSku(sku_id);

  const expired = [...lots.values()]
    .filter(
      (lot) =>
        lot.dc_id === dc_id &&
        lot.sku_id === sku_id &&
        lot.expiry_date <= as_of_date &&
        lot.available_each > 0,
    )
    .sort(compareByLotId);

  const availBucket = dcAvailableBucket(dc_id);
  let quarantined_each = 0;
  const entries: { lot_id: string; quarantined_each: number }[] = [];
  for (const lot of expired) {
    const moved = lot.available_each;
    const movement_id = generateMovementId(`QUARANTINE:${lot.lot_id}`);
    recordMovement(movement_id, availBucket, LOSS_EXPIRED_BUCKET, sku_id, moved);
    lot.available_each = 0;
    lot.expired_each += moved;
    quarantined_each += moved;
    entries.push({ lot_id: lot.lot_id, quarantined_each: moved });
  }

  return {
    dc_id,
    sku_id,
    as_of_date,
    quarantined_each,
    lots: entries,
  };
}

// ---------------------------------------------------------------------------
// Part 9 (Task 04): Cross-echelon Available-to-Promise (ATP) query
// ---------------------------------------------------------------------------

export function getAtp(req: Record<string, unknown>): {
  dc_id: string;
  sku_id: string;
  available_each: number;
  reserved_each: number;
  inbound_po_each: number;
  in_transit_in_each: number;
  backordered_each: number;
  net_atp_each: number;
  lots: { lot_id: string; expiry_date: string; available_each: number }[];
} {
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  let as_of_date = requireOptionalIsoDate(req, "as_of_date");
  if (as_of_date === null && clockState.now !== null) {
    as_of_date = clockState.now;
  }

  requireDc(dc_id);
  requireSku(sku_id);

  const lotsHere = [...lots.values()].filter(
    (lot) => lot.dc_id === dc_id && lot.sku_id === sku_id,
  );

  let expiredAvailable = 0;
  if (as_of_date !== null) {
    for (const lot of lotsHere) {
      if (lot.expiry_date <= as_of_date && lot.available_each > 0) {
        expiredAvailable += lot.available_each;
      }
    }
  }

  const available_each =
    getBalance(dcAvailableBucket(dc_id), sku_id) - expiredAvailable;
  const reserved_each = getBalance(dcReservedBucket(dc_id), sku_id);

  let inbound_po_each = 0;
  for (const spo of supplierPos.values()) {
    if (spo.dc_id !== dc_id || spo.sku_id !== sku_id) {
      continue;
    }
    if (
      spo.status === "CREATED" ||
      spo.status === "ACKNOWLEDGED" ||
      spo.status === "PARTIALLY_RECEIVED"
    ) {
      inbound_po_each += spo.ordered_each - spo.received_each;
    }
  }

  let in_transit_in_each = 0;
  for (const transfer of dcTransfers.values()) {
    if (
      transfer.to_dc_id === dc_id &&
      transfer.sku_id === sku_id &&
      transfer.status === "IN_TRANSIT"
    ) {
      in_transit_in_each += transfer.quantity_each;
    }
  }

  let backordered_each = 0;
  for (const po of purchaseOrders.values()) {
    if (po.dc_id !== dc_id || po.status !== "BACKORDERED") {
      continue;
    }
    for (const line of po.lines) {
      if (line.sku_id === sku_id) {
        backordered_each += line.quantity_each;
      }
    }
  }

  const net_atp_each =
    available_each + inbound_po_each + in_transit_in_each - backordered_each;

  const lotViews = lotsHere
    .filter(
      (lot) =>
        lot.available_each > 0 &&
        (as_of_date === null || lot.expiry_date > as_of_date),
    )
    .sort(compareLotByExpiryThenId)
    .map((lot) => ({
      lot_id: lot.lot_id,
      expiry_date: lot.expiry_date,
      available_each: lot.available_each,
    }));

  return {
    dc_id,
    sku_id,
    available_each,
    reserved_each,
    inbound_po_each,
    in_transit_in_each,
    backordered_each,
    net_atp_each,
    lots: lotViews,
  };
}

// ---------------------------------------------------------------------------
// Task 07: cross-dock Available-to-Promise view
// ---------------------------------------------------------------------------

export function getCrossDockAtp(req: Record<string, unknown>): {
  dc_id: string;
  sku_id: string;
  as_of_date: string;
  available_each: number;
  staged_each: number;
  inbound_dock_each: number;
  net_atp_each: number;
} {
  const dc_id = requireNonEmptyString(req, "dc_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const as_of_date = resolveAsOfDateWithClock(req);

  requireDc(dc_id);
  requireSku(sku_id);

  const lotsHere = [...lots.values()].filter(
    (lot) => lot.dc_id === dc_id && lot.sku_id === sku_id,
  );

  let expiredAvailable = 0;
  for (const lot of lotsHere) {
    if (lot.expiry_date <= as_of_date && lot.available_each > 0) {
      expiredAvailable += lot.available_each;
    }
  }

  const available_each =
    getBalance(dcAvailableBucket(dc_id), sku_id) - expiredAvailable;
  const staged_each = getBalance(dcOutboundStagingBucket(dc_id), sku_id);
  const inbound_dock_each = getBalance(dcInboundDockBucket(dc_id), sku_id);

  let inbound_po_each = 0;
  for (const spo of supplierPos.values()) {
    if (spo.dc_id !== dc_id || spo.sku_id !== sku_id) {
      continue;
    }
    if (
      spo.status === "CREATED" ||
      spo.status === "ACKNOWLEDGED" ||
      spo.status === "PARTIALLY_RECEIVED"
    ) {
      inbound_po_each += spo.ordered_each - spo.received_each;
    }
  }

  let in_transit_in_each = 0;
  for (const transfer of dcTransfers.values()) {
    if (
      transfer.to_dc_id === dc_id &&
      transfer.sku_id === sku_id &&
      transfer.status === "IN_TRANSIT"
    ) {
      in_transit_in_each += transfer.quantity_each;
    }
  }

  let backordered_each = 0;
  for (const po of purchaseOrders.values()) {
    if (po.dc_id !== dc_id || po.status !== "BACKORDERED") {
      continue;
    }
    for (const line of po.lines) {
      if (line.sku_id === sku_id) {
        backordered_each += line.quantity_each;
      }
    }
  }

  const net_atp_each =
    available_each + inbound_po_each + in_transit_in_each - backordered_each;

  return {
    dc_id,
    sku_id,
    as_of_date,
    available_each,
    staged_each,
    inbound_dock_each,
    net_atp_each,
  };
}

// ---------------------------------------------------------------------------
// Task 08 Part 2: deterministic business clock & reservation TTL expiry
// ---------------------------------------------------------------------------

export function getClock(): { now: string | null } {
  return { now: clockState.now };
}

export function setClock(req: Record<string, unknown>): { now: string } {
  const now = requireIsoDate(req, "now");
  if (clockState.now !== null && now < clockState.now) {
    fail(
      "VALIDATION_ERROR",
      `Clock cannot move backwards from '${clockState.now}' to '${now}'`,
    );
  }
  clockState.now = now;
  return { now };
}

interface ExpiryCandidate {
  kind: "po" | "allocation";
  id: string;
  expires_at: string;
}

export function advanceClock(req: Record<string, unknown>): {
  now: string;
  expired_ids: string[];
  released_each: number;
  refunded_credit: number;
} {
  const to = requireIsoDate(req, "to");
  if (clockState.now === null) {
    fail("INVALID_STATE", "Business clock is not set");
  }
  if (to < clockState.now) {
    fail(
      "VALIDATION_ERROR",
      `Clock cannot move backwards from '${clockState.now}' to '${to}'`,
    );
  }
  clockState.now = to;

  const candidates: ExpiryCandidate[] = [];
  for (const [po_id, po] of purchaseOrders) {
    if (po.status !== "RESERVED") {
      continue;
    }
    const expires_at = poExpiresAt.get(po_id);
    if (expires_at === undefined || expires_at > to) {
      continue;
    }
    candidates.push({ kind: "po", id: po_id, expires_at });
  }
  for (const [allocation_id] of allocations) {
    const status = allocationStatus.get(allocation_id) ?? "ACTIVE";
    if (status !== "ACTIVE") {
      continue;
    }
    const expires_at = allocationExpiresAt.get(allocation_id);
    if (expires_at === undefined || expires_at > to) {
      continue;
    }
    candidates.push({ kind: "allocation", id: allocation_id, expires_at });
  }
  candidates.sort((a, b) => {
    if (a.expires_at !== b.expires_at) {
      return a.expires_at < b.expires_at ? -1 : 1;
    }
    if (a.id !== b.id) {
      return a.id < b.id ? -1 : 1;
    }
    if (a.kind !== b.kind) {
      return a.kind < b.kind ? -1 : 1;
    }
    return 0;
  });

  const expired_ids: string[] = [];
  let released_each = 0;
  let refunded_credit = 0;

  for (const candidate of candidates) {
    if (candidate.kind === "po") {
      const po = purchaseOrders.get(candidate.id);
      if (!po || po.status !== "RESERVED") {
        continue;
      }
      const po_released = releasePoLines(
        po,
        dcReservedBucket(po.dc_id),
        "PO_EXPIRE",
      );
      released_each += po_released;
      restorePoLotAllocations(po.po_id);
      const po_refunded = refundPoCharges(po);
      refunded_credit += po_refunded;
      po.status = "EXPIRED";
      expired_ids.push(po.po_id);
      emitEvent(
        "PO_EXPIRED",
        po.po_id,
        po.store_id,
        po.dc_id,
        singleSkuId(po.lines),
        po_released,
        po_refunded,
      );

      const parentId = poParent.get(po.po_id);
      if (parentId !== undefined) {
        const root = purchaseOrders.get(parentId);
        if (
          root &&
          (root.status === "SPLIT" || root.status === "PARTIALLY_CANCELLED")
        ) {
          const childIds = root.children ?? [];
          let allExpired = true;
          let allCancelled = true;
          for (const childId of childIds) {
            const child = purchaseOrders.get(childId);
            const childStatus = child ? child.status : "";
            if (childStatus !== "EXPIRED") {
              allExpired = false;
            }
            if (childStatus !== "CANCELLED") {
              allCancelled = false;
            }
          }
          root.status = allExpired
            ? "EXPIRED"
            : allCancelled
              ? "CANCELLED"
              : "PARTIALLY_CANCELLED";
        }
      }
    } else {
      const record = allocations.get(candidate.id);
      if (!record) {
        continue;
      }
      const status = allocationStatus.get(candidate.id) ?? "ACTIVE";
      if (status !== "ACTIVE") {
        continue;
      }
      const from_bucket = dcReservedBucket(record.dc_id);
      const to_bucket = dcAvailableBucket(record.dc_id);
      for (let i = 0; i < record.allocations.length; i += 1) {
        const entry = record.allocations[i];
        if (entry.allocated_each <= 0) {
          continue;
        }
        const movement_id = generateMovementId(
          `ALLOC_EXPIRE:${candidate.id}:${i}`,
        );
        recordMovement(
          movement_id,
          from_bucket,
          to_bucket,
          record.sku_id,
          entry.allocated_each,
        );
        released_each += entry.allocated_each;
      }
      allocationStatus.set(candidate.id, "EXPIRED");
      expired_ids.push(candidate.id);
    }
  }

  return { now: to, expired_ids, released_each, refunded_credit };
}
