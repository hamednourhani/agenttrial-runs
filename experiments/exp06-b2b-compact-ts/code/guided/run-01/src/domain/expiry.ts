/**
 * Business-clock advancement with automatic reservation expiry.
 *
 * `advance_clock` moves the clock forward and expires every active reservation
 * (PO with status `RESERVED` carrying `expires_at <= to`) and every active
 * fair-share allocation (`ACTIVE` with `expires_at <= to`) in deterministic
 * `(expires_at, id)` order, applying full release semantics (ledger buckets,
 * FEFO lot reservations, store credit).
 */

import type { AppState, PoRecord } from "../state.ts";
import { ensureSafeIntegerProduct, validationError } from "../validation.ts";
import { compareIds, compareIsoDates, readIsoDate } from "./dates.ts";
import { appendOutboxEvent, poEventSkuId } from "./outbox.ts";
import {
  allChildrenHaveStatus,
  parentRootOf,
  releaseAllocationStock,
  releaseReservedPo,
} from "./po_release.ts";

interface ExpiryCandidate {
  expires_at: string;
  id: string;
  kind: "po" | "allocation";
}

/** Recomputes a split root's status after one of its children changed state. */
function refreshRootAfterExpiry(state: AppState, root: PoRecord): void {
  if (root.status !== "SPLIT" && root.status !== "PARTIALLY_CANCELLED") {
    return;
  }
  if (allChildrenHaveStatus(state, root, "EXPIRED")) {
    root.status = "EXPIRED";
  } else if (allChildrenHaveStatus(state, root, "CANCELLED")) {
    root.status = "CANCELLED";
  } else {
    root.status = "PARTIALLY_CANCELLED";
  }
}

/** `advance_clock` operation. */
export function advanceClock(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const current = state.clockNow;
  if (current === null) {
    throw validationError("Business clock is not set; use 'set_clock' first");
  }
  const to = readIsoDate(request, "to");
  if (to < current) {
    throw validationError(`Business clock cannot move backwards from '${current}' to '${to}'`);
  }
  state.clockNow = to;

  const candidates: ExpiryCandidate[] = [];
  for (const po of state.pos.values()) {
    if (po.status !== "RESERVED" || po.expires_at === undefined) {
      continue;
    }
    if (po.expires_at <= to) {
      candidates.push({ expires_at: po.expires_at, id: po.po_id, kind: "po" });
    }
  }
  for (const allocation of state.allocations.values()) {
    if (allocation.status !== "ACTIVE" || allocation.expires_at === undefined) {
      continue;
    }
    if (allocation.expires_at <= to) {
      candidates.push({
        expires_at: allocation.expires_at,
        id: allocation.allocation_id,
        kind: "allocation",
      });
    }
  }
  candidates.sort((left, right) => {
    const byDate = compareIsoDates(left.expires_at, right.expires_at);
    if (byDate !== 0) {
      return byDate;
    }
    const byId = compareIds(left.id, right.id);
    if (byId !== 0) {
      return byId;
    }
    return compareIds(left.kind, right.kind);
  });

  const expiredIds: string[] = [];
  let releasedEach = 0;
  let refundedCredit = 0;

  for (const candidate of candidates) {
    if (candidate.kind === "po") {
      const po = state.pos.get(candidate.id);
      if (po === undefined || po.status !== "RESERVED") {
        continue;
      }
      const totals = releaseReservedPo(state, po, "PO_EXPIRE");
      po.status = "EXPIRED";
      appendOutboxEvent(state, {
        event_type: "PO_EXPIRED",
        entity_id: po.po_id,
        store_id: po.store_id,
        dc_id: po.dc_id,
        sku_id: poEventSkuId(po),
        quantity_each: totals.released_each,
        amount: totals.refunded_credit,
      });
      releasedEach = ensureSafeIntegerProduct(releasedEach + totals.released_each, "released quantity");
      refundedCredit = ensureSafeIntegerProduct(
        refundedCredit + totals.refunded_credit,
        "refunded credit",
      );
      const root = parentRootOf(state, po.po_id);
      if (root !== null) {
        refreshRootAfterExpiry(state, root);
      }
      expiredIds.push(po.po_id);
    } else {
      const allocation = state.allocations.get(candidate.id);
      if (allocation === undefined || allocation.status !== "ACTIVE") {
        continue;
      }
      const released = releaseAllocationStock(
        state,
        allocation.allocation_id,
        allocation.dc_id,
        allocation.sku_id,
        allocation.allocations,
        "ALLOCATION_EXPIRE",
      );
      allocation.status = "EXPIRED";
      releasedEach = ensureSafeIntegerProduct(releasedEach + released, "released quantity");
      expiredIds.push(allocation.allocation_id);
    }
  }

  return {
    now: to,
    expired_ids: expiredIds,
    released_each: releasedEach,
    refunded_credit: refundedCredit,
  };
}
