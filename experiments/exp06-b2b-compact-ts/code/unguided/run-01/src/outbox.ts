// Task 11: append-only, gap-free event outbox and read-side settlement.

import {
  fail,
  isStrictInt,
  outboxAckState,
  outboxEvents,
  requireNonEmptyString,
  requireStrictInt,
  requireStore,
} from "./core.ts";
import type { OutboxEvent } from "./core.ts";

// Append one outbox event with the next sequential seq (1, 2, 3, ...).
export function emitEvent(
  event_type: string,
  entity_id: string,
  store_id: string | null,
  dc_id: string | null,
  sku_id: string | null,
  quantity_each: number,
  amount: number,
): OutboxEvent {
  const event: OutboxEvent = {
    seq: outboxEvents.length + 1,
    event_type,
    entity_id,
    store_id,
    dc_id,
    sku_id,
    quantity_each,
    amount,
  };
  outboxEvents.push(event);
  return event;
}

// ---------------------------------------------------------------------------
// get_outbox
// ---------------------------------------------------------------------------

export function getOutbox(req: Record<string, unknown>): {
  events: OutboxEvent[];
  last_seq: number;
  acked_seq: number;
} {
  let after_seq = 0;
  if (req.after_seq !== undefined) {
    if (!isStrictInt(req.after_seq) || req.after_seq < 0) {
      fail("VALIDATION_ERROR", "after_seq must be an integer >= 0");
    }
    after_seq = req.after_seq;
  }

  let limit = 100;
  if (req.limit !== undefined) {
    if (!isStrictInt(req.limit) || req.limit < 1) {
      fail("VALIDATION_ERROR", "limit must be an integer >= 1");
    }
    limit = req.limit;
  }

  const events: OutboxEvent[] = [];
  for (const event of outboxEvents) {
    if (event.seq <= after_seq) {
      continue;
    }
    events.push({ ...event });
    if (events.length >= limit) {
      break;
    }
  }

  return {
    events,
    last_seq: outboxEvents.length,
    acked_seq: outboxAckState.acked_seq,
  };
}

// ---------------------------------------------------------------------------
// ack_outbox
// ---------------------------------------------------------------------------

export function ackOutbox(req: Record<string, unknown>): { acked_seq: number } {
  const seq = requireStrictInt(req, "seq");
  const last_seq = outboxEvents.length;
  if (seq < outboxAckState.acked_seq || seq > last_seq) {
    fail(
      "VALIDATION_ERROR",
      `seq must satisfy acked_seq (${outboxAckState.acked_seq}) <= seq <= last_seq (${last_seq})`,
    );
  }
  outboxAckState.acked_seq = seq;
  return { acked_seq: outboxAckState.acked_seq };
}

// ---------------------------------------------------------------------------
// get_settlement
// ---------------------------------------------------------------------------

export function getSettlement(req: Record<string, unknown>): {
  store_id: string;
  dispatched_cost: number;
  rma_credits: number;
  discrepancy_credits: number;
  net_payable: number;
} {
  const store_id = requireNonEmptyString(req, "store_id");
  requireStore(store_id);

  let dispatched_cost = 0;
  let rma_credits = 0;
  let discrepancy_credits = 0;
  for (const event of outboxEvents) {
    if (event.store_id !== store_id) {
      continue;
    }
    if (event.event_type === "PO_DISPATCHED") {
      dispatched_cost += event.amount;
    } else if (event.event_type === "RMA_DISPOSED") {
      rma_credits += event.amount;
    } else if (event.event_type === "DISCREPANCY_RECORDED") {
      discrepancy_credits += event.amount;
    }
  }

  return {
    store_id,
    dispatched_cost,
    rma_credits,
    discrepancy_credits,
    net_payable: dispatched_cost - rma_credits - discrepancy_credits,
  };
}
