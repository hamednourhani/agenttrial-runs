/**
 * Per-`(store_id, supplier_id)` store credit policy, accounting and PO charge
 * tracking.
 *
 * Each store starts with its registered `credit_limit` as the default limit for
 * every supplier; `set_supplier_credit` overrides one `(store, supplier)` pair
 * without touching other suppliers' limits or any existing usage. Credit usage
 * is tracked per `(store, supplier)` bucket and every reservation charges (and
 * every refund reverses) the exact bucket(s) that PO lines were priced with.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, PoRecord, SupplierLine } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readNonEmptyString,
  readStrictInteger,
} from "../validation.ts";
import { requireStore, requireSupplier } from "./registry.ts";

/** Effective credit limit: the `(store, supplier)` override, else store default. */
export function creditLimitFor(state: AppState, storeId: string, supplierId: string): number {
  const override = state.supplierCreditLimits.get(storeId)?.get(supplierId);
  if (override !== undefined) {
    return override;
  }
  const store = state.stores.get(storeId);
  return store === undefined ? 0 : store.credit_limit;
}

/** Current credit usage of one `(store, supplier)` bucket. */
export function creditUsedFor(state: AppState, storeId: string, supplierId: string): number {
  return state.supplierCreditUsed.get(storeId)?.get(supplierId) ?? 0;
}

/** Writes one bucket's usage directly (lazily creating the inner map). */
export function setCreditUsedFor(
  state: AppState,
  storeId: string,
  supplierId: string,
  amount: number,
): void {
  let bySupplier = state.supplierCreditUsed.get(storeId);
  if (bySupplier === undefined) {
    bySupplier = new Map<string, number>();
    state.supplierCreditUsed.set(storeId, bySupplier);
  }
  bySupplier.set(supplierId, amount);
}

/** Adds `amount` to one `(store, supplier)` credit bucket. */
export function chargeCredit(
  state: AppState,
  storeId: string,
  supplierId: string,
  amount: number,
): void {
  if (amount <= 0) {
    return;
  }
  const next = ensureSafeIntegerProduct(
    creditUsedFor(state, storeId, supplierId) + amount,
    "store credit",
  );
  setCreditUsedFor(state, storeId, supplierId, next);
}

/**
 * Refunds `amount` from one `(store, supplier)` bucket, floored at zero.
 * Returns the amount actually applied.
 */
export function refundCredit(
  state: AppState,
  storeId: string,
  supplierId: string,
  amount: number,
): number {
  const used = creditUsedFor(state, storeId, supplierId);
  const applied = Math.min(used, Math.max(0, amount));
  setCreditUsedFor(state, storeId, supplierId, used - applied);
  return applied;
}

/** Sum of `credit_used` across every supplier bucket of one store. */
export function totalCreditUsedForStore(state: AppState, storeId: string): number {
  const bySupplier = state.supplierCreditUsed.get(storeId);
  if (bySupplier === undefined) {
    return 0;
  }
  let total = 0;
  for (const used of bySupplier.values()) {
    total = ensureSafeIntegerProduct(total + used, "store credit");
  }
  return total;
}

/** Throws `CREDIT_LIMIT_EXCEEDED` unless one bucket can absorb `cost`. */
export function assertCreditHeadroom(
  state: AppState,
  storeId: string,
  supplierId: string,
  cost: number,
): void {
  const limit = creditLimitFor(state, storeId, supplierId);
  const used = creditUsedFor(state, storeId, supplierId);
  if (used + cost > limit) {
    throw new DomainError(
      ERROR_CODES.creditLimitExceeded,
      `Credit limit exceeded: used ${used} + cost ${cost} > limit ${limit} for supplier '${supplierId}'`,
    );
  }
}

/**
 * Supplier whose credit bucket prices remaining quantity of `skuId` on `po`
 * (the first non-empty supplier breakdown entry, if any).
 */
export function supplierForPoSku(po: PoRecord, skuId: string): string | null {
  for (const entry of po.supplier_lines ?? []) {
    if (entry.sku_id === skuId && entry.quantity_each > 0) {
      return entry.supplier_id;
    }
  }
  return null;
}

/**
 * Splits `takeEach` off one SKU's supplier breakdown (consuming supplier
 * entries in first-seen order), returning the taken and remaining part.
 */
export function splitSupplierLinesFor(
  lines: readonly SupplierLine[] | undefined,
  skuId: string,
  takeEach: number,
): { taken: SupplierLine[]; remaining: SupplierLine[] } {
  const taken: SupplierLine[] = [];
  const remaining: SupplierLine[] = [];
  let left = takeEach;
  for (const entry of lines ?? []) {
    if (entry.sku_id !== skuId) {
      remaining.push(entry);
      continue;
    }
    let quantity = entry.quantity_each;
    if (left > 0) {
      const take = Math.min(quantity, left);
      if (take > 0) {
        taken.push({ supplier_id: entry.supplier_id, sku_id: entry.sku_id, quantity_each: take });
        left -= take;
        quantity -= take;
      }
    }
    if (quantity > 0) {
      remaining.push({
        supplier_id: entry.supplier_id,
        sku_id: entry.sku_id,
        quantity_each: quantity,
      });
    }
  }
  return { taken, remaining };
}

/** Snapshot of a cost-per-supplier map as a PO's durable charge record. */
export function buildSupplierCharges(
  costs: Map<string, number>,
): Map<string, number> | undefined {
  const charges = new Map<string, number>();
  for (const [supplierId, amount] of costs.entries()) {
    if (amount <= 0) {
      continue;
    }
    charges.set(
      supplierId,
      ensureSafeIntegerProduct((charges.get(supplierId) ?? 0) + amount, "supplier charge"),
    );
  }
  return charges.size > 0 ? charges : undefined;
}

/** Adds one supplier charge to a PO's durable charge record. */
export function recordPoCharge(po: PoRecord, supplierId: string, amount: number): void {
  if (amount <= 0) {
    return;
  }
  if (po.supplier_charges === undefined) {
    po.supplier_charges = new Map<string, number>();
  }
  const current = po.supplier_charges.get(supplierId) ?? 0;
  po.supplier_charges.set(
    supplierId,
    ensureSafeIntegerProduct(current + amount, "supplier charge"),
  );
}

/**
 * Refunds every `(store, supplier)` bucket recorded as charged for `po`,
 * floored at zero per bucket. Returns the total actually refunded.
 */
export function refundPoCharges(state: AppState, po: PoRecord): number {
  const charges = po.supplier_charges;
  if (charges === undefined || charges.size === 0) {
    return 0;
  }
  let refunded = 0;
  for (const [supplierId, amount] of charges.entries()) {
    const applied = refundCredit(state, po.store_id, supplierId, amount);
    refunded = ensureSafeIntegerProduct(refunded + applied, "refunded credit");
  }
  charges.clear();
  return refunded;
}

/** `set_supplier_credit` operation: override one `(store, supplier)` limit. */
export function setSupplierCredit(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const storeId = readNonEmptyString(request, "store_id");
  const supplierId = readNonEmptyString(request, "supplier_id");
  const creditLimit = readStrictInteger(request, "credit_limit", 0);
  requireStore(state, storeId);
  requireSupplier(state, supplierId);

  let bySupplier = state.supplierCreditLimits.get(storeId);
  if (bySupplier === undefined) {
    bySupplier = new Map<string, number>();
    state.supplierCreditLimits.set(storeId, bySupplier);
  }
  bySupplier.set(supplierId, creditLimit);
  return { store_id: storeId, supplier_id: supplierId, credit_limit: creditLimit };
}

/** `get_supplier_credit` operation: effective limit, usage and headroom. */
export function getSupplierCredit(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const storeId = readNonEmptyString(request, "store_id");
  const supplierId = readNonEmptyString(request, "supplier_id");
  requireStore(state, storeId);
  requireSupplier(state, supplierId);

  const creditLimit = creditLimitFor(state, storeId, supplierId);
  const creditUsed = creditUsedFor(state, storeId, supplierId);
  return {
    store_id: storeId,
    supplier_id: supplierId,
    credit_limit: creditLimit,
    credit_used: creditUsed,
    available_credit: creditLimit - creditUsed,
  };
}
