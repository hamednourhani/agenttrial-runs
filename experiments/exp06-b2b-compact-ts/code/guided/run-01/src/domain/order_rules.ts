/**
 * Per-SKU order rules: order multiples (`order_multiple_each`, default 1) and
 * per-(sku, supplier) minimum order quantities (`moq_each`, default 1).
 *
 * The setters are atomic and preserve settings not mentioned in the request.
 */

import type { AppState } from "../state.ts";
import {
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { requireSku } from "./registry.ts";
import { resolveSupplierPack } from "./vendor_packs.ts";

/** Effective order multiple for a SKU (default 1). */
export function orderMultipleFor(state: AppState, skuId: string): number {
  return state.orderMultiples.get(skuId) ?? 1;
}

/** Configured MOQ for a (sku, supplier) pair, or undefined when unset. */
export function supplierMoqFor(
  state: AppState,
  skuId: string,
  supplierId: string,
): number | undefined {
  return state.supplierMoqs.get(skuId)?.get(supplierId);
}

/** Throws when `value` is not an exact multiple of `multiple`. */
export function requireExactMultiple(
  value: number,
  multiple: number,
  label: string,
): void {
  if (value % multiple !== 0) {
    throw validationError(`${label} (${value}) must be an exact multiple of ${multiple}`);
  }
}

/** `set_sku_order_rules` operation. */
export function setSkuOrderRules(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const skuId = readNonEmptyString(request, "sku_id");

  const hasOrderMultiple = request["order_multiple_each"] !== undefined;
  const hasSupplier = request["supplier_id"] !== undefined;
  const hasMoq = request["moq_each"] !== undefined;

  if (hasSupplier !== hasMoq) {
    throw validationError("'supplier_id' and 'moq_each' must be provided together");
  }
  if (!hasOrderMultiple && !hasSupplier) {
    throw validationError(
      "Provide 'order_multiple_each' and/or both 'supplier_id' and 'moq_each'",
    );
  }

  const sku = requireSku(state, skuId);

  let orderMultiple: number | null = null;
  if (hasOrderMultiple) {
    orderMultiple = readStrictInteger(request, "order_multiple_each", 1);
  }

  let moqSupplierId: string | null = null;
  let moqValue: number | null = null;
  if (hasSupplier) {
    moqSupplierId = readNonEmptyString(request, "supplier_id");
    moqValue = readStrictInteger(request, "moq_each", 1);
    // Validate the supplier is the default supplier or has a vendor pack.
    resolveSupplierPack(state, sku, moqSupplierId);
  }

  // Commit only after every validation succeeded.
  if (orderMultiple !== null) {
    state.orderMultiples.set(sku.sku_id, orderMultiple);
  }
  if (moqSupplierId !== null && moqValue !== null) {
    let bySku = state.supplierMoqs.get(sku.sku_id);
    if (bySku === undefined) {
      bySku = new Map<string, number>();
      state.supplierMoqs.set(sku.sku_id, bySku);
    }
    bySku.set(moqSupplierId, moqValue);
  }

  const moqMap = state.supplierMoqs.get(sku.sku_id);
  const supplierMoqs: Record<string, number> = Object.fromEntries(
    moqMap === undefined ? [] : [...moqMap.entries()],
  );
  return {
    sku_id: sku.sku_id,
    order_multiple_each: orderMultipleFor(state, sku.sku_id),
    supplier_moqs: supplierMoqs,
  };
}
