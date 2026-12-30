/**
 * Cross-echelon Available-to-Promise (ATP) queries. Strictly read-only: they
 * read the materialized ledger balances plus the lot, supplier-PO, inter-DC
 * transfer and backordered-PO records, and never mutate any state.
 *
 * When `as_of_date` is supplied, stock sitting in expired lots
 * (`expiry_date <= as_of_date`) is excluded from `available_each` and from the
 * returned `lots` list, so callers never see phantom availability.
 *
 * `get_cross_dock_atp` reports the same figures alongside the two cross-dock
 * buckets (`OUTBOUND_STAGING` and `INBOUND_DOCK`), which are deliberately kept
 * out of `net_atp_each`: staged stock is already committed to a store PO and
 * inbound-dock stock is transient pass-through.
 */

import type { AppState, LotRecord } from "../state.ts";
import { readNonEmptyString } from "../validation.ts";
import {
  availableBucket,
  inboundDockBucket,
  outboundStagingBucket,
  reservedBucket,
} from "./buckets.ts";
import { resolveOptionalAsOfDate, resolveRequiredAsOfDate } from "./clock.ts";
import { compareIds, compareIsoDates } from "./dates.ts";
import { getBucketBalance } from "./ledger.ts";
import { isLotExpired, lotsAt } from "./lots.ts";
import { requireDc, requireSku } from "./registry.ts";

const INBOUND_PO_STATUSES: readonly string[] = [
  "CREATED",
  "ACKNOWLEDGED",
  "PARTIALLY_RECEIVED",
];

export interface AtpCore {
  availableEach: number;
  reservedEach: number;
  inboundPoEach: number;
  inTransitInEach: number;
  backorderedEach: number;
  netAtpEach: number;
  visibleLots: LotRecord[];
}

/**
 * Shared ATP synthesis for one `(dc_id, sku_id)` location. `asOfDate` of `null`
 * means "no expiry filter" (every lot counts in full).
 */
export function computeAtpCore(
  state: AppState,
  dcId: string,
  skuId: string,
  asOfDate: string | null,
): AtpCore {
  const locationLots = lotsAt(state, dcId, skuId);

  // Materialized AVAILABLE, less the still-available stock of expired lots.
  let availableEach = getBucketBalance(state, availableBucket(dcId), skuId);
  if (asOfDate !== null) {
    for (const lot of locationLots) {
      if (lot.available_each > 0 && isLotExpired(lot.expiry_date, asOfDate)) {
        availableEach -= lot.available_each;
      }
    }
  }
  const reservedEach = getBucketBalance(state, reservedBucket(dcId), skuId);

  // Open supplier POs still inbound to this DC for this SKU.
  let inboundPoEach = 0;
  for (const spo of state.supplierPos.values()) {
    if (spo.dc_id !== dcId || spo.sku_id !== skuId) {
      continue;
    }
    if (!INBOUND_PO_STATUSES.includes(spo.status)) {
      continue;
    }
    inboundPoEach += spo.ordered_each - spo.received_each;
  }

  // Inter-DC transfers already dispatched towards this DC.
  let inTransitInEach = 0;
  for (const transfer of state.transfers.values()) {
    if (transfer.to_dc_id !== dcId || transfer.sku_id !== skuId) {
      continue;
    }
    if (transfer.status !== "IN_TRANSIT") {
      continue;
    }
    inTransitInEach += transfer.quantity_each;
  }

  // Backordered demand (root or child POs) recorded at this DC for this SKU.
  let backorderedEach = 0;
  for (const po of state.pos.values()) {
    if (po.dc_id !== dcId || po.status !== "BACKORDERED") {
      continue;
    }
    for (const line of po.lines) {
      if (line.sku_id === skuId) {
        backorderedEach += line.quantity_each;
      }
    }
  }

  const visibleLots: LotRecord[] = locationLots
    .filter(
      (lot) =>
        lot.available_each > 0 &&
        (asOfDate === null || !isLotExpired(lot.expiry_date, asOfDate)),
    )
    .sort((left, right) => {
      const byExpiry = compareIsoDates(left.expiry_date, right.expiry_date);
      if (byExpiry !== 0) {
        return byExpiry;
      }
      return compareIds(left.lot_id, right.lot_id);
    });

  return {
    availableEach,
    reservedEach,
    inboundPoEach,
    inTransitInEach,
    backorderedEach,
    netAtpEach: availableEach + inboundPoEach + inTransitInEach - backorderedEach,
    visibleLots,
  };
}

/** `get_atp` operation. */
export function getAtp(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  // Explicit as_of_date wins; otherwise fall back to the business clock, and
  // when the clock is unset keep the legacy no-expiry-filter behaviour.
  const asOfDate = resolveOptionalAsOfDate(state, request);

  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const core = computeAtpCore(state, dc.dc_id, sku.sku_id, asOfDate);

  return {
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    available_each: core.availableEach,
    reserved_each: core.reservedEach,
    inbound_po_each: core.inboundPoEach,
    in_transit_in_each: core.inTransitInEach,
    backordered_each: core.backorderedEach,
    net_atp_each: core.netAtpEach,
    lots: core.visibleLots.map((lot) => ({
      lot_id: lot.lot_id,
      expiry_date: lot.expiry_date,
      available_each: lot.available_each,
    })),
  };
}

/** `get_cross_dock_atp` operation: ATP plus the cross-dock bucket balances. */
export function getCrossDockAtp(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const dcId = readNonEmptyString(request, "dc_id");
  const skuId = readNonEmptyString(request, "sku_id");
  const asOfDate = resolveRequiredAsOfDate(state, request);

  const dc = requireDc(state, dcId);
  const sku = requireSku(state, skuId);
  const core = computeAtpCore(state, dc.dc_id, sku.sku_id, asOfDate);

  return {
    dc_id: dc.dc_id,
    sku_id: sku.sku_id,
    as_of_date: asOfDate,
    available_each: core.availableEach,
    staged_each: getBucketBalance(state, outboundStagingBucket(dc.dc_id), sku.sku_id),
    inbound_dock_each: getBucketBalance(state, inboundDockBucket(dc.dc_id), sku.sku_id),
    net_atp_each: core.netAtpEach,
  };
}
