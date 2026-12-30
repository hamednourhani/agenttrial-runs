/**
 * Vendor-specific pack configurations.
 *
 * A SKU has one default pack (its registered `units_per_case` /
 * `cases_per_pallet` at its default supplier). Additional suppliers may
 * register their own pack overrides. Operations that accept an optional
 * `supplier_id` resolve the effective pack through `resolveSupplierPack`.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, Sku, VendorPack } from "../state.ts";
import {
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { requireSku, requireSupplier } from "./registry.ts";

export interface ResolvedPack {
  supplier_id: string;
  units_per_case: number;
  cases_per_pallet: number;
}

/** Reads an optional `supplier_id`: omitted or null means "use the default". */
export function readOptionalSupplierId(request: Record<string, unknown>): string | null {
  const raw = request["supplier_id"];
  if (raw === undefined || raw === null) {
    return null;
  }
  if (typeof raw !== "string" || raw.trim().length === 0) {
    throw validationError("'supplier_id' must be a non-empty string");
  }
  return raw;
}

function defaultPack(sku: Sku): ResolvedPack {
  return {
    supplier_id: sku.supplier_id,
    units_per_case: sku.units_per_case,
    cases_per_pallet: sku.cases_per_pallet,
  };
}

/**
 * Resolves the pack configuration for `sku`, optionally for an explicit
 * supplier. A supplier is valid when it is the SKU's default supplier or has
 * a registered vendor pack for that SKU.
 */
export function resolveSupplierPack(
  state: AppState,
  sku: Sku,
  supplierId: string | null,
): ResolvedPack {
  if (supplierId === null || supplierId === sku.supplier_id) {
    return defaultPack(sku);
  }
  const pack = state.vendorPacks.get(sku.sku_id)?.get(supplierId);
  if (pack !== undefined) {
    return {
      supplier_id: supplierId,
      units_per_case: pack.units_per_case,
      cases_per_pallet: pack.cases_per_pallet,
    };
  }
  if (!state.suppliers.has(supplierId)) {
    throw new DomainError(ERROR_CODES.notFound, `Supplier '${supplierId}' is not registered`);
  }
  throw new DomainError(
    ERROR_CODES.supplierMismatch,
    `Supplier '${supplierId}' is not linked to SKU '${sku.sku_id}'`,
  );
}

/** `register_vendor_pack` operation. */
export function registerVendorPack(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const skuId = readNonEmptyString(request, "sku_id");
  const supplierId = readNonEmptyString(request, "supplier_id");
  const unitsPerCase = readStrictInteger(request, "units_per_case", 1);
  const casesPerPallet = readStrictInteger(request, "cases_per_pallet", 1);

  const sku = requireSku(state, skuId);
  requireSupplier(state, supplierId);

  if (supplierId === sku.supplier_id) {
    throw new DomainError(
      ERROR_CODES.duplicateId,
      `A pack configuration already exists for SKU '${sku.sku_id}' and supplier '${supplierId}'`,
    );
  }
  const existing = state.vendorPacks.get(sku.sku_id)?.get(supplierId);
  if (existing !== undefined) {
    throw new DomainError(
      ERROR_CODES.duplicateId,
      `A pack configuration already exists for SKU '${sku.sku_id}' and supplier '${supplierId}'`,
    );
  }

  const pack: VendorPack = {
    sku_id: sku.sku_id,
    supplier_id: supplierId,
    units_per_case: unitsPerCase,
    cases_per_pallet: casesPerPallet,
  };
  let bySku = state.vendorPacks.get(sku.sku_id);
  if (bySku === undefined) {
    bySku = new Map<string, VendorPack>();
    state.vendorPacks.set(sku.sku_id, bySku);
  }
  bySku.set(supplierId, pack);
  return {
    sku_id: pack.sku_id,
    supplier_id: pack.supplier_id,
    units_per_case: pack.units_per_case,
    cases_per_pallet: pack.cases_per_pallet,
  };
}
