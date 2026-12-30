/**
 * Pre-dispatch PO lifecycle: cancellation (`cancel_po`) and decrease-only
 * amendments (`amend_po`).
 *
 * Cancellation restores ledger buckets, FEFO lot reservations and store credit
 * through the shared release helpers; split roots cascade to every non-cancelled
 * child atomically (a single non-cancellable child rejects the whole request).
 * Amendments only reduce quantities of existing SKUs on a RESERVED, non-FEFO
 * leaf PO, releasing the delta back to AVAILABLE.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, PoLine, PoRecord, SupplierLine } from "../state.ts";
import {
  asObject,
  ensureSafeIntegerProduct,
  readArray,
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { availableBucket, reservedBucket } from "./buckets.ts";
import { refundCredit } from "./credit.ts";
import { appendMovement, generateMovementId } from "./ledger.ts";
import { orderMultipleFor, requireExactMultiple } from "./order_rules.ts";
import { requireSku } from "./registry.ts";
import { appendOutboxEvent, poEventSkuId } from "./outbox.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { readOptionalSupplierId, resolveSupplierPack } from "./vendor_packs.ts";
import {
  allChildrenHaveStatus,
  parentRootOf,
  releaseReservedPo,
  releaseStagedPo,
} from "./po_release.ts";
import type { ReleaseTotals } from "./po_release.ts";

const CANCELLABLE_STATUSES: readonly string[] = [
  "RESERVED",
  "STAGED",
  "BACKORDERED",
  "SPLIT",
  "PARTIALLY_CANCELLED",
];

/** Applies the status-specific release semantics to one non-root PO. */
function cancelSinglePo(state: AppState, po: PoRecord): ReleaseTotals {
  let totals: ReleaseTotals;
  if (po.status === "RESERVED") {
    totals = releaseReservedPo(state, po, "PO_CANCEL");
  } else if (po.status === "STAGED") {
    totals = releaseStagedPo(state, po, "PO_CANCEL");
  } else {
    // BACKORDERED: no stock or credit was ever held.
    totals = { released_each: 0, refunded_credit: 0 };
  }
  po.status = "CANCELLED";
  appendOutboxEvent(state, {
    event_type: "PO_CANCELLED",
    entity_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: poEventSkuId(po),
    quantity_each: totals.released_each,
    amount: totals.refunded_credit,
  });
  return totals;
}

/** `cancel_po` operation. */
export function cancelPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const poId = readNonEmptyString(request, "po_id");
  readNonEmptyString(request, "reason");
  const po = state.pos.get(poId);
  if (po === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }
  if (!CANCELLABLE_STATUSES.includes(po.status)) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${poId}' has status '${po.status}' and cannot be cancelled`,
    );
  }

  // Split / partially cancelled root: cascade to every non-cancelled child.
  if (po.children !== undefined && (po.status === "SPLIT" || po.status === "PARTIALLY_CANCELLED")) {
    const targets: PoRecord[] = [];
    for (const childId of po.children) {
      const child = state.pos.get(childId);
      if (child === undefined) {
        throw new DomainError(
          ERROR_CODES.internal,
          `Child purchase order '${childId}' of '${poId}' is missing`,
        );
      }
      if (child.status === "CANCELLED") {
        continue;
      }
      if (!CANCELLABLE_STATUSES.includes(child.status)) {
        throw new DomainError(
          ERROR_CODES.invalidState,
          `Child purchase order '${childId}' has status '${child.status}' and cannot be cancelled`,
        );
      }
      targets.push(child);
    }

    let releasedEach = 0;
    let refundedCredit = 0;
    for (const child of targets) {
      const totals = cancelSinglePo(state, child);
      releasedEach = ensureSafeIntegerProduct(releasedEach + totals.released_each, "released quantity");
      refundedCredit = ensureSafeIntegerProduct(
        refundedCredit + totals.refunded_credit,
        "refunded credit",
      );
    }
    po.status = "CANCELLED";
    return {
      po_id: po.po_id,
      status: "CANCELLED",
      released_each: releasedEach,
      refunded_credit: refundedCredit,
    };
  }

  // Leaf PO.
  const totals = cancelSinglePo(state, po);
  const root = parentRootOf(state, po.po_id);
  if (root !== null && (root.status === "SPLIT" || root.status === "PARTIALLY_CANCELLED")) {
    root.status = allChildrenHaveStatus(state, root, "CANCELLED")
      ? "CANCELLED"
      : "PARTIALLY_CANCELLED";
  }
  return {
    po_id: po.po_id,
    status: "CANCELLED",
    released_each: totals.released_each,
    refunded_credit: totals.refunded_credit,
  };
}

/** `amend_po` operation: decrease-only amendment of a RESERVED leaf PO. */
export function amendPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const poId = readNonEmptyString(request, "po_id");
  const rawLines = readArray(request, "lines");
  if (rawLines.length === 0) {
    throw validationError("'lines' must be a non-empty array");
  }

  const po = state.pos.get(poId);
  if (po === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }
  if (po.status !== "RESERVED") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${poId}' has status '${po.status}' and cannot be amended`,
    );
  }
  if (po.children !== undefined) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Split purchase order '${poId}' cannot be amended`,
    );
  }
  if (po.lot_allocations !== undefined && po.lot_allocations.length > 0) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `FEFO lot-allocated purchase order '${poId}' cannot be amended`,
    );
  }

  // Aggregate amended lines per SKU (validated conversions to Each).
  const requested = new Map<string, number>();
  for (let index = 0; index < rawLines.length; index += 1) {
    const lineObject = asObject(rawLines[index], `lines[${index}]`);
    const skuId = readNonEmptyString(lineObject, "sku_id");
    const supplierId = readOptionalSupplierId(lineObject);
    const quantity = readStrictInteger(lineObject, "quantity", 1);
    const unit = readUnit(lineObject);
    const sku = requireSku(state, skuId);
    const pack = resolveSupplierPack(state, sku, supplierId);
    const quantityEach = convertToEach(pack, quantity, unit);
    requested.set(
      sku.sku_id,
      ensureSafeIntegerProduct((requested.get(sku.sku_id) ?? 0) + quantityEach, "line quantity"),
    );
  }

  const existing = new Map<string, number>();
  for (const line of po.lines) {
    existing.set(
      line.sku_id,
      ensureSafeIntegerProduct((existing.get(line.sku_id) ?? 0) + line.quantity_each, "line quantity"),
    );
  }
  for (const skuId of requested.keys()) {
    if (!existing.has(skuId)) {
      throw validationError(`Amendment introduces new SKU '${skuId}'`);
    }
  }

  const amendedQuantities = new Map<string, number>();
  let totalNew = 0;
  let totalOld = 0;
  for (const [skuId, oldQuantity] of existing.entries()) {
    const newQuantity = requested.get(skuId) ?? 0;
    if (newQuantity > oldQuantity) {
      throw validationError(
        `Amendment increases SKU '${skuId}' from ${oldQuantity} to ${newQuantity}`,
      );
    }
    amendedQuantities.set(skuId, newQuantity);
    totalNew = ensureSafeIntegerProduct(totalNew + newQuantity, "total quantity");
    totalOld = ensureSafeIntegerProduct(totalOld + oldQuantity, "total quantity");
  }
  if (totalNew === 0) {
    throw validationError("Amended purchase order must keep at least one SKU with quantity > 0");
  }
  if (totalOld - totalNew <= 0) {
    throw validationError("Amendment must produce a net quantity reduction");
  }
  for (const [skuId, newQuantity] of amendedQuantities.entries()) {
    if (newQuantity > 0) {
      requireExactMultiple(
        newQuantity,
        orderMultipleFor(state, skuId),
        `Amended quantity for SKU '${skuId}'`,
      );
    }
  }

  // Distribute each SKU's amended total across its existing lines in order.
  const remainingBySku = new Map<string, number>(amendedQuantities);
  const lineNewQuantities: number[] = [];
  for (const line of po.lines) {
    const remaining = remainingBySku.get(line.sku_id) ?? 0;
    const newQuantity = Math.min(line.quantity_each, remaining);
    remainingBySku.set(line.sku_id, remaining - newQuantity);
    lineNewQuantities.push(newQuantity);
  }

  // Commit: release each decreased SKU's delta back to AVAILABLE.
  const reserved = reservedBucket(po.dc_id);
  const available = availableBucket(po.dc_id);
  let releasedEach = 0;
  for (let index = 0; index < po.lines.length; index += 1) {
    const line = po.lines[index];
    const newQuantity = lineNewQuantities[index];
    const delta = line.quantity_each - newQuantity;
    if (delta <= 0) {
      continue;
    }
    const movementId = generateMovementId(state, `PO_AMEND:${poId}:${index + 1}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: reserved,
      to_bucket: available,
      sku_id: line.sku_id,
      quantity_each: delta,
    });
    releasedEach = ensureSafeIntegerProduct(releasedEach + delta, "released quantity");
  }

  // Refunds reverse the (store, supplier) buckets that were charged for the
  // released quantity, consuming each SKU's supplier breakdown in order.
  const remainingNewBySku = new Map<string, number>(amendedQuantities);
  const refundsBySupplier = new Map<string, number>();
  const newSupplierLines: SupplierLine[] = [];
  for (const entry of po.supplier_lines ?? []) {
    const remainingNew = remainingNewBySku.get(entry.sku_id) ?? 0;
    const newQuantity = Math.min(entry.quantity_each, Math.max(0, remainingNew));
    remainingNewBySku.set(entry.sku_id, remainingNew - newQuantity);
    const delta = entry.quantity_each - newQuantity;
    if (delta > 0) {
      const deltaCost = ensureSafeIntegerProduct(delta * po.unit_price, "amendment refund");
      refundsBySupplier.set(
        entry.supplier_id,
        ensureSafeIntegerProduct(
          (refundsBySupplier.get(entry.supplier_id) ?? 0) + deltaCost,
          "amendment refund",
        ),
      );
    }
    if (newQuantity > 0) {
      newSupplierLines.push({
        supplier_id: entry.supplier_id,
        sku_id: entry.sku_id,
        quantity_each: newQuantity,
      });
    }
  }
  let refunded = 0;
  for (const [supplierId, nominalRefund] of refundsBySupplier.entries()) {
    refunded = ensureSafeIntegerProduct(
      refunded + refundCredit(state, po.store_id, supplierId, nominalRefund),
      "refunded credit",
    );
  }
  // Reduce the PO's durable charge record by the nominal released amounts.
  if (po.supplier_charges !== undefined) {
    for (const [supplierId, nominalRefund] of refundsBySupplier.entries()) {
      const remaining = Math.max(0, (po.supplier_charges.get(supplierId) ?? 0) - nominalRefund);
      if (remaining === 0) {
        po.supplier_charges.delete(supplierId);
      } else {
        po.supplier_charges.set(supplierId, remaining);
      }
    }
  }
  if (po.supplier_lines !== undefined) {
    po.supplier_lines = newSupplierLines;
  }

  const newLines: PoLine[] = [];
  for (let index = 0; index < po.lines.length; index += 1) {
    const line = po.lines[index];
    const newQuantity = lineNewQuantities[index];
    if (newQuantity > 0) {
      newLines.push({ sku_id: line.sku_id, quantity_each: newQuantity });
    }
  }
  const totalCost = ensureSafeIntegerProduct(totalNew * po.unit_price, "total cost");
  po.lines = newLines;
  po.total_cost = totalCost;
  appendOutboxEvent(state, {
    event_type: "PO_AMENDED",
    entity_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: poEventSkuId(po),
    quantity_each: releasedEach,
    amount: refunded,
  });

  return {
    po_id: po.po_id,
    status: po.status,
    released_each: releasedEach,
    refunded_credit: refunded,
    total_cost: totalCost,
    lines: newLines.map((line) => ({ sku_id: line.sku_id, quantity_each: line.quantity_each })),
  };
}
