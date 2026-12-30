// Task 09 Part 2: Vendor-Managed Inventory (VMI) configuration, store
// consumption reporting, and consumption-capped replenishment.

import {
  addDaysIso,
  chargeSupplierCredit,
  clockState,
  consumptionKey,
  dcAvailableBucket,
  dcReservedBucket,
  effectiveCreditLimit,
  fail,
  generateMovementId,
  getBalance,
  getSupplierCreditUsed,
  isFrozen,
  orderMultipleFor,
  purchaseOrders,
  poUnitPrice,
  recordMovement,
  recordPoCharge,
  setPoLineSupplierQuantities,
  requireDc,
  requireIsoDate,
  requireNonEmptyString,
  requireOptionalIsoDate,
  requirePositiveInt,
  requireSku,
  requireStore,
  requireStrictInt,
  requireSupplier,
  requireUnit,
  resolvePack,
  storeConsumption,
  toEachWithPack,
  vendorPackKey,
  vendorPacks,
  vmiConfigKey,
  vmiConfigs,
} from "./core.ts";
import { emitEvent } from "./outbox.ts";
import type { StorePo, VmiConfig } from "./core.ts";

// ---------------------------------------------------------------------------
// set_vmi_config
// ---------------------------------------------------------------------------

export function setVmiConfig(req: Record<string, unknown>): VmiConfig {
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const store_id = requireNonEmptyString(req, "store_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const dc_id = requireNonEmptyString(req, "dc_id");
  const cover_days = requireStrictInt(req, "cover_days");
  const unit_price = requireStrictInt(req, "unit_price");

  if (cover_days < 1) {
    fail("VALIDATION_ERROR", "cover_days must be >= 1");
  }
  if (unit_price < 0) {
    fail("VALIDATION_ERROR", "unit_price must be >= 0");
  }

  const sku = requireSku(sku_id);
  requireSupplier(supplier_id);
  requireStore(store_id);
  requireDc(dc_id);

  if (
    sku.supplier_id !== supplier_id &&
    !vendorPacks.has(vendorPackKey(sku_id, supplier_id))
  ) {
    fail(
      "VALIDATION_ERROR",
      `SKU '${sku_id}' is not supplied by supplier '${supplier_id}'`,
    );
  }

  const config: VmiConfig = {
    supplier_id,
    store_id,
    sku_id,
    dc_id,
    cover_days,
    unit_price,
  };
  vmiConfigs.set(vmiConfigKey(supplier_id, store_id, sku_id), config);
  return {
    supplier_id: config.supplier_id,
    store_id: config.store_id,
    sku_id: config.sku_id,
    dc_id: config.dc_id,
    cover_days: config.cover_days,
    unit_price: config.unit_price,
  };
}

// ---------------------------------------------------------------------------
// report_store_consumption
// ---------------------------------------------------------------------------

export function reportStoreConsumption(req: Record<string, unknown>): {
  store_id: string;
  sku_id: string;
  day: string;
  total_consumed_day_each: number;
} {
  const store_id = requireNonEmptyString(req, "store_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const consumed_each = requirePositiveInt(req, "consumed_each");
  const day = requireIsoDate(req, "day");

  requireStore(store_id);
  requireSku(sku_id);

  const key = consumptionKey(store_id, sku_id, day);
  const total = (storeConsumption.get(key) ?? 0) + consumed_each;
  storeConsumption.set(key, total);

  return {
    store_id,
    sku_id,
    day,
    total_consumed_day_each: total,
  };
}

// ---------------------------------------------------------------------------
// vmi_replenish
// ---------------------------------------------------------------------------

function resolveVmiAsOfDate(req: Record<string, unknown>): string {
  const explicit = requireOptionalIsoDate(req, "as_of_date");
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

export function vmiReplenish(req: Record<string, unknown>): {
  po_id: string;
  supplier_id: string;
  store_id: string;
  dc_id: string;
  sku_id: string;
  quantity_each: number;
  total_cost: number;
  max_replenish_each: number;
  status: "RESERVED";
} {
  const po_id = requireNonEmptyString(req, "po_id");
  const supplier_id = requireNonEmptyString(req, "supplier_id");
  const store_id = requireNonEmptyString(req, "store_id");
  const sku_id = requireNonEmptyString(req, "sku_id");
  const quantity = requirePositiveInt(req, "quantity");
  const unit = requireUnit(req, "unit");
  const as_of_date = resolveVmiAsOfDate(req);

  const config = vmiConfigs.get(vmiConfigKey(supplier_id, store_id, sku_id));
  if (!config) {
    fail(
      "VALIDATION_ERROR",
      `No VMI configuration exists for supplier '${supplier_id}', store '${store_id}', SKU '${sku_id}'`,
    );
  }
  if (purchaseOrders.has(po_id)) {
    fail("DUPLICATE_ID", `PO '${po_id}' already exists`);
  }

  const sku = requireSku(sku_id);
  requireStore(store_id);
  const dc_id = config.dc_id;
  requireDc(dc_id);

  const pack = resolvePack(sku, supplier_id);
  const quantity_each = toEachWithPack(quantity, unit, pack);

  // Trailing 7-day consumption covers [as_of_date - 6 days, as_of_date].
  let trailing_7d_each = 0;
  for (let offset = 0; offset < 7; offset += 1) {
    const day = addDaysIso(as_of_date, -offset);
    trailing_7d_each +=
      storeConsumption.get(consumptionKey(store_id, sku_id, day)) ?? 0;
  }
  const max_replenish_each = Math.floor(
    (trailing_7d_each * config.cover_days) / 7,
  );

  if (quantity_each > max_replenish_each) {
    fail(
      "VMI_CAP_EXCEEDED",
      `Requested quantity ${quantity_each} exceeds the VMI replenishment cap of ${max_replenish_each} each for SKU '${sku_id}' at store '${store_id}'`,
    );
  }

  const mult = orderMultipleFor(sku_id);
  if (quantity_each % mult !== 0) {
    fail(
      "VALIDATION_ERROR",
      `Quantity ${quantity_each} for SKU '${sku_id}' is not a multiple of order_multiple_each ${mult}`,
    );
  }

  if (isFrozen(dc_id, sku_id)) {
    fail("SKU_FROZEN", `SKU '${sku_id}' is frozen at DC '${dc_id}'`);
  }

  const availBucket = dcAvailableBucket(dc_id);
  const resBucket = dcReservedBucket(dc_id);
  if (getBalance(availBucket, sku_id) < quantity_each) {
    fail(
      "INSUFFICIENT_STOCK",
      `Insufficient available stock in '${availBucket}' for SKU '${sku_id}'`,
    );
  }

  const total_cost = quantity_each * config.unit_price;
  const used = getSupplierCreditUsed(store_id, supplier_id);
  if (used + total_cost > effectiveCreditLimit(store_id, supplier_id)) {
    fail(
      "CREDIT_LIMIT_EXCEEDED",
      `Credit limit exceeded for store '${store_id}' with supplier '${supplier_id}'`,
    );
  }

  // All checks passed: perform the state mutation.
  const movement_id = generateMovementId(`VMI_RESERVE:${po_id}:0`);
  recordMovement(movement_id, availBucket, resBucket, sku_id, quantity_each);
  chargeSupplierCredit(store_id, supplier_id, total_cost);
  recordPoCharge(po_id, supplier_id, total_cost);
  setPoLineSupplierQuantities(po_id, [
    { sku_id, supplier_id, quantity_each },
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
  poUnitPrice.set(po_id, config.unit_price);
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
    supplier_id,
    store_id,
    dc_id,
    sku_id,
    quantity_each,
    total_cost,
    max_replenish_each,
    status: "RESERVED",
  };
}
