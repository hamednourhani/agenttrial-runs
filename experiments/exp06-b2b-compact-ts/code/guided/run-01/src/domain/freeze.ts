/**
 * Frozen (dc_id, sku_id) locations: a location is frozen when ledger replay
 * diverges from its materialized balances, and stays frozen until its
 * projection is rebuilt.
 */

import type { AppState } from "../state.ts";

export function locationKey(dcId: string, skuId: string): string {
  return JSON.stringify([dcId, skuId]);
}

export function isLocationFrozen(state: AppState, dcId: string, skuId: string): boolean {
  return state.frozenLocations.has(locationKey(dcId, skuId));
}

export function freezeLocation(state: AppState, dcId: string, skuId: string): void {
  state.frozenLocations.add(locationKey(dcId, skuId));
}

export function unfreezeLocation(state: AppState, dcId: string, skuId: string): void {
  state.frozenLocations.delete(locationKey(dcId, skuId));
}
