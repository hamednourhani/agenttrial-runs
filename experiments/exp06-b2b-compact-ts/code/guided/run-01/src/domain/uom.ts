/**
 * Unit-of-measure handling. Every conversion lands on an integral `Each`
 * quantity; results must remain exact integers.
 *
 * Conversions use the effective pack configuration: by default the SKU's
 * registered pack, or a vendor-specific pack when `supplier_id` is supplied.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import { ensureSafeIntegerProduct, readNonEmptyString, readStrictInteger } from "../validation.ts";
import { requireSku } from "./registry.ts";
import { readOptionalSupplierId, resolveSupplierPack } from "./vendor_packs.ts";
import type { AppState } from "../state.ts";

export const VALID_UNITS: readonly string[] = ["EACH", "CASE", "PALLET"];

export interface PackLike {
  units_per_case: number;
  cases_per_pallet: number;
}

export function readUnit(obj: Record<string, unknown>, field = "unit"): string {
  const value = obj[field];
  if (typeof value !== "string" || !VALID_UNITS.includes(value)) {
    throw new DomainError(ERROR_CODES.invalidUnit, `'${field}' must be one of ${VALID_UNITS.join(", ")}`);
  }
  return value;
}

export function convertToEach(pack: PackLike, quantity: number, unit: string): number {
  switch (unit) {
    case "EACH":
      return ensureSafeIntegerProduct(quantity, "quantity");
    case "CASE":
      return ensureSafeIntegerProduct(quantity * pack.units_per_case, "quantity");
    case "PALLET":
      return ensureSafeIntegerProduct(
        quantity * pack.cases_per_pallet * pack.units_per_case,
        "quantity",
      );
    default:
      throw new DomainError(ERROR_CODES.invalidUnit, `Unsupported unit '${unit}'`);
  }
}

/** `convert_uom` operation. */
export function convertUom(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const skuId = readNonEmptyString(request, "sku_id");
  const supplierId = readOptionalSupplierId(request);
  const unit = readUnit(request);
  const quantity = readStrictInteger(request, "quantity", 1);
  const sku = requireSku(state, skuId);
  const pack = resolveSupplierPack(state, sku, supplierId);
  const quantityEach = convertToEach(pack, quantity, unit);
  return { sku_id: sku.sku_id, quantity_each: quantityEach, unit: "EACH" };
}
