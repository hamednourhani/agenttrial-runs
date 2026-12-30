/**
 * Reverse logistics (RMA): store -> DC quarantine -> restock or vendor return.
 *
 * `create_rma` moves store on-hand stock into `DC:<dc>:QUARANTINE` and records
 * the store credit to reverse. `dispose_rma` resolves the quarantine stock
 * either into `DC:<dc>:AVAILABLE` (`RESTOCK`, blocked when the location is
 * frozen) or into `VENDOR_CREDIT:<supplier>` (`RETURN_TO_VENDOR`), and always
 * reverses the RMA's store credit usage (clamped at zero).
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, RmaRecord } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readEnumString,
  readNonEmptyString,
  readStrictInteger,
} from "../validation.ts";
import { availableBucket, quarantineBucket, storeOnHandBucket, vendorCreditBucket } from "./buckets.ts";
import { isLocationFrozen } from "./freeze.ts";
import { refundCredit, totalCreditUsedForStore } from "./credit.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { appendOutboxEvent } from "./outbox.ts";
import { requireDc, requireSku, requireStore, requireSupplier } from "./registry.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { readOptionalSupplierId } from "./vendor_packs.ts";

const DISPOSITIONS: readonly string[] = ["RESTOCK", "RETURN_TO_VENDOR"];

function rmaResponse(rma: RmaRecord): Record<string, unknown> {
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

/** `create_rma` operation. */
export function createRma(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const rmaId = readNonEmptyString(request, "rma_id");
  const storeId = readNonEmptyString(request, "store_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const requestedSupplierId = readOptionalSupplierId(request);
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);
  const unitCredit = readStrictInteger(request, "unit_credit", 0);
  const reason = readNonEmptyString(request, "reason");

  if (state.rmas.has(rmaId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `RMA '${rmaId}' already exists`);
  }
  const store = requireStore(state, storeId);
  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  if (requestedSupplierId !== null) {
    requireSupplier(state, requestedSupplierId);
  }
  const supplierId = requestedSupplierId ?? sku.supplier_id;
  const quantityEach = convertToEach(sku, quantity, unit);
  const totalCredit = ensureSafeIntegerProduct(quantityEach * unitCredit, "total credit");

  const fromBucket = storeOnHandBucket(store.store_id);
  const held = getBucketBalance(state, fromBucket, sku.sku_id);
  if (held < quantityEach) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${fromBucket}' holds ${held} each of SKU '${sku.sku_id}', need ${quantityEach}`,
    );
  }

  const movementId = generateMovementId(state, `RMA:${rmaId}`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: fromBucket,
    to_bucket: quarantineBucket(dc.dc_id),
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  });

  const rma: RmaRecord = {
    rma_id: rmaId,
    store_id: store.store_id,
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    supplier_id: supplierId,
    quantity_each: quantityEach,
    total_credit: totalCredit,
    reason,
    status: "IN_QUARANTINE",
  };
  state.rmas.set(rmaId, rma);
  appendOutboxEvent(state, {
    event_type: "RMA_CREATED",
    entity_id: rma.rma_id,
    store_id: rma.store_id,
    dc_id: rma.dc_id,
    sku_id: rma.sku_id,
    quantity_each: rma.quantity_each,
    amount: rma.total_credit,
  });
  return rmaResponse(rma);
}

/** `dispose_rma` operation. */
export function disposeRma(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const rmaId = readNonEmptyString(request, "rma_id");
  const disposition = readEnumString(request, "disposition", DISPOSITIONS);

  const rma = state.rmas.get(rmaId);
  if (rma === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `RMA '${rmaId}' does not exist`);
  }
  if (rma.status !== "IN_QUARANTINE") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `RMA '${rmaId}' has status '${rma.status}' and cannot be disposed again`,
    );
  }

  const quarantine = quarantineBucket(rma.dc_id);
  const held = getBucketBalance(state, quarantine, rma.sku_id);
  if (held < rma.quantity_each) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${quarantine}' holds ${held} each of SKU '${rma.sku_id}', need ${rma.quantity_each}`,
    );
  }

  let toBucket: string;
  let nextStatus: string;
  if (disposition === "RESTOCK") {
    if (isLocationFrozen(state, rma.dc_id, rma.sku_id)) {
      throw new DomainError(
        ERROR_CODES.invalidState,
        `SKU '${rma.sku_id}' at DC '${rma.dc_id}' is frozen pending reconciliation`,
      );
    }
    toBucket = availableBucket(rma.dc_id);
    nextStatus = "RESTOCKED";
  } else {
    const sku = requireSku(state, rma.sku_id);
    toBucket = vendorCreditBucket(sku.supplier_id);
    nextStatus = "RETURNED_TO_VENDOR";
  }

  const movementId = generateMovementId(state, `RMA_DISPOSE:${rmaId}`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: quarantine,
    to_bucket: toBucket,
    sku_id: rma.sku_id,
    quantity_each: rma.quantity_each,
  });
  rma.status = nextStatus;

  refundCredit(state, rma.store_id, rma.supplier_id, rma.total_credit);
  const storeCreditUsed = totalCreditUsedForStore(state, rma.store_id);
  appendOutboxEvent(state, {
    event_type: "RMA_DISPOSED",
    entity_id: rma.rma_id,
    store_id: rma.store_id,
    dc_id: rma.dc_id,
    sku_id: rma.sku_id,
    quantity_each: rma.quantity_each,
    amount: rma.total_credit,
  });

  return { ...rmaResponse(rma), store_credit_used: storeCreditUsed };
}
