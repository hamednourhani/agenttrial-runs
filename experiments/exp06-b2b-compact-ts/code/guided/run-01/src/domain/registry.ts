/**
 * Master data registration, lookup and reference resolution.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type {
  AppState,
  DistributionCenter,
  Sku,
  StoreEntity,
  Supplier,
} from "../state.ts";
import {
  readEnumString,
  readNonEmptyString,
  readStrictInteger,
} from "../validation.ts";

export const VALID_TIERS: readonly string[] = ["FLAGSHIP", "STANDARD", "OUTLET"];

export const VALID_ENTITY_TYPES: readonly string[] = ["supplier", "dc", "store", "sku"];

function duplicateError(label: string, id: string): DomainError {
  return new DomainError(ERROR_CODES.duplicateId, `${label} '${id}' is already registered`);
}

function notFoundError(label: string, id: string): DomainError {
  return new DomainError(ERROR_CODES.notFound, `${label} '${id}' is not registered`);
}

/** `register_supplier` operation. */
export function registerSupplier(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const supplierId = readNonEmptyString(request, "supplier_id");
  const name = readNonEmptyString(request, "name");
  if (state.suppliers.has(supplierId)) {
    throw duplicateError("Supplier", supplierId);
  }
  const supplier: Supplier = { supplier_id: supplierId, name };
  state.suppliers.set(supplierId, supplier);
  return { ...supplier };
}

/** `register_dc` operation. */
export function registerDc(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const dcId = readNonEmptyString(request, "dc_id");
  const name = readNonEmptyString(request, "name");
  const region = readNonEmptyString(request, "region");
  if (state.dcs.has(dcId)) {
    throw duplicateError("Distribution center", dcId);
  }
  const dc: DistributionCenter = { dc_id: dcId, name, region };
  state.dcs.set(dcId, dc);
  return { ...dc };
}

/** `register_store` operation. */
export function registerStore(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const storeId = readNonEmptyString(request, "store_id");
  const name = readNonEmptyString(request, "name");
  const tier = readEnumString(request, "tier", VALID_TIERS);
  const creditLimit = readStrictInteger(request, "credit_limit", 0);
  if (state.stores.has(storeId)) {
    throw duplicateError("Store", storeId);
  }
  const store: StoreEntity = {
    store_id: storeId,
    name,
    tier,
    credit_limit: creditLimit,
  };
  state.stores.set(storeId, store);
  return { ...store };
}

/** `register_sku` operation. */
export function registerSku(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const skuId = readNonEmptyString(request, "sku_id");
  const name = readNonEmptyString(request, "name");
  const supplierId = readNonEmptyString(request, "supplier_id");
  const unitsPerCase = readStrictInteger(request, "units_per_case", 1);
  const casesPerPallet = readStrictInteger(request, "cases_per_pallet", 1);
  if (state.skus.has(skuId)) {
    throw duplicateError("SKU", skuId);
  }
  if (!state.suppliers.has(supplierId)) {
    throw notFoundError("Supplier", supplierId);
  }
  const sku: Sku = {
    sku_id: skuId,
    name,
    supplier_id: supplierId,
    units_per_case: unitsPerCase,
    cases_per_pallet: casesPerPallet,
  };
  state.skus.set(skuId, sku);
  return { ...sku };
}

/** `get_entity` operation. */
export function getEntity(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const entityType = readEnumString(request, "entity_type", VALID_ENTITY_TYPES);
  const id = readNonEmptyString(request, "id");
  switch (entityType) {
    case "supplier": {
      const supplier = state.suppliers.get(id);
      if (supplier === undefined) {
        throw notFoundError("Supplier", id);
      }
      return { ...supplier };
    }
    case "dc": {
      const dc = state.dcs.get(id);
      if (dc === undefined) {
        throw notFoundError("Distribution center", id);
      }
      return { ...dc };
    }
    case "store": {
      const store = state.stores.get(id);
      if (store === undefined) {
        throw notFoundError("Store", id);
      }
      return { ...store };
    }
    case "sku": {
      const sku = state.skus.get(id);
      if (sku === undefined) {
        throw notFoundError("SKU", id);
      }
      return { ...sku };
    }
    default:
      throw new DomainError(ERROR_CODES.validation, `Unsupported entity_type '${entityType}'`);
  }
}

export function requireSupplier(state: AppState, supplierId: string): Supplier {
  const supplier = state.suppliers.get(supplierId);
  if (supplier === undefined) {
    throw notFoundError("Supplier", supplierId);
  }
  return supplier;
}

export function requireDc(state: AppState, dcId: string): DistributionCenter {
  const dc = state.dcs.get(dcId);
  if (dc === undefined) {
    throw notFoundError("Distribution center", dcId);
  }
  return dc;
}

export function requireStore(state: AppState, storeId: string): StoreEntity {
  const store = state.stores.get(storeId);
  if (store === undefined) {
    throw notFoundError("Store", storeId);
  }
  return store;
}

export function requireSku(state: AppState, skuId: string): Sku {
  const sku = state.skus.get(skuId);
  if (sku === undefined) {
    throw notFoundError("SKU", skuId);
  }
  return sku;
}
