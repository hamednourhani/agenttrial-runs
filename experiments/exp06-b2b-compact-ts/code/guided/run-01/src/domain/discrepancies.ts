/**
 * Store receipt discrepancy recording.
 *
 * A dispatched PO line of `shipped_each` units is receipted as `good_each`
 * plus `damaged_each`; everything else is `short_each`. Units are conserved:
 * `good_each` lands in the store's ON_HAND bucket and `loss_each = damaged +
 * short` lands in `LOSS:UNSELLABLE`, both drawn out of `IN_TRANSIT`.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { IN_TRANSIT, LOSS_UNSELLABLE, storeOnHandBucket } from "./buckets.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { appendOutboxEvent } from "./outbox.ts";

/** `record_store_discrepancy_receipt` operation. */
export function recordStoreDiscrepancyReceipt(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const receiptId = readNonEmptyString(request, "receipt_id");
  const poId = readNonEmptyString(request, "po_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const goodEach = readStrictInteger(request, "good_each", 0);
  const damagedEach = readStrictInteger(request, "damaged_each", 0);

  if (state.discrepancyReceiptIds.has(receiptId)) {
    throw new DomainError(
      ERROR_CODES.duplicateId,
      `Discrepancy receipt '${receiptId}' already exists`,
    );
  }
  const po = state.pos.get(poId);
  if (po === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }
  if (po.status !== "DISPATCHED") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${poId}' has status '${po.status}' and cannot record a discrepancy receipt`,
    );
  }

  const line = po.lines.find((candidate) => candidate.sku_id === skuId);
  if (line === undefined) {
    throw validationError(`Purchase order '${poId}' has no line for SKU '${skuId}'`);
  }
  const shippedEach = line.quantity_each;
  if (goodEach + damagedEach > shippedEach) {
    throw new DomainError(
      ERROR_CODES.overReceipt,
      `Over-receipt rejected: good ${goodEach} + damaged ${damagedEach} > shipped ${shippedEach}`,
    );
  }

  const shortEach = shippedEach - goodEach - damagedEach;
  const lossEach = damagedEach + shortEach;

  const held = getBucketBalance(state, IN_TRANSIT, skuId);
  if (held < goodEach + lossEach) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${IN_TRANSIT}' holds ${held} each of SKU '${skuId}', need ${goodEach + lossEach}`,
    );
  }

  // Commit: only non-zero legs append a movement.
  if (goodEach > 0) {
    const movementId = generateMovementId(state, `DISCREPANCY:${receiptId}:GOOD`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: IN_TRANSIT,
      to_bucket: storeOnHandBucket(po.store_id),
      sku_id: skuId,
      quantity_each: goodEach,
    });
  }
  if (lossEach > 0) {
    const movementId = generateMovementId(state, `DISCREPANCY:${receiptId}:LOSS`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: IN_TRANSIT,
      to_bucket: LOSS_UNSELLABLE,
      sku_id: skuId,
      quantity_each: lossEach,
    });
  }
  po.status = lossEach > 0 ? "DELIVERED_WITH_DISCREPANCY" : "DELIVERED";
  state.discrepancyReceiptIds.add(receiptId);
  appendOutboxEvent(state, {
    event_type: "DISCREPANCY_RECORDED",
    entity_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: skuId,
    quantity_each: lossEach,
    amount: ensureSafeIntegerProduct(lossEach * po.unit_price, "discrepancy amount"),
  });

  return {
    receipt_id: receiptId,
    po_id: po.po_id,
    store_id: po.store_id,
    sku_id: skuId,
    shipped_each: shippedEach,
    good_each: goodEach,
    damaged_each: damagedEach,
    short_each: shortEach,
    status: po.status,
  };
}
