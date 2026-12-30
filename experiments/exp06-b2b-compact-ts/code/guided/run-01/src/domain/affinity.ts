/**
 * Store-to-DC affinity priority lists used by `submit_po` when `dc_id` is
 * omitted.
 */

import type { AppState } from "../state.ts";
import { readArray, readNonEmptyString, validationError } from "../validation.ts";
import { requireDc, requireStore } from "./registry.ts";

/** `set_store_dc_affinity` operation. */
export function setStoreDcAffinity(
  state: AppState,
  request: Record<string, unknown>,
): Record<string, unknown> {
  const storeId = readNonEmptyString(request, "store_id");
  const rawPriority = readArray(request, "dc_priority");
  if (rawPriority.length === 0) {
    throw validationError("'dc_priority' must be a non-empty array");
  }
  const store = requireStore(state, storeId);

  const seen = new Set<string>();
  const priority: string[] = [];
  for (let index = 0; index < rawPriority.length; index += 1) {
    const entry = rawPriority[index];
    if (typeof entry !== "string" || entry.trim().length === 0) {
      throw validationError(`'dc_priority[${index}]' must be a non-empty string`);
    }
    if (seen.has(entry)) {
      throw validationError(`'dc_priority' contains duplicate DC '${entry}'`);
    }
    seen.add(entry);
    const dc = requireDc(state, entry);
    priority.push(dc.dc_id);
  }

  state.storeDcAffinity.set(store.store_id, priority);
  return { store_id: store.store_id, dc_priority: [...priority] };
}

/** Ordered affinity list for a store, or `undefined` when none is configured. */
export function getStoreDcPriority(state: AppState, storeId: string): string[] | undefined {
  const priority = state.storeDcAffinity.get(storeId);
  return priority === undefined ? undefined : [...priority];
}
