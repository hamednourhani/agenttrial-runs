/**
 * Append-only, gap-free event outbox.
 *
 * Every state- or money-changing transition appends exactly one event here
 * (`seq` is assigned as `outbox.length + 1`, so the sequence is strictly
 * gap-free). Failed calls and replayed idempotent requests append nothing
 * because the emit sites sit after each handler's commit point.
 *
 * The outbox is read back with `get_outbox` (cursor-based, ascending) and its
 * read cursor advances with `ack_outbox` (ADMIN/SYSTEM only).
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, OutboxEvent, PoRecord } from "../state.ts";
import {
  readOptionalStrictInteger,
  readStrictInteger,
} from "../validation.ts";
import { requireAdminOrSystemActor } from "./auth.ts";

export const OUTBOX_EVENT_TYPES = [
  "PO_RESERVED",
  "PO_STAGED",
  "PO_CANCELLED",
  "PO_AMENDED",
  "PO_EXPIRED",
  "PO_DISPATCHED",
  "GOODS_RECEIVED",
  "DISCREPANCY_RECORDED",
  "RMA_CREATED",
  "RMA_DISPOSED",
  "SPO_RECEIVED",
] as const;

export type OutboxEventType = (typeof OUTBOX_EVENT_TYPES)[number];

/** Event payload without the sequence number (assigned on append). */
export interface OutboxEventInput {
  event_type: OutboxEventType;
  entity_id: string;
  store_id: string | null;
  dc_id: string | null;
  sku_id: string | null;
  quantity_each: number;
  amount: number;
}

/** The SKU a PO-level event refers to: its only line's SKU, else `null`. */
export function poEventSkuId(po: PoRecord): string | null {
  return po.lines.length === 1 ? po.lines[0].sku_id : null;
}

/** Appends one event and returns it with its freshly assigned `seq`. */
export function appendOutboxEvent(state: AppState, input: OutboxEventInput): OutboxEvent {
  const event: OutboxEvent = {
    seq: state.outbox.length + 1,
    event_type: input.event_type,
    entity_id: input.entity_id,
    store_id: input.store_id,
    dc_id: input.dc_id,
    sku_id: input.sku_id,
    quantity_each: input.quantity_each,
    amount: input.amount,
  };
  state.outbox.push(event);
  return event;
}

function eventResponse(event: OutboxEvent): Record<string, unknown> {
  return {
    seq: event.seq,
    event_type: event.event_type,
    entity_id: event.entity_id,
    store_id: event.store_id,
    dc_id: event.dc_id,
    sku_id: event.sku_id,
    quantity_each: event.quantity_each,
    amount: event.amount,
  };
}

/** `get_outbox` operation: events with `seq > after_seq`, ascending. */
export function getOutbox(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const afterSeq = readOptionalStrictInteger(request, "after_seq", 0, 0);
  const limit = readOptionalStrictInteger(request, "limit", 1, 100);

  const events: Record<string, unknown>[] = [];
  for (const event of state.outbox) {
    if (event.seq <= afterSeq) {
      continue;
    }
    if (events.length >= limit) {
      break;
    }
    events.push(eventResponse(event));
  }
  return {
    events,
    last_seq: state.outbox.length,
    acked_seq: state.ackedOutboxSeq,
  };
}

/** `ack_outbox` operation: advances the read cursor (ADMIN/SYSTEM only). */
export function ackOutbox(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  requireAdminOrSystemActor(request, "ack_outbox");
  const seq = readStrictInteger(request, "seq", 0);
  const lastSeq = state.outbox.length;
  if (seq < state.ackedOutboxSeq || seq > lastSeq) {
    throw new DomainError(
      ERROR_CODES.validation,
      `'seq' must satisfy acked_seq (${state.ackedOutboxSeq}) <= seq <= last_seq (${lastSeq})`,
    );
  }
  state.ackedOutboxSeq = seq;
  return { acked_seq: state.ackedOutboxSeq };
}
