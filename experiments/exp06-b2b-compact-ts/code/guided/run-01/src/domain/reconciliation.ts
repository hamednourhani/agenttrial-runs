/**
 * Ledger reconciliation and drift handling.
 *
 * The append-only movement list is the source of truth; `state.balances` is a
 * materialized projection. Drift injection mutates only the projection (no
 * movement is appended), reconciliation compares ledger replay against the
 * projection and freezes any diverging (dc_id, sku_id) location, and a
 * projection rebuild restores both DC buckets from the ledger and lifts the
 * freeze.
 */

import type { AppState } from "../state.ts";
import { readNonEmptyString, readStrictInteger, validationError } from "../validation.ts";
import { availableBucket, reservedBucket } from "./buckets.ts";
import { freezeLocation, isLocationFrozen, unfreezeLocation } from "./freeze.ts";
import { adjustBalance, getBucketBalance, setBucketBalance } from "./ledger.ts";
import { requireDc, requireSku } from "./registry.ts";

/** Replays every movement touching `bucket` for `skuId` to get its true balance. */
export function replayBucketBalance(state: AppState, bucket: string, skuId: string): number {
  let total = 0;
  for (const movement of state.movements) {
    if (movement.sku_id !== skuId) {
      continue;
    }
    if (movement.to_bucket === bucket) {
      total += movement.quantity_each;
    }
    if (movement.from_bucket === bucket) {
      total -= movement.quantity_each;
    }
  }
  return total;
}

/** `inject_balance_drift` operation: moves only the materialized balance. */
export function injectBalanceDrift(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const bucket = readNonEmptyString(request, "bucket");
  const skuId = readNonEmptyString(request, "sku_id");
  const deltaEach = readStrictInteger(request, "delta_each");
  if (deltaEach === 0) {
    throw validationError("'delta_each' must be non-zero");
  }
  const sku = requireSku(state, skuId);
  adjustBalance(state, bucket, sku.sku_id, deltaEach);
  return {
    bucket,
    sku_id: sku.sku_id,
    materialized_each: getBucketBalance(state, bucket, sku.sku_id),
  };
}

/** `reconcile_sku` operation: compares replay vs projection and freezes on drift. */
export function reconcileSku(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);

  const available = availableBucket(dc.dc_id);
  const reserved = reservedBucket(dc.dc_id);
  const availableMaterialized = getBucketBalance(state, available, sku.sku_id);
  const availableReplayed = replayBucketBalance(state, available, sku.sku_id);
  const reservedMaterialized = getBucketBalance(state, reserved, sku.sku_id);
  const reservedReplayed = replayBucketBalance(state, reserved, sku.sku_id);

  const driftDetected =
    availableMaterialized !== availableReplayed || reservedMaterialized !== reservedReplayed;
  if (driftDetected) {
    freezeLocation(state, dc.dc_id, sku.sku_id);
  }
  return {
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    drift_detected: driftDetected,
    frozen: isLocationFrozen(state, dc.dc_id, sku.sku_id),
    available_materialized: availableMaterialized,
    available_replayed: availableReplayed,
    reserved_materialized: reservedMaterialized,
    reserved_replayed: reservedReplayed,
  };
}

/** `rebuild_projection` operation: restores both DC buckets and lifts the freeze. */
export function rebuildProjection(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);

  const available = availableBucket(dc.dc_id);
  const reserved = reservedBucket(dc.dc_id);
  const availableReplayed = replayBucketBalance(state, available, sku.sku_id);
  const reservedReplayed = replayBucketBalance(state, reserved, sku.sku_id);
  setBucketBalance(state, available, sku.sku_id, availableReplayed);
  setBucketBalance(state, reserved, sku.sku_id, reservedReplayed);
  unfreezeLocation(state, dc.dc_id, sku.sku_id);

  return {
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    frozen: false,
    available_each: availableReplayed,
    reserved_each: reservedReplayed,
  };
}
