/**
 * Idempotent ingestion of WMS dispatch notifications.
 *
 * Normal order: a dispatch moves every reserved line of a `RESERVED` store PO
 * from `DC:<dc>:RESERVED` into `IN_TRANSIT` and flips the PO to `DISPATCHED`.
 * A cross-docked `STAGED` PO behaves the same way, except that its stock
 * leaves `DC:<dc>:OUTBOUND_STAGING` instead of `RESERVED`.
 *
 * Out-of-order: when a store receipt already arrived for the PO
 * (`RECEIPT_PENDING_DISPATCH`) the dispatch must carry the pending receipt's
 * shipment id, and both ledger legs are executed at once (`RESERVED` ->
 * `IN_TRANSIT`, then `IN_TRANSIT` -> `STORE:<store>:ON_HAND`) so the PO lands
 * in the same `DELIVERED` state the normal order converges to.
 *
 * Successful responses are cached under both the event id and the idempotency
 * key so replays return the original payload with zero extra ledger effects.
 * Failed calls are never cached.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, PoLine } from "../state.ts";
import { readNonEmptyString } from "../validation.ts";
import { IN_TRANSIT, outboundStagingBucket, reservedBucket, storeOnHandBucket } from "./buckets.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { appendOutboxEvent, poEventSkuId } from "./outbox.ts";

/** Sums per-SKU quantities so repeated SKU lines are validated cumulatively. */
function requiredBySku(lines: readonly PoLine[]): Map<string, number> {
  const required = new Map<string, number>();
  for (const line of lines) {
    required.set(line.sku_id, (required.get(line.sku_id) ?? 0) + line.quantity_each);
  }
  return required;
}

function assertBucketAvailable(state: AppState, bucket: string, lines: readonly PoLine[]): void {
  for (const [skuId, needed] of requiredBySku(lines).entries()) {
    const held = getBucketBalance(state, bucket, skuId);
    if (held < needed) {
      throw new DomainError(
        ERROR_CODES.insufficientStock,
        `Bucket '${bucket}' holds ${held} each of SKU '${skuId}', need ${needed}`,
      );
    }
  }
}

function totalLineEach(lines: readonly PoLine[]): number {
  let total = 0;
  for (const line of lines) {
    total += line.quantity_each;
  }
  return total;
}

/** `ingest_wms_dispatch` operation. */
export function ingestWmsDispatch(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const eventId = readNonEmptyString(request, "event_id");
  const idempotencyKey = readNonEmptyString(request, "idempotency_key");
  const poId = readNonEmptyString(request, "po_id");
  const shipmentId = readNonEmptyString(request, "shipment_id");

  const replayed =
    state.dispatchByEventId.get(eventId) ?? state.dispatchByIdempotencyKey.get(idempotencyKey);
  if (replayed !== undefined) {
    return { ...replayed };
  }

  const po = state.pos.get(poId);
  if (po === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }

  const reserved = reservedBucket(po.dc_id);
  const totalDispatchedEach = totalLineEach(po.lines);
  let data: Record<string, unknown>;

  if (po.status === "RESERVED") {
    assertBucketAvailable(state, reserved, po.lines);

    // Commit: move every reserved line into transit and flip the PO status.
    for (let index = 0; index < po.lines.length; index += 1) {
      const line = po.lines[index];
      const movementId = generateMovementId(state, `DISPATCH:${poId}:${index + 1}`);
      appendMovement(state, {
        movement_id: movementId,
        from_bucket: reserved,
        to_bucket: IN_TRANSIT,
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      });
    }
    po.status = "DISPATCHED";
    po.shipment_id = shipmentId;

    data = {
      event_id: eventId,
      idempotency_key: idempotencyKey,
      po_id: po.po_id,
      shipment_id: shipmentId,
      dc_id: po.dc_id,
      status: "DISPATCHED",
      total_dispatched_each: totalDispatchedEach,
    };
  } else if (po.status === "STAGED") {
    // Cross-docked PO: stock leaves outbound staging instead of RESERVED.
    const staging = outboundStagingBucket(po.dc_id);
    assertBucketAvailable(state, staging, po.lines);

    // Commit: move every staged line into transit and flip the PO status.
    for (let index = 0; index < po.lines.length; index += 1) {
      const line = po.lines[index];
      const movementId = generateMovementId(state, `DISPATCH:${poId}:${index + 1}`);
      appendMovement(state, {
        movement_id: movementId,
        from_bucket: staging,
        to_bucket: IN_TRANSIT,
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      });
    }
    po.status = "DISPATCHED";
    po.shipment_id = shipmentId;

    data = {
      event_id: eventId,
      idempotency_key: idempotencyKey,
      po_id: po.po_id,
      shipment_id: shipmentId,
      dc_id: po.dc_id,
      status: "DISPATCHED",
      total_dispatched_each: totalDispatchedEach,
    };
  } else if (po.status === "RECEIPT_PENDING_DISPATCH") {
    const pending = state.pendingReceipts.get(po.po_id);
    if (pending === undefined) {
      throw new DomainError(
        ERROR_CODES.invalidState,
        `Purchase order '${poId}' has no pending store receipt recorded`,
      );
    }
    if (pending.shipment_id !== shipmentId) {
      throw new DomainError(
        ERROR_CODES.invalidState,
        `Shipment '${shipmentId}' does not match pending receipt shipment '${pending.shipment_id}' of purchase order '${poId}'`,
      );
    }
    assertBucketAvailable(state, reserved, po.lines);

    // Commit both legs per line: RESERVED -> IN_TRANSIT -> STORE ON_HAND.
    const storeBucket = storeOnHandBucket(po.store_id);
    for (let index = 0; index < po.lines.length; index += 1) {
      const line = po.lines[index];
      const dispatchId = generateMovementId(state, `DISPATCH:${poId}:${index + 1}`);
      appendMovement(state, {
        movement_id: dispatchId,
        from_bucket: reserved,
        to_bucket: IN_TRANSIT,
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      });
      const receiptId = generateMovementId(state, `STORE_RECEIPT:${poId}:${index + 1}`);
      appendMovement(state, {
        movement_id: receiptId,
        from_bucket: IN_TRANSIT,
        to_bucket: storeBucket,
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      });
    }
    po.status = "DELIVERED";
    po.shipment_id = shipmentId;

    data = {
      event_id: eventId,
      idempotency_key: idempotencyKey,
      po_id: po.po_id,
      shipment_id: shipmentId,
      dc_id: po.dc_id,
      status: "DELIVERED",
      total_dispatched_each: totalDispatchedEach,
    };
  } else {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${poId}' has status '${po.status}' and cannot be dispatched`,
    );
  }

  state.dispatchByEventId.set(eventId, data);
  state.dispatchByIdempotencyKey.set(idempotencyKey, data);
  appendOutboxEvent(state, {
    event_type: "PO_DISPATCHED",
    entity_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: poEventSkuId(po),
    quantity_each: totalDispatchedEach,
    amount: po.total_cost,
  });
  return { ...data };
}
