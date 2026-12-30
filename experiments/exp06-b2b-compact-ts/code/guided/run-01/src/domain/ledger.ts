/**
 * Append-only double-entry stock ledger.
 *
 * History is never rewritten: movements are only ever pushed onto the ledger
 * and the derived balance index is adjusted alongside them. Every quantity is
 * an integral `Each` value.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, Movement } from "../state.ts";
import { readNonEmptyString, readStrictInteger } from "../validation.ts";
import { EXTERNAL_VENDOR, OUTBOUND_CONSUMED, availableBucket } from "./buckets.ts";
import { requireDc, requireSku } from "./registry.ts";
import { convertToEach, readUnit } from "./uom.ts";

export function bucketKey(bucket: string, skuId: string): string {
  return JSON.stringify([bucket, skuId]);
}

export function getBucketBalance(state: AppState, bucket: string, skuId: string): number {
  return state.balances.get(bucketKey(bucket, skuId)) ?? 0;
}

export function adjustBalance(state: AppState, bucket: string, skuId: string, delta: number): void {
  const key = bucketKey(bucket, skuId);
  state.balances.set(key, (state.balances.get(key) ?? 0) + delta);
}

export function setBucketBalance(
  state: AppState,
  bucket: string,
  skuId: string,
  value: number,
): void {
  state.balances.set(bucketKey(bucket, skuId), value);
}

/** Allocates a movement id that is guaranteed to be unused. */
export function generateMovementId(state: AppState, preferred: string): string {
  if (!state.movementIds.has(preferred)) {
    return preferred;
  }
  let suffix = 1;
  while (state.movementIds.has(`${preferred}#${suffix}`)) {
    suffix += 1;
  }
  return `${preferred}#${suffix}`;
}

export interface MovementInput {
  movement_id: string;
  from_bucket: string;
  to_bucket: string;
  sku_id: string;
  quantity_each: number;
}

/**
 * Appends a movement and updates the derived balances. Callers are responsible
 * for checking any preconditions (enough stock, uniqueness, ...) before
 * committing so that failures stay atomic.
 */
export function appendMovement(state: AppState, input: MovementInput): Movement {
  if (state.movementIds.has(input.movement_id)) {
    throw new DomainError(
      ERROR_CODES.duplicateMovementId,
      `Movement '${input.movement_id}' already exists`,
    );
  }
  const movement: Movement = {
    movement_id: input.movement_id,
    from_bucket: input.from_bucket,
    to_bucket: input.to_bucket,
    sku_id: input.sku_id,
    quantity_each: input.quantity_each,
  };
  state.movementIds.add(movement.movement_id);
  state.movements.push(movement);
  adjustBalance(state, movement.from_bucket, movement.sku_id, -movement.quantity_each);
  adjustBalance(state, movement.to_bucket, movement.sku_id, movement.quantity_each);
  return movement;
}

/** `stock_in` operation: EXTERNAL_VENDOR -> DC:<dc>:AVAILABLE. */
export function stockIn(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const movementId = readNonEmptyString(request, "movement_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);

  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const quantityEach = convertToEach(sku, quantity, unit);

  const toBucket = availableBucket(dc.dc_id);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: EXTERNAL_VENDOR,
    to_bucket: toBucket,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  });
  return {
    movement_id: movementId,
    from_bucket: EXTERNAL_VENDOR,
    to_bucket: toBucket,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  };
}

/** `stock_out` operation: DC:<dc>:AVAILABLE -> OUTBOUND_CONSUMED. */
export function stockOut(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const movementId = readNonEmptyString(request, "movement_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);

  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const quantityEach = convertToEach(sku, quantity, unit);

  if (state.movementIds.has(movementId)) {
    throw new DomainError(
      ERROR_CODES.duplicateMovementId,
      `Movement '${movementId}' already exists`,
    );
  }
  const fromBucket = availableBucket(dc.dc_id);
  const available = getBucketBalance(state, fromBucket, sku.sku_id);
  if (available < quantityEach) {
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Bucket '${fromBucket}' holds ${available} each of SKU '${sku.sku_id}', cannot remove ${quantityEach}`,
    );
  }

  appendMovement(state, {
    movement_id: movementId,
    from_bucket: fromBucket,
    to_bucket: OUTBOUND_CONSUMED,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  });
  return {
    movement_id: movementId,
    from_bucket: fromBucket,
    to_bucket: OUTBOUND_CONSUMED,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  };
}

/** `get_balance` operation. */
export function getBalance(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const bucket = readNonEmptyString(request, "bucket");
  const skuId = readNonEmptyString(request, "sku_id");
  const sku = requireSku(state, skuId);
  return {
    bucket,
    sku_id: sku.sku_id,
    quantity_each: getBucketBalance(state, bucket, sku.sku_id),
  };
}

/** `export_ledger` operation. */
export function exportLedger(
  state: AppState,
  _request: Record<string, unknown>,
): Record<string, unknown> {
  const movements = state.movements.map((movement) => ({
    movement_id: movement.movement_id,
    from_bucket: movement.from_bucket,
    to_bucket: movement.to_bucket,
    sku_id: movement.sku_id,
    quantity_each: movement.quantity_each,
  }));
  return { movements };
}
