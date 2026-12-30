/**
 * Batch & FEFO lot management for DC inventory.
 *
 * Lots are the expiry-tracked subset of a DC's on-hand stock: every lot lives
 * at a single `(dc_id, sku_id)` location and carries `available_each`,
 * `reserved_each` and `expired_each`. Receiving a lot and FEFO reservation both
 * append ordinary ledger movements, so the materialized balances stay in step
 * with the append-only ledger.
 *
 * Expiry rule: a lot is expired on `as_of_date` iff `expiry_date <= as_of_date`;
 * it is eligible for reservation iff `expiry_date > as_of_date`.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState, LotRecord, PoLine, PoRecord, SupplierLine } from "../state.ts";
import {
  ensureSafeIntegerProduct,
  readNonEmptyString,
  readStrictInteger,
} from "../validation.ts";
import {
  EXTERNAL_VENDOR,
  LOSS_EXPIRED,
  availableBucket,
  reservedBucket,
} from "./buckets.ts";
import { readOptionalTtlExpiresAt, resolveRequiredAsOfDate } from "./clock.ts";
import { assertCreditHeadroom, chargeCredit, recordPoCharge } from "./credit.ts";
import { compareIds, compareIsoDates, readIsoDate } from "./dates.ts";
import { isLocationFrozen } from "./freeze.ts";
import { appendMovement, generateMovementId } from "./ledger.ts";
import { orderMultipleFor, requireExactMultiple } from "./order_rules.ts";
import { requireDc, requireSku, requireStore } from "./registry.ts";
import { appendOutboxEvent } from "./outbox.ts";
import { convertToEach, readUnit } from "./uom.ts";
import { readOptionalSupplierId, resolveSupplierPack } from "./vendor_packs.ts";

function frozenError(dcId: string, skuId: string): DomainError {
  return new DomainError(
    ERROR_CODES.invalidState,
    `SKU '${skuId}' at DC '${dcId}' is frozen pending reconciliation`,
  );
}

/** Every lot recorded at a `(dc_id, sku_id)` location, in insertion order. */
export function lotsAt(state: AppState, dcId: string, skuId: string): LotRecord[] {
  const result: LotRecord[] = [];
  for (const lot of state.lots.values()) {
    if (lot.dc_id === dcId && lot.sku_id === skuId) {
      result.push(lot);
    }
  }
  return result;
}

/** A lot is expired on `asOfDate` iff `expiry_date <= asOfDate`. */
export function isLotExpired(expiryDate: string, asOfDate: string): boolean {
  return expiryDate <= asOfDate;
}

/** FEFO order: earliest expiry first, `lot_id` ascending on ties. */
export function compareFefo(left: LotRecord, right: LotRecord): number {
  const byExpiry = compareIsoDates(left.expiry_date, right.expiry_date);
  if (byExpiry !== 0) {
    return byExpiry;
  }
  return compareIds(left.lot_id, right.lot_id);
}

/** `receive_lot` operation: EXTERNAL_VENDOR -> DC:<dc>:AVAILABLE, tracked as a lot. */
export function receiveLot(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const lotId = readNonEmptyString(request, "lot_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const supplierId = readOptionalSupplierId(request);
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);
  const expiryDate = readIsoDate(request, "expiry_date");

  if (state.lots.has(lotId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Lot '${lotId}' already exists`);
  }
  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const pack = resolveSupplierPack(state, sku, supplierId);
  if (isLocationFrozen(state, dc.dc_id, sku.sku_id)) {
    throw frozenError(dc.dc_id, sku.sku_id);
  }
  const quantityEach = convertToEach(pack, quantity, unit);

  const movementId = generateMovementId(state, `LOT_RECEIVE:${lotId}`);
  appendMovement(state, {
    movement_id: movementId,
    from_bucket: EXTERNAL_VENDOR,
    to_bucket: availableBucket(dc.dc_id),
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
  });

  const lot: LotRecord = {
    lot_id: lotId,
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    expiry_date: expiryDate,
    available_each: quantityEach,
    reserved_each: 0,
    expired_each: 0,
  };
  state.lots.set(lotId, lot);
  return {
    lot_id: lot.lot_id,
    dc_id: lot.dc_id,
    sku_id: lot.sku_id,
    expiry_date: lot.expiry_date,
    available_each: lot.available_each,
    reserved_each: lot.reserved_each,
    expired_each: lot.expired_each,
  };
}

interface PlannedAllocation {
  lot: LotRecord;
  quantityEach: number;
}

/** `reserve_fefo_po` operation: reserve store PO stock from eligible lots, FEFO. */
export function reserveFefoPo(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const poId = readNonEmptyString(request, "po_id");
  const storeId = readNonEmptyString(request, "store_id");
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const requestedSupplierId = readOptionalSupplierId(request);
  const quantity = readStrictInteger(request, "quantity", 1);
  const unit = readUnit(request);
  const unitPrice = readStrictInteger(request, "unit_price", 0);
  const asOfDate = resolveRequiredAsOfDate(state, request);
  const expiresAt = readOptionalTtlExpiresAt(state, request);

  if (state.pos.has(poId)) {
    throw new DomainError(ERROR_CODES.duplicateId, `Purchase order '${poId}' already exists`);
  }
  const store = requireStore(state, storeId);
  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  if (isLocationFrozen(state, dc.dc_id, sku.sku_id)) {
    throw frozenError(dc.dc_id, sku.sku_id);
  }
  const pack = resolveSupplierPack(state, sku, requestedSupplierId);
  const supplierId = pack.supplier_id;
  const quantityEach = convertToEach(pack, quantity, unit);
  requireExactMultiple(
    quantityEach,
    orderMultipleFor(state, sku.sku_id),
    `Requested quantity for SKU '${sku.sku_id}'`,
  );
  const totalCost = ensureSafeIntegerProduct(quantityEach * unitPrice, "total cost");

  assertCreditHeadroom(state, store.store_id, supplierId, totalCost);

  // Plan the FEFO allocation across eligible (non-expired) lots only.
  const candidates = lotsAt(state, dc.dc_id, sku.sku_id)
    .filter((lot) => lot.available_each > 0 && !isLotExpired(lot.expiry_date, asOfDate))
    .sort(compareFefo);

  const planned: PlannedAllocation[] = [];
  let remainingEach = quantityEach;
  for (const lot of candidates) {
    if (remainingEach <= 0) {
      break;
    }
    const take = Math.min(lot.available_each, remainingEach);
    planned.push({ lot, quantityEach: take });
    remainingEach -= take;
  }
  if (remainingEach > 0) {
    let eligibleEach = 0;
    for (const lot of candidates) {
      eligibleEach += lot.available_each;
    }
    throw new DomainError(
      ERROR_CODES.insufficientStock,
      `Eligible lot stock for SKU '${sku.sku_id}' at DC '${dc.dc_id}' is ${eligibleEach} each, need ${quantityEach} (as of ${asOfDate})`,
    );
  }

  // Commit: one ledger movement and one lot adjustment per consumed lot.
  const available = availableBucket(dc.dc_id);
  const reserved = reservedBucket(dc.dc_id);
  for (let index = 0; index < planned.length; index += 1) {
    const allocation = planned[index];
    const movementId = generateMovementId(state, `FEFO:${poId}:${index + 1}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: available,
      to_bucket: reserved,
      sku_id: sku.sku_id,
      quantity_each: allocation.quantityEach,
    });
    allocation.lot.available_each -= allocation.quantityEach;
    allocation.lot.reserved_each += allocation.quantityEach;
  }
  chargeCredit(state, store.store_id, supplierId, totalCost);

  const lines: PoLine[] = [{ sku_id: sku.sku_id, quantity_each: quantityEach }];
  const supplierLines: SupplierLine[] = [
    { supplier_id: supplierId, sku_id: sku.sku_id, quantity_each: quantityEach },
  ];
  const po: PoRecord = {
    po_id: poId,
    store_id: store.store_id,
    dc_id: dc.dc_id,
    status: "RESERVED",
    total_cost: totalCost,
    unit_price: unitPrice,
    lines,
    supplier_lines: supplierLines,
    lot_allocations: planned.map((allocation) => ({
      lot_id: allocation.lot.lot_id,
      quantity_each: allocation.quantityEach,
    })),
  };
  recordPoCharge(po, supplierId, totalCost);
  if (expiresAt !== null) {
    po.expires_at = expiresAt;
  }
  state.pos.set(poId, po);
  appendOutboxEvent(state, {
    event_type: "PO_RESERVED",
    entity_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: sku.sku_id,
    quantity_each: quantityEach,
    amount: totalCost,
  });

  return {
    po_id: po.po_id,
    store_id: po.store_id,
    dc_id: po.dc_id,
    sku_id: sku.sku_id,
    status: po.status,
    total_cost: po.total_cost,
    quantity_each: quantityEach,
    lot_allocations: planned.map((allocation) => ({
      lot_id: allocation.lot.lot_id,
      expiry_date: allocation.lot.expiry_date,
      quantity_each: allocation.quantityEach,
    })),
  };
}

/** `quarantine_expired_lots` operation: expired lot stock -> LOSS:EXPIRED. */
export function quarantineExpiredLots(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const asOfDate = resolveRequiredAsOfDate(state, request);

  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);

  const expired = lotsAt(state, dc.dc_id, sku.sku_id)
    .filter((lot) => lot.available_each > 0 && isLotExpired(lot.expiry_date, asOfDate))
    .sort((left, right) => compareIds(left.lot_id, right.lot_id));

  const available = availableBucket(dc.dc_id);
  let quarantinedEach = 0;
  const lots: Record<string, unknown>[] = [];
  for (const lot of expired) {
    const movedEach = lot.available_each;
    const movementId = generateMovementId(state, `LOT_QUARANTINE:${lot.lot_id}`);
    appendMovement(state, {
      movement_id: movementId,
      from_bucket: available,
      to_bucket: LOSS_EXPIRED,
      sku_id: sku.sku_id,
      quantity_each: movedEach,
    });
    lot.available_each = 0;
    lot.expired_each += movedEach;
    quarantinedEach = ensureSafeIntegerProduct(quarantinedEach + movedEach, "quarantined quantity");
    lots.push({ lot_id: lot.lot_id, quarantined_each: movedEach });
  }

  return {
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    as_of_date: asOfDate,
    quarantined_each: quarantinedEach,
    lots,
  };
}
