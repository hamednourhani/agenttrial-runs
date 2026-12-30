/**
 * Vendor-managed inventory (VMI): per-(supplier, store, sku) replenishment
 * configs, store consumption reporting and consumption-capped replenishment.
 *
 * `vmi_replenish` caps the replenished quantity at the store's trailing 7-day
 * consumption scaled by the configured `cover_days`
 * (`max_replenish_each = (trailing_7d_each * cover_days) // 7`) and then
 * reserves DC stock and charges store credit exactly like `submit_po`.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, PoRecord, VmiConfig } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { availableBucket, reservedBucket } from "./buckets.ts";
import { addCalendarDays, resolveRequiredAsOfDate } from "./clock.ts";
import { assertCreditHeadroom, chargeCredit, recordPoCharge } from "./credit.ts";
import { readIsoDate } from "./dates.ts";
import { isLocationFrozen } from "./freeze.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { orderMultipleFor, requireExactMultiple } from "./order_rules.ts";
import { requireDc, requireSku, requireStore } from "./registry.ts";
import { appendOutboxEvent } from "./outbox.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { resolveSupplierPack } from "./vendor_packs.ts";

function vmiConfigKey(supplierId: string, storeId: string, skuId: string): string {
  return JSON.stringify([supplierId, storeId, skuId]);
}

function consumptionKey(storeId: string, skuId: string): string {
  return JSON.stringify([storeId, skuId]);
}

/** Sums reported consumption for `(store, sku)` over `[asOf - 6 days, asOf]`. */
function trailingConsumptionEach(
  state: AppState,
  storeId: string,
  skuId: string,
  asOfDate: string,
): number {
  const byDay = state.storeConsumption.get(consumptionKey(storeId, skuId));
  if (byDay === undefined) {
    return 0;
  }
  const windowStart = addCalendarDays(asOfDate, -6);
  let total = 0;
  for (const [day, quantity] of byDay.entries()) {
    if (day >= windowStart && day <= asOfDate) {
      total = ensureSafeIntegerProduct(total + quantity, "trailing consumption");
    }
  }
  return total;
}

/** `(trailing_7d_each * cover_days) // 7` in exact integer arithmetic. */
function maximumReplenishEach(trailingEach: number, coverDays: number): number {
  const capped = (BigInt(trailingEach) * BigInt(coverDays)) / 7n;
  if (capped > BigInt(Number.MAX_SAFE_INTEGER)) {
    throw validationError("VMI replenishment cap exceeds the supported integer range");
  }
  return Number(capped);
}

/** `set_vmi_config` operation. Replaces any prior config for the triple. */
export function setVmiConfig(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const supplierId = readNonEmptyString(request, "supplier_id");
  const storeId = readNonEmptyString(request, "store_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const coverDays = readStrictInteger(request, "cover_days", 1);
  const unitPrice = readStrictInteger(request, "unit_price", 0);

  const sku = requireSku(state, skuId);
  requireStore(state, storeId);
  const dc = requireDc(state, dcId);
  // The supplier must be the SKU's default supplier or have a vendor pack.
  resolveSupplierPack(state, sku, supplierId);

  const config: VmiConfig = {
    supplier_id: supplierId,
    store_id: storeId,
    sku_id: sku.sku_id,
    dc_id: dc.dc_id,
    cover_days: coverDays,
    unit_price: unitPrice,
  };
  state.vmiConfigs.set(vmiConfigKey(supplierId, storeId, sku.sku_id), config);
  return { ...config };
}

/** `report_store_consumption` operation. Accumulates per (store, sku, day). */
export function reportStoreConsumption(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const storeId = readNonEmptyString(request, "store_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const consumedEach = readStrictInteger(request, "consumed_each", 1);
  const day = readIsoDate(request, "day");

  const store = requireStore(state, storeId);
  const sku = requireSku(state, skuId);

  const key = consumptionKey(store.store_id, sku.sku_id);
  let byDay = state.storeConsumption.get(key);
  if (byDay === undefined) {
    byDay = new Map<string, number>();
    state.storeConsumption.set(key, byDay);
  }
  const total = ensureSafeIntegerProduct(
    (byDay.get(day) ?? 0) + consumedEach,
    "consumed quantity",
  );
  byDay.set(day, total);

  return {
    store_id: store.store_id,
    sku_id: sku.sku_id,
    day,
    total_consumed_day_each: total,
  };
}

/** `vmi_replenish` operation: consumption-capped store replenishment PO. */
export function vmiReplenish(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const poId = readNonEmptyString(request, "po_id");
  const supplierId = readNonEmptyString(request, "supplier_id");
  const storeId = readNonEmptyString(request, "store_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);
  const asOfDate = resolveRequiredAsOfDate(state, request);

  const config = state.vmiConfigs.get(vmiConfigKey(supplierId, storeId, skuId));
  if (config === undefined) {
    throw new DomainError(
      ERROR_CODES.notFound,
      `No VMI config exists for supplier '${supplierId}', store '${storeId}', SKU '${skuId}'`,
    );
  }
  if (state.pos.has(poId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Purchase order '${poId}' already exists`);
  }
  const store = requireStore(state, storeId);
  const sku = requireSku(state, skuId);
  requireDc(state, config.dc_id);
  const pack = resolveSupplierPack(state, sku, supplierId);
  const quantityEach = convertToEach(pack, quantity, unit);

  const trailingEach = trailingConsumptionEach(state, store.store_id, sku.sku_id, asOfDate);
  const maxReplenishEach = maximumReplenishEach(trailingEach, config.cover_days);
  if (quantityEach > maxReplenishEach) {
    throw validationError(
      `VMI quantity ${quantityEach} each exceeds the trailing 7-day replenishment cap ${maxReplenishEach} each`,
    );
  }
  requireExactMultiple(
    quantityEach,
    orderMultipleFor(state, sku.sku_id),
    `VMI quantity for SKU '${sku.sku_id}'`,
  );
  if (isLocationFrozen(state, config.dc_id, sku.sku_id)) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `SKU '${sku.sku_id}' at DC '${config.dc_id}' is frozen pending reconciliation`,
    );
  }
  const available = availableBucket(config.dc_id);
  const onHand = getBucketBalance(state, available, sku.sku_id);
  if (onHand < quantityEach) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${available}' holds ${onHand} each of SKU '${sku.sku_id}', need ${quantityEach}`,
    );
  }
  const totalCost = ensureSafeIntegerProduct(quantityEach * config.unit_price, "total cost");
  assertCreditHeadroom(state, store.store_id, supplierId, totalCost);

  // Commit: reserve DC stock, charge store credit and record the PO.
  const movementId = generateMovementId(state, `PO:${poId}:1`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: available,
    to_bucket: reservedBucket(config.dc_id),
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  });
  chargeCredit(state, store.store_id, supplierId, totalCost);
  const po: PoRecord = {
    po_id: poId,
    store_id: store.store_id,
    dc_id: config.dc_id,
    status: "RESERVED",
    total_cost: totalCost,
    unit_price: config.unit_price,
    lines: [{ sku_id: sku.sku_id, quantity_each: quantityEach }],
    supplier_lines: [{ supplier_id: supplierId, sku_id: sku.sku_id, quantity_each: quantityEach }],
  };
  recordPoCharge(po, supplierId, totalCost);
  state.pos.set(poId, po);
  appendOutboxEvent(state, {
    event_type: "PO_RESERVED",
    entity_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
    amount: totalCost,
  });

  return {
    po_id: po.po_id,
    supplier_id: supplierId,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
    total_cost: totalCost,
    max_replenish_each: maxReplenishEach,
    status: po.status,
  };
}
