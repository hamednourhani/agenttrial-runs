/**
 * Dock-to-staging cross-docking.
 *
 * An inbound supplier delivery can be routed straight to a `BACKORDERED` store
 * PO instead of the DC's sellable stock: the goods land in
 * `DC:<dc>:INBOUND_DOCK` and are immediately staged in
 * `DC:<dc>:OUTBOUND_STAGING`, so `DC:<dc>:AVAILABLE` is never touched.
 *
 * Full cross-dock (`quantity_each == target line`) transitions the target PO
 * itself to `STAGED`; a partial cross-dock stages a `"<target_po_id>-CD-<n>"`
 * child PO and leaves the target `BACKORDERED` with the reduced line.
 *
 * Every rule is validated before the first mutation so failures leave the
 * ledger, credit, SPO and PO state untouched.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, PoLine, PoRecord, SupplierPoRecord } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readNonEmptyString,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import {
  EXTERNAL_VENDOR,
  inboundDockBucket,
  outboundStagingBucket,
} from "./buckets.ts";
import { isLocationFrozen } from "./freeze.ts";
import {
  assertCreditHeadroom,
  chargeCredit,
  recordPoCharge,
  splitSupplierLinesFor,
  supplierForPoSku,
} from "./credit.ts";
import { appendMovement, generateMovementId } from "./ledger.ts";
import { appendOutboxEvent } from "./outbox.ts";
import { requireSku, requireStore } from "./registry.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { resolveSupplierPack } from "./vendor_packs.ts";

const RECEIVABLE_STATUSES: readonly string[] = ["ACKNOWLEDGED", "PARTIALLY_RECEIVED"];

function requireSupplierPo(state: AppState, spoId: string): SupplierPoRecord {
  const record = state.supplierPos.get(spoId);
  if (record === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Supplier purchase order '${spoId}' does not exist`);
  }
  return record;
}

function requireBackorderedPo(state: AppState, poId: string): PoRecord {
  const record = state.pos.get(poId);
  if (record === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }
  return record;
}

/** Picks the first unused `"<target_po_id>-CD-<n>"` child id (n starts at 1). */
function nextChildId(state: AppState, targetPoId: string): { childId: string; index: number } {
  let index = state.crossDockCounters.get(targetPoId) ?? 0;
  let childId = `${targetPoId}-CD-${index + 1}`;
  while (state.pos.has(childId)) {
    index += 1;
    childId = `${targetPoId}-CD-${index + 1}`;
  }
  return { childId, index: index + 1 };
}

/** `receive_cross_dock` operation. */
export function receiveCrossDock(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const grnId = readNonEmptyString(request, "grn_id");
  const spoId = readNonEmptyString(request, "spo_id");
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);
  const targetPoId = readNonEmptyString(request, "target_po_id");

  if (state.grnIds.has(grnId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Goods-received note '${grnId}' already exists`);
  }
  const spo = requireSupplierPo(state, spoId);
  if (!RECEIVABLE_STATUSES.includes(spo.status)) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Supplier purchase order '${spoId}' has status '${spo.status}' and cannot receive goods`,
    );
  }

  const targetPo = requireBackorderedPo(state, targetPoId);
  if (targetPo.status !== "BACKORDERED") {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${targetPoId}' has status '${targetPo.status}' and is not backordered`,
    );
  }
  if (targetPo.dc_id !== spo.dc_id) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${targetPoId}' belongs to DC '${targetPo.dc_id}', not '${spo.dc_id}'`,
    );
  }
  const matchingLines = targetPo.lines.filter((line) => line.sku_id === spo.sku_id);
  if (matchingLines.length !== 1) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `Purchase order '${targetPoId}' must have exactly one line for SKU '${spo.sku_id}' at DC '${spo.dc_id}'`,
    );
  }
  const targetLine = matchingLines[0];
  if (isLocationFrozen(state, spo.dc_id, spo.sku_id)) {
    throw new DomainError(
      ERROR_CODES.invalidState,
      `SKU '${spo.sku_id}' at DC '${spo.dc_id}' is frozen pending reconciliation`,
    );
  }

  const sku = requireSku(state, spo.sku_id);
  const pack = resolveSupplierPack(state, sku, spo.supplier_id);
  const quantityEach = convertToEach(pack, quantity, unit);
  if (quantityEach <= 0) {
    throw validationError("Cross-dock quantity must be positive");
  }

  const totalReceivedEach = ensureSafeIntegerProduct(
    spo.received_each + quantityEach,
    "total received quantity",
  );
  if (totalReceivedEach > spo.ordered_each) {
    throw new DomainError(
      ERROR_CODES.overReceipt,
      `Over-receipt rejected: received ${spo.received_each} + ${quantityEach} > ordered ${spo.ordered_each}`,
    );
  }
  if (quantityEach > targetLine.quantity_each) {
    throw new DomainError(
      ERROR_CODES.overReceipt,
      `Cross-dock rejected: quantity ${quantityEach} exceeds backordered line ${targetLine.quantity_each} of purchase order '${targetPoId}'`,
    );
  }

  const store = requireStore(state, targetPo.store_id);
  const targetSupplierId =
    supplierForPoSku(targetPo, spo.sku_id) ?? sku.supplier_id;
  const cost = ensureSafeIntegerProduct(quantityEach * targetPo.unit_price, "cross-dock cost");
  assertCreditHeadroom(state, store.store_id, targetSupplierId, cost);

  const isFullCrossDock = quantityEach === targetLine.quantity_each;

  // Pre-allocate both movement ids so the commit below cannot fail.
  const inboundId = generateMovementId(state, `GRN:${grnId}`);
  const stagedId = generateMovementId(state, `CROSS_DOCK:${grnId}`);

  // Commit.
  const inboundDock = inboundDockBucket(spo.dc_id);
  const outboundStaging = outboundStagingBucket(spo.dc_id);
  appendMovement(state, {
    movement_id: inboundId,
    from_bucket: EXTERNAL_VENDOR,
    to_bucket: inboundDock,
    sku_id: spo.sku_id,
    quantity_each: quantityEach,
  });
  appendMovement(state, {
    movement_id: stagedId,
    from_bucket: inboundDock,
    to_bucket: outboundStaging,
    sku_id: spo.sku_id,
    quantity_each: quantityEach,
  });

  state.grnIds.add(grnId);
  spo.received_each = totalReceivedEach;
  spo.status = totalReceivedEach === spo.ordered_each ? "RECEIVED" : "PARTIALLY_RECEIVED";
  chargeCredit(state, store.store_id, targetSupplierId, cost);

  let stagedPoId: string;
  let remainingBackorderEach: number;
  if (isFullCrossDock) {
    targetPo.status = "STAGED";
    targetPo.staged_po_id = targetPo.po_id;
    targetPo.remaining_backorder_each = 0;
    recordPoCharge(targetPo, targetSupplierId, cost);
    stagedPoId = targetPo.po_id;
    remainingBackorderEach = 0;
  } else {
    const { childId, index } = nextChildId(state, targetPo.po_id);
    const remaining = targetLine.quantity_each - quantityEach;
    targetLine.quantity_each = remaining;
    targetPo.status = "BACKORDERED";
    targetPo.total_cost =
      remaining > 0
        ? ensureSafeIntegerProduct(remaining * targetPo.unit_price, "backorder cost")
        : 0;
    targetPo.staged_po_id = childId;
    targetPo.remaining_backorder_each = remaining;

    const split = splitSupplierLinesFor(targetPo.supplier_lines, spo.sku_id, quantityEach);
    if (targetPo.supplier_lines !== undefined) {
      targetPo.supplier_lines = split.remaining;
    }
    const childLines: PoLine[] = [{ sku_id: spo.sku_id, quantity_each: quantityEach }];
    const child: PoRecord = {
      po_id: childId,
      store_id: targetPo.store_id,
      dc_id: targetPo.dc_id,
      status: "STAGED",
      total_cost: cost,
      unit_price: targetPo.unit_price,
      lines: childLines,
      supplier_lines:
        split.taken.length > 0
          ? split.taken
          : [{ supplier_id: targetSupplierId, sku_id: spo.sku_id, quantity_each: quantityEach }],
    };
    recordPoCharge(child, targetSupplierId, cost);
    state.pos.set(childId, child);
    state.crossDockCounters.set(targetPo.po_id, index);
    stagedPoId = childId;
    remainingBackorderEach = remaining;
  }

  appendOutboxEvent(state, {
    event_type: "PO_STAGED",
    entity_id: stagedPoId,
    store_id: targetPo.store_id,
    dc_id: spo.dc_id,
    sku_id: spo.sku_id,
    quantity_each: quantityEach,
    amount: cost,
  });

  return {
    grn_id: grnId,
    spo_id: spo.spo_id,
    dc_id: spo.dc_id,
    sku_id: spo.sku_id,
    target_po_id: targetPo.po_id,
    staged_po_id: stagedPoId,
    staged_each: quantityEach,
    remaining_backorder_each: remainingBackorderEach,
    spo_status: spo.status,
  };
}
