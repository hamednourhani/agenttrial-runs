/**
 * Upstream supplier purchase orders (EDI 855 style acknowledgements) and DC
 * dock receiving (goods-received notes) that credit `DC:<dc>:AVAILABLE` from
 * `EXTERNAL_VENDOR`.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, SupplierPoRecord } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { EXTERNAL_VENDOR, availableBucket } from "./buckets.ts";
import { appendMovement, generateMovementId } from "./ledger.ts";
import { appendOutboxEvent } from "./outbox.ts";
import { requireExactMultiple, supplierMoqFor } from "./order_rules.ts";
import { requireDc, requireSku, requireSupplier } from "./registry.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { resolveSupplierPack } from "./vendor_packs.ts";

const RECEIVABLE_STATUSES: readonly string[] = ["ACKNOWLEDGED", "PARTIALLY_RECEIVED"];

function supplierPoResponse(record: SupplierPoRecord): Record<string, unknown> {
  return {
    spo_id: record.spo_id,
    supplier_id: record.supplier_id,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    ordered_each: record.ordered_each,
    received_each: record.received_each,
    status: record.status,
  };
}

function requireSupplierPo(state: AppState, spoId: string): SupplierPoRecord {
  const record = state.supplierPos.get(spoId);
  if (record === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Supplier purchase order '${spoId}' does not exist`);
  }
  return record;
}

/** `create_supplier_po` operation. */
export function createSupplierPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const spoId = readNonEmptyString(request, "spo_id");
  const supplierId = readNonEmptyString(request, "supplier_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);

  if (state.supplierPos.has(spoId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Supplier purchase order '${spoId}' already exists`);
  }
  const supplier = requireSupplier(state, supplierId);
  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const pack = resolveSupplierPack(state, sku, supplier.supplier_id);
  const orderedEach = convertToEach(pack, quantity, unit);

  const moqEach = supplierMoqFor(state, sku.sku_id, supplier.supplier_id);
  if (moqEach !== undefined && orderedEach < moqEach) {
    throw validationError(
      `Order quantity ${orderedEach} for SKU '${sku.sku_id}' from supplier '${supplier.supplier_id}' is below MOQ ${moqEach}`,
    );
  }
  requireExactMultiple(
    orderedEach,
    pack.units_per_case,
    `Order quantity for SKU '${sku.sku_id}' from supplier '${supplier.supplier_id}'`,
  );

  const record: SupplierPoRecord = {
    spo_id: spoId,
    supplier_id: supplier.supplier_id,
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    ordered_each: orderedEach,
    received_each: 0,
    status: "CREATED",
  };
  state.supplierPos.set(spoId, record);
  return supplierPoResponse(record);
}

/** `acknowledge_supplier_po` operation. */
export function acknowledgeSupplierPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const spoId = readNonEmptyString(request, "spo_id");
  const record = requireSupplierPo(state, spoId);
  if (record.status !== "CREATED") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Supplier purchase order '${spoId}' has status '${record.status}' and cannot be acknowledged`,
    );
  }
  record.status = "ACKNOWLEDGED";
  return supplierPoResponse(record);
}

/** `receive_supplier_goods` operation. */
export function receiveSupplierGoods(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const grnId = readNonEmptyString(request, "grn_id");
  const spoId = readNonEmptyString(request, "spo_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);

  if (state.grnIds.has(grnId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Goods-received note '${grnId}' already exists`);
  }
  const record = requireSupplierPo(state, spoId);
  if (!RECEIVABLE_STATUSES.includes(record.status)) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Supplier purchase order '${spoId}' has status '${record.status}' and cannot receive goods`,
    );
  }
  const sku = requireSku(state, record.sku_id);
  const pack = resolveSupplierPack(state, sku, record.supplier_id);
  const quantityEach = convertToEach(pack, quantity, unit);

  const totalReceivedEach = ensureSafeIntegerProduct(
    record.received_each + quantityEach,
    "total received quantity",
  );
  if (totalReceivedEach > record.ordered_each) {
    throw new DomainError(
      ERROR_CODES.overReceipt,
      `Over-receipt rejected: received ${record.received_each} + ${quantityEach} > ordered ${record.ordered_each}`,
    );
  }
  if (totalReceivedEach <= 0) {
    throw validationError("Received quantity must be positive");
  }

  // Commit.
  const movementId = generateMovementId(state, `GRN:${grnId}`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: EXTERNAL_VENDOR,
    to_bucket: availableBucket(record.dc_id),
    sku_id: record.sku_id,
    quantity_each: quantityEach,
  });
  state.grnIds.add(grnId);
  record.received_each = totalReceivedEach;
  record.status = totalReceivedEach === record.ordered_each ? "RECEIVED" : "PARTIALLY_RECEIVED";
  appendOutboxEvent(state, {
    event_type: "SPO_RECEIVED",
    entity_id: record.spo_id,
    store_id: null,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    quantity_each: quantityEach,
    amount: 0,
  });

  return {
    grn_id: grnId,
    spo_id: record.spo_id,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    received_each: quantityEach,
    total_received_each: record.received_each,
    status: record.status,
  };
}
