/**
 * Read-side settlement summary per store, derived purely from the event
 * outbox (no separate accounting state to keep in sync).
 *
 * `dispatched_cost` is what left the DC for the store, `rma_credits` and
 * `discrepancy_credits` are the credits the store earned back, and
 * `net_payable = dispatched_cost - rma_credits - discrepancy_credits`.
 */

import { ensureSafeIntegerProduct, readNonEmptyString } from "../validation.ts";
import type { AppState } from "../state.ts";
import { requireStore } from "./registry.ts";

/** `get_settlement` operation. */
export function getSettlement(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const storeId = readNonEmptyString(request, "store_id");
  requireStore(state, storeId);

  let dispatchedCost = 0;
  let rmaCredits = 0;
  let discrepancyCredits = 0;
  for (const event of state.outbox) {
    if (event.store_id !== storeId) {
      continue;
    }
    switch (event.event_type) {
      case "PO_DISPATCHED":
        dispatchedCost = ensureSafeIntegerProduct(
          dispatchedCost + event.amount,
          "dispatched cost",
        );
        break;
      case "RMA_DISPOSED":
        rmaCredits = ensureSafeIntegerProduct(rmaCredits + event.amount, "RMA credits");
        break;
      case "DISCREPANCY_RECORDED":
        discrepancyCredits = ensureSafeIntegerProduct(
          discrepancyCredits + event.amount,
          "discrepancy credits",
        );
        break;
      default:
        break;
    }
  }

  return {
    store_id: storeId,
    dispatched_cost: dispatchedCost,
    rma_credits: rmaCredits,
    discrepancy_credits: discrepancyCredits,
    net_payable: ensureSafeIntegerProduct(
      dispatchedCost - rmaCredits - discrepancyCredits,
      "net payable",
    ),
  };
}
