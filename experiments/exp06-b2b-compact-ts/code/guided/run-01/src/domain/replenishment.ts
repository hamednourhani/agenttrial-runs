/**
 * Store replenishment purchase order submission.
 *
 * A PO is validated in full (master data, frozen locations, credit,
 * availability/eligibility) before any state is touched, then committed in one
 * atomic step. Reservations move stock from `DC:<dc>:AVAILABLE` into
 * `DC:<dc>:RESERVED`; store credit is consumed only for immediately reserved
 * quantities.
 *
 * Without `dc_id` the store's affinity priority list selects the DC. With
 * `allow_split: true` a partially available order splits into an immediate
 * `"<po_id>-A"` (RESERVED) child and a `"<po_id>-B"` (BACKORDERED) child under
 * a `SPLIT` root PO.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, DistributionCenter, PoLine, PoRecord, SupplierLine } from "../state.ts";
import {
  asObject,
  ensureSafeIntegerProduct,
  readArray,
  readNonEmptyString,
  readOptionalBoolean,
  readStrictInteger,
  validationError,
} from "../validation.ts";
import { getStoreDcPriority } from "./affinity.ts";
import { availableBucket, reservedBucket } from "./buckets.ts";
import { readOptionalTtlExpiresAt } from "./clock.ts";
import {
  assertCreditHeadroom,
  buildSupplierCharges,
  chargeCredit,
} from "./credit.ts";
import { isLocationFrozen } from "./freeze.ts";
import { appendMovement, generateMovementId, getBucketBalance } from "./ledger.ts";
import { orderMultipleFor, requireExactMultiple } from "./order_rules.ts";
import { requireDc, requireSku, requireStore } from "./registry.ts";
import { appendOutboxEvent, poEventSkuId } from "./outbox.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { readOptionalSupplierId, resolveSupplierPack } from "./vendor_packs.ts";

function poResponse(po: PoRecord): Record<string, unknown> {
  const response: Record<string, unknown> = {
    po_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    status: po.status,
    total_cost: po.total_cost,
    lines: po.lines.map((line) => ({ sku_id: line.sku_id, quantity_each: line.quantity_each })),
  };
  if (po.children !== undefined) {
    response["children"] = [...po.children];
  }
  return response;
}

/** Floors a raw fulfillable quantity down to a whole order-multiple amount. */
function immediateReservableEach(rawImmediate: number, multiple: number): number {
  return Math.floor(rawImmediate / multiple) * multiple;
}

function frozenError(dcId: string, skuId: string): DomainError {
  return new DomainError(
    ERROR_CODES.invalidState,
    `SKU '${skuId}' at DC '${dcId}' is frozen pending reconciliation`,
  );
}

function anyLineFrozen(
  state: AppState,
  dcId: string,
  lines: readonly PoLine[],
): boolean {
  for (const line of lines) {
    if (isLocationFrozen(state, dcId, line.sku_id)) {
      return true;
    }
  }
  return false;
}

/** Sums `quantity_each * unit_price` per supplier, preserving first-seen order. */
function supplierCosts(lines: readonly SupplierLine[], unitPrice: number): Map<string, number> {
  const costs = new Map<string, number>();
  for (const line of lines) {
    const lineCost = ensureSafeIntegerProduct(line.quantity_each * unitPrice, "line cost");
    costs.set(
      line.supplier_id,
      ensureSafeIntegerProduct((costs.get(line.supplier_id) ?? 0) + lineCost, "supplier cost"),
    );
  }
  return costs;
}

/**
 * Spreads a per-SKU quantity target back across the requested supplier
 * breakdown, consuming each SKU's supplier entries in first-seen order.
 */
function supplierBreakdown(
  requestedLines: readonly SupplierLine[],
  targetBySku: Map<string, number>,
): SupplierLine[] {
  const remaining = new Map<string, number>(targetBySku);
  const result: SupplierLine[] = [];
  for (const entry of requestedLines) {
    const remainingForSku = remaining.get(entry.sku_id) ?? 0;
    const take = Math.min(entry.quantity_each, Math.max(0, remainingForSku));
    if (take <= 0) {
      continue;
    }
    remaining.set(entry.sku_id, remainingForSku - take);
    result.push({ supplier_id: entry.supplier_id, sku_id: entry.sku_id, quantity_each: take });
  }
  return result;
}

/** Charges every touched `(store, supplier)` credit bucket. */
function chargeSuppliers(
  state: AppState,
  storeId: string,
  costs: Map<string, number>,
): void {
  for (const [supplierId, cost] of costs.entries()) {
    chargeCredit(state, storeId, supplierId, cost);
  }
}

/** Reserves every line at a DC, appending one movement per line. */
function reserveLines(
  state: AppState,
  poId: string,
  dcId: string,
  lines: readonly PoLine[],
): void {
  const available = availableBucket(dcId);
  const reserved = reservedBucket(dcId);
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    const movementId = generateMovementId(state, `PO:${poId}:${index + 1}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: available,
      to_bucket: reserved,
      sku_id: line.sku_id,
      quantity_each: line.quantity_each,
    });
  }
}

/**
 * Picks a DC from the store's affinity list.
 * - All-or-nothing: first non-frozen DC where every line is fully available.
 * - Split: non-frozen DC with the largest immediately fulfillable total Each
 *   (ties broken by priority order).
 */
function selectAffinityDc(
  state: AppState,
  priority: readonly string[],
  lines: readonly PoLine[],
  allowSplit: boolean,
): DistributionCenter {
  let best: DistributionCenter | null = null;
  let bestImmediate = -1;

  for (const candidateId of priority) {
    const dc = state.dcs.get(candidateId);
    if (dc === undefined) {
      continue;
    }
    if (anyLineFrozen(state, dc.dc_id, lines)) {
      continue;
    }
    const available = availableBucket(dc.dc_id);

    if (!allowSplit) {
      let fulfillable = true;
      for (const line of lines) {
        if (getBucketBalance(state, available, line.sku_id) < line.quantity_each) {
          fulfillable = false;
          break;
        }
      }
      if (fulfillable) {
        return dc;
      }
      continue;
    }

    let immediateTotal = 0;
    for (const line of lines) {
      const onHand = getBucketBalance(state, available, line.sku_id);
      immediateTotal += immediateReservableEach(
        Math.min(Math.max(0, onHand), line.quantity_each),
        orderMultipleFor(state, line.sku_id),
      );
    }
    if (immediateTotal > bestImmediate) {
      bestImmediate = immediateTotal;
      best = dc;
    }
  }

  if (allowSplit) {
    if (best === null) {
      throw new DomainError(
        ERROR_CODES.insufficientStock,
        "No eligible non-frozen DC exists for this store's affinity list",
      );
    }
    return best;
  }
  throw new DomainError(
    ERROR_CODES.insufficientStock,
    "No eligible DC can fulfill the order in full",
  );
}

/** `submit_po` operation. */
export function submitPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const poId = readNonEmptyString(request, "po_id");
  const storeId = readNonEmptyString(request, "store_id");
  const rawDcId = request["dc_id"];
  const explicitDcId =
    rawDcId === undefined || rawDcId === null
      ? null
      : readNonEmptyString(request, "dc_id");
  const unitPrice = readStrictInteger(request, "unit_price", 0);
  const allowSplit = readOptionalBoolean(request, "allow_split", false);
  const expiresAt = readOptionalTtlExpiresAt(state, request);
  const rawLines = readArray(request, "lines");
  if (rawLines.length === 0) {
    throw validationError("'lines' must be a non-empty array");
  }
  if (state.pos.has(poId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Purchase order '${poId}' already exists`);
  }
  const store = requireStore(state, storeId);

  // Credit tracks the supplier of each requested line, while PO lines are
  // aggregated per SKU (preserving first-seen order) for reporting.
  const requestedLines = new Map<string, SupplierLine>();
  const aggregated = new Map<string, number>();
  for (let index = 0; index < rawLines.length; index += 1) {
    const lineObject = asObject(rawLines[index], `lines[${index}]`);
    const skuId = readNonEmptyString(lineObject, "sku_id");
    const supplierId = readOptionalSupplierId(lineObject);
    const quantity = readStrictInteger(lineObject, "quantity", 1);
    const unit = readUnit(lineObject);
    const sku = requireSku(state, skuId);
    const pack = resolveSupplierPack(state, sku, supplierId);
    const quantityEach = convertToEach(pack, quantity, unit);
    aggregated.set(
      sku.sku_id,
      ensureSafeIntegerProduct((aggregated.get(sku.sku_id) ?? 0) + quantityEach, "line quantity"),
    );
    const key = JSON.stringify([sku.sku_id, pack.supplier_id]);
    const existing = requestedLines.get(key);
    if (existing === undefined) {
      requestedLines.set(key, {
        supplier_id: pack.supplier_id,
        sku_id: sku.sku_id,
        quantity_each: quantityEach,
      });
    } else {
      existing.quantity_each = ensureSafeIntegerProduct(
        existing.quantity_each + quantityEach,
        "line quantity",
      );
    }
  }

  const lines: PoLine[] = [];
  const quantityBySku = new Map<string, number>();
  let totalQuantityEach = 0;
  for (const [skuId, quantityEach] of aggregated.entries()) {
    lines.push({ sku_id: skuId, quantity_each: quantityEach });
    quantityBySku.set(skuId, quantityEach);
    totalQuantityEach = ensureSafeIntegerProduct(totalQuantityEach + quantityEach, "total quantity");
  }
  // Order multiples apply to the aggregated quantity per SKU.
  for (const [skuId, quantityEach] of quantityBySku.entries()) {
    requireExactMultiple(
      quantityEach,
      orderMultipleFor(state, skuId),
      `Aggregated quantity for SKU '${skuId}'`,
    );
  }
  const totalCost = ensureSafeIntegerProduct(totalQuantityEach * unitPrice, "total cost");
  const requestedSupplierLines: SupplierLine[] = [...requestedLines.values()];
  const requestedCostBySupplier = supplierCosts(requestedSupplierLines, unitPrice);

  // Resolve the target DC: explicit when supplied, otherwise affinity routing.
  let dc: DistributionCenter;
  if (explicitDcId !== null) {
    dc = requireDc(state, explicitDcId);
  } else {
    const priority = getStoreDcPriority(state, store.store_id);
    if (priority === undefined) {
      throw validationError(`Store '${store.store_id}' has no DC affinity configured`);
    }
    dc = selectAffinityDc(state, priority, lines, allowSplit);
  }

  // Frozen locations reject atomically.
  for (const line of lines) {
    if (isLocationFrozen(state, dc.dc_id, line.sku_id)) {
      throw frozenError(dc.dc_id, line.sku_id);
    }
  }

  // Credit invariant: every touched supplier bucket is checked atomically
  // against the full requested order cost before anything is charged.
  for (const [supplierId, cost] of requestedCostBySupplier.entries()) {
    assertCreditHeadroom(state, store.store_id, supplierId, cost);
  }

  const available = availableBucket(dc.dc_id);

  // All-or-nothing path.
  if (!allowSplit) {
    for (const line of lines) {
      const onHand = getBucketBalance(state, available, line.sku_id);
      if (onHand < line.quantity_each) {
        throw new DomainError(
          ERROR_CODES.insufficientStock,
          `Bucket '${available}' holds ${onHand} each of SKU '${line.sku_id}', need ${line.quantity_each}`,
        );
      }
    }
    reserveLines(state, poId, dc.dc_id, lines);
    chargeSuppliers(state, store.store_id, requestedCostBySupplier);
    const po: PoRecord = {
      po_id: poId,
      store_id: store.store_id,
      dc_id: dc.dc_id,
      status: "RESERVED",
      total_cost: totalCost,
      unit_price: unitPrice,
      lines,
    };
    const charges = buildSupplierCharges(requestedCostBySupplier);
    if (charges !== undefined) {
      po.supplier_charges = charges;
    }
    if (requestedSupplierLines.length > 0) {
      po.supplier_lines = requestedSupplierLines;
    }
    if (expiresAt !== null) {
      po.expires_at = expiresAt;
    }
    state.pos.set(poId, po);
    appendOutboxEvent(state, {
      event_type: "PO_RESERVED",
      entity_id: po.po_id,
      store_id: po.store_id,
      dc_id: po.dc_id,
      sku_id: poEventSkuId(po),
      quantity_each: totalQuantityEach,
      amount: totalCost,
    });
    return poResponse(po);
  }

  // Split-capable path: compute immediate vs backordered quantities per SKU.
  const immediateLines: PoLine[] = [];
  const backorderLines: PoLine[] = [];
  const immediateBySku = new Map<string, number>();
  const backorderBySku = new Map<string, number>();
  let immediateQuantityEach = 0;
  let backorderQuantityEach = 0;
  for (const line of lines) {
    const onHand = getBucketBalance(state, available, line.sku_id);
    const mult = orderMultipleFor(state, line.sku_id);
    const rawImmediate = Math.min(Math.max(0, onHand), line.quantity_each);
    const immediate = immediateReservableEach(rawImmediate, mult);
    const shortfall = line.quantity_each - immediate;
    if (immediate > 0) {
      immediateLines.push({ sku_id: line.sku_id, quantity_each: immediate });
      immediateBySku.set(line.sku_id, immediate);
    }
    if (shortfall > 0) {
      backorderLines.push({ sku_id: line.sku_id, quantity_each: shortfall });
      backorderBySku.set(line.sku_id, shortfall);
    }
    immediateQuantityEach += immediate;
    backorderQuantityEach += shortfall;
  }
  const immediateCost = ensureSafeIntegerProduct(immediateQuantityEach * unitPrice, "immediate cost");
  const backorderCost = ensureSafeIntegerProduct(backorderQuantityEach * unitPrice, "backorder cost");
  const immediateSupplierLines = supplierBreakdown(requestedSupplierLines, immediateBySku);
  const backorderSupplierLines = supplierBreakdown(requestedSupplierLines, backorderBySku);
  const immediateCostBySupplier = supplierCosts(immediateSupplierLines, unitPrice);

  // Full availability: single RESERVED PO reserving everything.
  if (backorderQuantityEach === 0) {
    reserveLines(state, poId, dc.dc_id, lines);
    chargeSuppliers(state, store.store_id, requestedCostBySupplier);
    const po: PoRecord = {
      po_id: poId,
      store_id: store.store_id,
      dc_id: dc.dc_id,
      status: "RESERVED",
      total_cost: totalCost,
      unit_price: unitPrice,
      lines,
    };
    const charges = buildSupplierCharges(requestedCostBySupplier);
    if (charges !== undefined) {
      po.supplier_charges = charges;
    }
    if (requestedSupplierLines.length > 0) {
      po.supplier_lines = requestedSupplierLines;
    }
    if (expiresAt !== null) {
      po.expires_at = expiresAt;
    }
    state.pos.set(poId, po);
    appendOutboxEvent(state, {
      event_type: "PO_RESERVED",
      entity_id: po.po_id,
      store_id: po.store_id,
      dc_id: po.dc_id,
      sku_id: poEventSkuId(po),
      quantity_each: totalQuantityEach,
      amount: totalCost,
    });
    return poResponse(po);
  }

  // Zero availability: single BACKORDERED PO with no ledger or credit effects.
  if (immediateQuantityEach === 0) {
    const po: PoRecord = {
      po_id: poId,
      store_id: store.store_id,
      dc_id: dc.dc_id,
      status: "BACKORDERED",
      total_cost: 0,
      unit_price: unitPrice,
      lines,
    };
    if (requestedSupplierLines.length > 0) {
      po.supplier_lines = requestedSupplierLines;
    }
    state.pos.set(poId, po);
    return poResponse(po);
  }

  // Partial availability: split into RESERVED child A and BACKORDERED child B.
  const childAId = `${poId}-A`;
  const childBId = `${poId}-B`;
  if (state.pos.has(childAId) || state.pos.has(childBId)) {
    throw new DomainError(
      ERROR_CODES.duplicateId,
      `Child purchase order for '${poId}' already exists`,
    );
  }
  reserveLines(state, childAId, dc.dc_id, immediateLines);
  chargeSuppliers(state, store.store_id, immediateCostBySupplier);

  const childA: PoRecord = {
    po_id: childAId,
    store_id: store.store_id,
    dc_id: dc.dc_id,
    status: "RESERVED",
    total_cost: immediateCost,
    unit_price: unitPrice,
    lines: immediateLines,
  };
  const immediateCharges = buildSupplierCharges(immediateCostBySupplier);
  if (immediateCharges !== undefined) {
    childA.supplier_charges = immediateCharges;
  }
  if (immediateSupplierLines.length > 0) {
    childA.supplier_lines = immediateSupplierLines;
  }
  if (expiresAt !== null) {
    childA.expires_at = expiresAt;
  }
  const childB: PoRecord = {
    po_id: childBId,
    store_id: store.store_id,
    dc_id: dc.dc_id,
    status: "BACKORDERED",
    total_cost: backorderCost,
    unit_price: unitPrice,
    lines: backorderLines,
  };
  if (backorderSupplierLines.length > 0) {
    childB.supplier_lines = backorderSupplierLines;
  }
  const root: PoRecord = {
    po_id: poId,
    store_id: store.store_id,
    dc_id: dc.dc_id,
    status: "SPLIT",
    total_cost: immediateCost,
    unit_price: unitPrice,
    lines,
    children: [childAId, childBId],
  };
  state.pos.set(childAId, childA);
  state.pos.set(childBId, childB);
  state.pos.set(poId, root);
  // Only the immediately reserved `-A` child is a PO_RESERVED transition.
  appendOutboxEvent(state, {
    event_type: "PO_RESERVED",
    entity_id: childA.po_id,
    store_id: childA.store_id,
    dc_id: childA.dc_id,
    sku_id: poEventSkuId(childA),
    quantity_each: immediateQuantityEach,
    amount: immediateCost,
  });
  return poResponse(root);
}

/** `get_po` operation. */
export function getPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const poId = readNonEmptyString(request, "po_id");
  const po = state.pos.get(poId);
  if (po === undefined) {
    throw new DomainError(ERROR_CODES.notFound, `Purchase order '${poId}' does not exist`);
  }
  return poResponse(po);
}
