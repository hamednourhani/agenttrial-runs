/**
 * Idempotent ingestion of store receipt notifications.
 *
 * A receipt normally arrives after `ingest_wms_dispatch` (PO `DISPATCHED`):
 * every line moves `IN_TRANSIT` -> `STORE:<store>:ON_HAND` and the PO becomes
 * `DELIVERED`. When it arrives first (PO still `RESERVED`) no ledger movement
 * is appended — `IN_TRANSIT` must never go negative — the pending receipt's
 * shipment id is recorded, the PO becomes `RECEIPT_PENDING_DISPATCH`, and the
 * later dispatch completes both legs. Either arrival order converges to the
 * same ledger balances.
 *
 * Successful responses are cached under both `event_id` and `idempotency_key`;
 * failed calls are never cached.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, PoLine } from "../state.ts";
import { readNonEmptyString } from "../validation.ts";
import { IN_TRANSIT, storeOnHandBucket } from "./buckets.ts";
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

function totalLineEach(lines: readonly PoLine[]): number {
  let total = 0;
  for (const line of lines) {
    total += line.quantity_each;
  }
  return total;
}

function assertInTransitAvailable(state: AppState, lines: readonly PoLine[]): void {
  for (const [skuId, needed] of requiredBySku(lines).entries()) {
    const held = getBucketBalance(state, IN_TRANSIT, skuId);
    if (held < needed) {
      throw new DomainError(
        ERROR_CODES.insufficientStock,
        `Bucket '${IN_TRANSIT}' holds ${held} each of SKU '${skuId}', need ${needed}`,
      );
    }
  }
}

/** `ingest_store_receipt` operation. */
export function ingestStoreReceipt(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const eventId = readNonEmptyString(request, "event_id");
  const idempotencyKey = readNonEmptyString(request, "idempotency_key");
  const poId = readNonEmptyString(request, "po_id");
  const shipmentId = readNonEmptyString(request, "shipment_id");

  const replayed =
    state.receiptByEventId.get(eventId) ?? state.receiptByIdempotencyKey.get(idempotencyKey);
  if (replayed !== undefined) {
    return { ...replayed };
  }

  const po = state.pos.get(poId);
  if (po === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }

  const totalReceivedEach = totalLineEach(po.lines);
  let data: Record<string, unknown>;

  if (po.status === "DISPATCHED") {
    if (po.shipment_id !== shipmentId) {
      throw new DomainError(
        ERROR_CODES.invalidState,
        `Shipment '${shipmentId}' does not match dispatched shipment '${po.shipment_id ?? ""}' of purchase order '${poId}'`,
      );
    }
    assertInTransitAvailable(state, po.lines);
    const toBucket = storeOnHandBucket(po.store_id);
    for (let index = 0; index < po.lines.length; index += 1) {
      const line = po.lines[index];
      const movementId = generateMovementId(state, `STORE_RECEIPT:${poId}:${index + 1}`);
      appendMovement(state, {
        movement_id: movementId,
        from_bucket: IN_TRANSIT,
        to_bucket: toBucket,
        sku_id: line.sku_id,
        quantity_each: line.quantity_each,
      });
    }
    po.status = "DELIVERED";
    data = {
      event_id: eventId,
      idempotency_key: idempotencyKey,
      po_id: po.po_id,
      shipment_id: shipmentId,
      store_id: po.store_id,
      status: "DELIVERED",
      total_received_each: totalReceivedEach,
      anomaly: null,
    };
    appendOutboxEvent(state, {
      event_type: "GOODS_RECEIVED",
      entity_id: po.po_id,
      store_id: po.store_id,
      dc_id: po.dc_id,
      sku_id: poEventSkuId(po),
      quantity_each: totalReceivedEach,
      amount: po.total_cost,
    });
  } else if (po.status === "RESERVED") {
    // Out of order: hold the receipt until the dispatch arrives.
    state.pendingReceipts.set(po.po_id, { po_id: po.po_id, shipment_id: shipmentId });
    po.status = "RECEIPT_PENDING_DISPATCH";
    data = {
      event_id: eventId,
      idempotency_key: idempotencyKey,
      po_id: po.po_id,
      shipment_id: shipmentId,
      store_id: po.store_id,
      status: "RECEIPT_PENDING_DISPATCH",
      total_received_each: totalReceivedEach,
      anomaly: "OUT_OF_ORDER_RECEIPT",
    };
  } else {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${poId}' has status '${po.status}' and cannot receive a store receipt`,
    );
  }

  state.receiptByEventId.set(eventId, data);
  state.receiptByIdempotencyKey.set(idempotencyKey, data);
  return { ...data };
}
