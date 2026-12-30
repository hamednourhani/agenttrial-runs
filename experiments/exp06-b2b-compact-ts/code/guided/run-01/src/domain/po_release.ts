/**
 * Shared release semantics for reserved / staged PO stock and reserved
 * fair-share allocations.
 *
 * Used by `cancel_po`, `amend_po`, `release_allocation` and by business-clock
 * expiry (`advance_clock`) so every path restores ledger buckets, FEFO lot
 * reservations and store credit identically.
 */

import type { AppState, PoRecord } from "../state.ts";
import { availableBucket, reservedBucket, outboundStagingBucket } from "./buckets.ts";
import { refundPoCharges } from "./credit.ts";
import { appendMovement, generateMovementId } from "./ledger.ts";

export interface ReleaseTotals {
  released_each: number;
  refunded_credit: number;
}

/** Restores every FEFO lot reservation of a PO back to lot availability. */
export function restoreLotAllocations(state: AppState, po: PoRecord): void {
  const allocations = po.lot_allocations;
  if (allocations === undefined || allocations.length === 0) {
    return;
  }
  for (const allocation of allocations) {
    const lot = state.lots.get(allocation.lot_id);
    if (lot === undefined) {
      continue;
    }
    const restore = Math.min(lot.reserved_each, allocation.quantity_each);
    lot.reserved_each -= restore;
    lot.available_each += restore;
  }
  po.lot_allocations = [];
}

/** Moves every line of a RESERVED PO from `RESERVED` back to `AVAILABLE`. */
export function releaseReservedPo(
  state: AppState,
  po: PoRecord,
  movementPrefix: string,
): ReleaseTotals {
  const reserved = reservedBucket(po.dc_id);
  const available = availableBucket(po.dc_id);
  let releasedEach = 0;
  for (let index = 0; index < po.lines.length; index += 1) {
    const line = po.lines[index];
    if (line.quantity_each <= 0) {
      continue;
    }
    const movementId = generateMovementId(state, `${movementPrefix}:${po.po_id}:${index + 1}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: reserved,
      to_bucket: available,
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    });
    releasedEach += line.quantity_each;
  }
  restoreLotAllocations(state, po);
  const refunded = refundPoCharges(state, po);
  return { released_each: releasedEach, refunded_credit: refunded };
}

/** Moves every line of a STAGED PO from `OUTBOUND_STAGING` back to `AVAILABLE`. */
export function releaseStagedPo(
  state: AppState,
  po: PoRecord,
  movementPrefix: string,
): ReleaseTotals {
  const staging = outboundStagingBucket(po.dc_id);
  const available = availableBucket(po.dc_id);
  let releasedEach = 0;
  for (let index = 0; index < po.lines.length; index += 1) {
    const line = po.lines[index];
    if (line.quantity_each <= 0) {
      continue;
    }
    const movementId = generateMovementId(state, `${movementPrefix}:${po.po_id}:${index + 1}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: staging,
      to_bucket: available,
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    });
    releasedEach += line.quantity_each;
  }
  const refunded = refundPoCharges(state, po);
  return { released_each: releasedEach, refunded_credit: refunded };
}

/** Releases a single fair-share allocation's reserved stock back to AVAILABLE. */
export function releaseAllocationStock(
  state: AppState,
  allocationId: string,
  dcId: string,
  skuId: string,
  allocations: readonly { store_id: string; allocated_each: number }[],
  movementPrefix: string,
): number {
  const reserved = reservedBucket(dcId);
  const available = availableBucket(dcId);
  let releasedEach = 0;
  for (let index = 0; index < allocations.length; index += 1) {
    const line = allocations[index];
    if (line.allocated_each <= 0) {
      continue;
    }
    const movementId = generateMovementId(
      state,
      `${movementPrefix}:${allocationId}:${index + 1}`,
    );
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: reserved,
      to_bucket: available,
      sku_id: skuId,
      quantity_each: line.allocated_each,
    });
    releasedEach += line.allocated_each;
  }
  return releasedEach;
}

/** Finds the SPLIT/cascade root PO that lists `poId` as a child, if any. */
export function parentRootOf(state: AppState, poId: string): PoRecord | null {
  for (const po of state.pos.values()) {
    if (po.children !== undefined && po.children.includes(poId)) {
      return po;
    }
  }
  return null;
}

/** True when every child of `root` currently has `status`. */
export function allChildrenHaveStatus(state: AppState, root: PoRecord, status: string): boolean {
  const children = root.children ?? [];
  if (children.length === 0) {
    return false;
  }
  for (const childId of children) {
    const child = state.pos.get(childId);
    if (child === undefined || child.status !== status) {
      return false;
    }
  }
  return true;
}
