/**
 * Priority fair-share allocation.
 *
 * When several stores compete for limited stock of one SKU at one DC, the
 * available `Each` is rationed deterministically by store tier weight:
 * repeated rounds of integral weighted floors `(pool * weight) // weight_sum`
 * (capped at each store's remaining need), then leftover single `Each` units
 * handed out one at a time to unsatisfied stores ordered by
 * `(-tier_weight, store_id)`.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AllocationLine, AllocationRecord, AppState } from "../state.ts";
import {
  asObject,
  ensureSafeIntegerProduct,
  readArray,
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { availableBucket, reservedBucket } from "./buckets.ts";
import { readOptionalTtlExpiresAt } from "./clock.ts";
import { isLocationFrozen } from "./freeze.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { orderMultipleFor, requireExactMultiple } from "./order_rules.ts";
import { releaseAllocationStock } from "./po_release.ts";
import { requireDc, requireSku, requireStore } from "./registry.ts";
import { convertToEach, readUnit } from "./uom.ts";

const TIER_WEIGHTS: Record<string, number> = {
  FLAGSHIP: 3,
  STANDARD: 2,
  OUTLET: 1,
};

function tierWeight(tier: string): number {
  const weight = TIER_WEIGHTS[tier];
  if (weight === undefined) {
    throw new DomainError(ERROR_CODES.internal, `Unknown store tier '${tier}'`);
  }
  return weight;
}

interface AllocationCandidate {
  store_id: string;
  tier: string;
  weight: number;
  requested_each: number;
  /** Requested quantity expressed in whole order-multiple units. */
  requested_units: number;
}

/** Exact integer floor of `(a * b) / c` for non-negative safe integers. */
function weightedFloor(pool: number, weight: number, weightSum: number): number {
  return Number((BigInt(pool) * BigInt(weight)) / BigInt(weightSum));
}

function compareStoreIds(left: string, right: string): number {
  if (left < right) {
    return -1;
  }
  if (left > right) {
    return 1;
  }
  return 0;
}

/**
 * Integral fair-share rationing of `availableUnits` whole units across
 * candidates (input order preserved in the returned allocated amounts).
 */
function rationEach(candidates: readonly AllocationCandidate[], available: number): number[] {
  const count = candidates.length;
  const allocated = new Array<number>(count).fill(0);
  const remaining = candidates.map((candidate) => candidate.requested_units);

  let totalRequested = 0;
  for (const candidate of candidates) {
    totalRequested = ensureSafeIntegerProduct(
      totalRequested + candidate.requested_units,
      "total requested quantity",
    );
  }
  if (totalRequested <= available) {
    for (let index = 0; index < count; index += 1) {
      allocated[index] = remaining[index];
    }
    return allocated;
  }

  let pool = available;

  // Iterative weighted rounds: every active store receives the integral floor
  // of its weighted share of the pool at the start of the round.
  while (pool > 0) {
    const active: number[] = [];
    let weightSum = 0;
    for (let index = 0; index < count; index += 1) {
      if (remaining[index] > 0) {
        active.push(index);
        weightSum += candidates[index].weight;
      }
    }
    if (active.length === 0) {
      break;
    }

    const grants: number[] = [];
    let granted = 0;
    for (const index of active) {
      const share = weightedFloor(pool, candidates[index].weight, weightSum);
      const grant = Math.min(share, remaining[index]);
      grants.push(grant);
      granted += grant;
    }
    if (granted === 0) {
      break;
    }
    for (let position = 0; position < active.length; position += 1) {
      const index = active[position];
      const grant = grants[position];
      allocated[index] += grant;
      remaining[index] -= grant;
      pool -= grant;
    }
  }

  // Leftover single Each units: (-tier_weight, store_id), repeating while the
  // pool lasts and unsatisfied stores remain.
  if (pool > 0) {
    const order = [...Array(count).keys()].sort((left, right) => {
      const byWeight = candidates[right].weight - candidates[left].weight;
      if (byWeight !== 0) {
        return byWeight;
      }
      return compareStoreIds(candidates[left].store_id, candidates[right].store_id);
    });
    let progressed = true;
    while (pool > 0 && progressed) {
      progressed = false;
      for (const index of order) {
        if (pool === 0) {
          break;
        }
        if (remaining[index] > 0) {
          allocated[index] += 1;
          remaining[index] -= 1;
          pool -= 1;
          progressed = true;
        }
      }
    }
  }

  return allocated;
}

/** `allocate_fair_share` operation. */
export function allocateFairShare(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const allocationId = readNonEmptyString(request, "allocation_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const expiresAt = readOptionalTtlExpiresAt(state, request);
  const rawRequests = readArray(request, "requests");
  if (rawRequests.length === 0) {
    throw validationError("'requests' must be a non-empty array");
  }
  if (state.allocations.has(allocationId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Allocation '${allocationId}' already exists`);
  }

  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const mult = orderMultipleFor(state, sku.sku_id);

  const seenStores = new Set<string>();
  const candidates: AllocationCandidate[] = [];
  for (let index = 0; index < rawRequests.length; index += 1) {
    const entry = asObject(rawRequests[index], `requests[${index}]`);
    const storeId = readNonEmptyString(entry, "store_id");
    const quantity = readStrictInteger(entry, "quantity", 1);
    const unit = readUnit(entry);
    const store = requireStore(state, storeId);
    if (seenStores.has(store.store_id)) {
      throw validationError(`'requests' contains duplicate store_id '${store.store_id}'`);
    }
    seenStores.add(store.store_id);
    const requestedEach = convertToEach(sku, quantity, unit);
    requireExactMultiple(
      requestedEach,
      mult,
      `Requested quantity for store '${store.store_id}'`,
    );
    candidates.push({
      store_id: store.store_id,
      tier: store.tier,
      weight: tierWeight(store.tier),
      requested_each: requestedEach,
      requested_units: requestedEach / mult,
    });
  }

  if (isLocationFrozen(state, dc.dc_id, sku.sku_id)) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `SKU '${sku.sku_id}' at DC '${dc.dc_id}' is frozen pending reconciliation`,
    );
  }

  const fromBucket = availableBucket(dc.dc_id);
  const toBucket = reservedBucket(dc.dc_id);
  const available = getBucketBalance(state, fromBucket, sku.sku_id);
  // Ration whole order-multiple units; any sub-multiple remainder stays put.
  const poolUnits = Math.floor(available / mult);
  const allocatedUnits = rationEach(candidates, poolUnits);

  const lines: AllocationLine[] = [];
  let totalAllocated = 0;
  for (let index = 0; index < candidates.length; index += 1) {
    const candidate = candidates[index];
    const allocatedEach = ensureSafeIntegerProduct(
      allocatedUnits[index] * mult,
      "allocated quantity",
    );
    totalAllocated = ensureSafeIntegerProduct(
      totalAllocated + allocatedEach,
      "total allocated quantity",
    );
    lines.push({
      store_id: candidate.store_id,
      tier: candidate.tier,
      requested_each: candidate.requested_each,
      allocated_each: allocatedEach,
    });
  }

  // Commit: reserve every positive allocation (input order).
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    if (line.allocated_each <= 0) {
      continue;
    }
    const movementId = generateMovementId(state, `ALLOCATION:${allocationId}:${index + 1}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: fromBucket,
      to_bucket: toBucket,
      sku_id: sku.sku_id,
      quantity_each: line.allocated_each,
    });
  }

  const record: AllocationRecord = {
    allocation_id: allocationId,
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    total_allocated_each: totalAllocated,
    allocations: lines,
    status: "ACTIVE",
  };
  if (expiresAt !== null) {
    record.expires_at = expiresAt;
  }
  state.allocations.set(allocationId, record);
  return {
    allocation_id: record.allocation_id,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    total_allocated_each: record.total_allocated_each,
    allocations: record.allocations.map((line) => ({
      store_id: line.store_id,
      tier: line.tier,
      requested_each: line.requested_each,
      allocated_each: line.allocated_each,
    })),
  };
}

/** `release_allocation` operation: return an active allocation's stock to AVAILABLE. */
export function releaseAllocation(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const allocationId = readNonEmptyString(request, "allocation_id");
  const record = state.allocations.get(allocationId);
  if (record === undefined) {
    throw new DomainError(
      ERROR_CODES.notFound,
      `Allocation '${allocationId}' does not exist`,
    );
  }
  if (record.status !== "ACTIVE") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Allocation '${allocationId}' has status '${record.status}' and cannot be released`,
    );
  }
  const releasedEach = releaseAllocationStock(
    state,
    record.allocation_id,
    record.dc_id,
    record.sku_id,
    record.allocations,
    "ALLOCATION_RELEASE",
  );
  record.status = "RELEASED";
  return {
    allocation_id: record.allocation_id,
    dc_id: record.dc_id,
    sku_id: record.sku_id,
    released_each: releasedEach,
    status: "RELEASED",
  };
}
