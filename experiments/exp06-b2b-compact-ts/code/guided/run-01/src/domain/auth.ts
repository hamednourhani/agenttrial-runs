/**
 * Cross-cutting actor authorization for every mutating operation.
 *
 * Every mutating request may carry an optional `actor` of the shape
 * `{"type": "STORE" | "SUPPLIER" | "WMS" | "ADMIN" | "SYSTEM", "id": str}`.
 * An omitted or `null` actor defaults to `SYSTEM` (full backward
 * compatibility). Authorization is evaluated before the owning handler runs,
 * so an unauthorized request can never touch state, credit or the ledger.
 */

import { DomainError, ERROR_CODES } from "../protocol.ts";
import type { AppState } from "../state.ts";
import { asObject, validationError } from "../validation.ts";

export const ACTOR_TYPES = ["STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM"] as const;
export type ActorType = (typeof ACTOR_TYPES)[number];

export interface Actor {
  type: ActorType;
  id: string;
}

/** Operations a `WMS` actor may call. */
const WMS_OPS: ReadonlySet<string> = new Set([
  "ingest_wms_dispatch",
  "ingest_store_receipt",
  "stock_in",
  "stock_out",
  "receive_lot",
  "quarantine_expired_lots",
  "initiate_dc_transfer",
  "complete_dc_transfer",
]);

/** Operations a `STORE` actor may call (only for its own store). */
const STORE_OPS: ReadonlySet<string> = new Set([
  "submit_po",
  "reserve_fefo_po",
  "cancel_po",
  "amend_po",
  "ingest_store_receipt",
  "create_rma",
  "report_store_consumption",
]);

/** Operations a `SUPPLIER` actor may call (only for its own supplier id). */
const SUPPLIER_OPS: ReadonlySet<string> = new Set([
  "create_supplier_po",
  "acknowledge_supplier_po",
  "receive_supplier_goods",
  "receive_cross_dock",
  "vmi_replenish",
]);

function forbidden(actor: Actor, op: string): DomainError {
  return new DomainError(
    ERROR_CODES.forbidden,
    `Actor '${actor.type}:${actor.id}' is not permitted to perform '${op}'`,
  );
}

/** Reads the optional `actor` field; omitted/null defaults to `SYSTEM`. */
export function readActor(request: Record<string, unknown>): Actor {
  const raw = request["actor"];
  if (raw === undefined || raw === null) {
    return { type: "SYSTEM", id: "SYSTEM" };
  }
  const obj = asObject(raw, "actor");
  const type = obj["type"];
  if (typeof type !== "string" || !(ACTOR_TYPES as readonly string[]).includes(type)) {
    throw validationError(`'actor.type' must be one of ${ACTOR_TYPES.join(", ")}`);
  }
  const id = obj["id"];
  if (typeof id !== "string" || id.trim().length === 0) {
    throw validationError("'actor.id' must be a non-empty string");
  }
  return { type: type as ActorType, id };
}

/**
 * Requires an `ADMIN` or `SYSTEM` actor (omitted/`null` actor = `SYSTEM`).
 * Used by operations that are not open to STORE/SUPPLIER/WMS actors at all.
 */
export function requireAdminOrSystemActor(
  request: Record<string, unknown>,
  op: string,
): Actor {
  const actor = readActor(request);
  if (actor.type !== "ADMIN" && actor.type !== "SYSTEM") {
    throw forbidden(actor, op);
  }
  return actor;
}

/** A non-empty string field, or `null` when absent / not a usable string. */
function idField(obj: Record<string, unknown>, field: string): string | null {
  const value = obj[field];
  if (typeof value !== "string" || value.trim().length === 0) {
    return null;
  }
  return value;
}

function poStoreId(state: AppState, request: Record<string, unknown>): string | null {
  const poId = idField(request, "po_id");
  if (poId === null) {
    return null;
  }
  return state.pos.get(poId)?.store_id ?? null;
}

function spoSupplierId(state: AppState, request: Record<string, unknown>): string | null {
  const spoId = idField(request, "spo_id");
  if (spoId === null) {
    return null;
  }
  return state.supplierPos.get(spoId)?.supplier_id ?? null;
}

/** Candidate target store ids a `STORE` actor's id may match. */
function storeTargets(
  state: AppState,
  op: string,
  request: Record<string, unknown>,
): string[] {
  const targets: string[] = [];
  const push = (value: string | null): void => {
    if (value !== null) {
      targets.push(value);
    }
  };
  switch (op) {
    case "submit_po":
    case "reserve_fefo_po":
    case "create_rma":
    case "report_store_consumption":
      push(idField(request, "store_id"));
      break;
    case "cancel_po":
    case "amend_po":
    case "ingest_store_receipt":
      push(poStoreId(state, request));
      break;
    default:
      break;
  }
  return targets;
}

/** Candidate target supplier ids a `SUPPLIER` actor's id may match. */
function supplierTargets(
  state: AppState,
  op: string,
  request: Record<string, unknown>,
): string[] {
  const targets: string[] = [];
  const push = (value: string | null): void => {
    if (value !== null) {
      targets.push(value);
    }
  };
  switch (op) {
    case "create_supplier_po":
    case "vmi_replenish":
      push(idField(request, "supplier_id"));
      break;
    case "acknowledge_supplier_po":
    case "receive_supplier_goods":
      push(spoSupplierId(state, request));
      break;
    case "receive_cross_dock":
      push(idField(request, "supplier_id"));
      push(spoSupplierId(state, request));
      break;
    default:
      break;
  }
  return targets;
}

/**
 * Authorizes one mutating request. Throws a `FORBIDDEN` domain error on
 * denial and a `VALIDATION_ERROR` when the actor shape itself is invalid.
 *
 * When a STORE/SUPPLIER request does not carry a resolvable target id (for
 * example a missing `po_id`), authorization defers to the owning handler,
 * which rejects the request before touching any state.
 */
export function authorizeOperation(
  state: AppState,
  op: string,
  request: Record<string, unknown>,
): void {
  const actor = readActor(request);

  if (actor.type === "SYSTEM" || actor.type === "ADMIN") {
    return;
  }

  if (actor.type === "WMS") {
    if (!WMS_OPS.has(op)) {
      throw forbidden(actor, op);
    }
    return;
  }

  if (actor.type === "STORE") {
    if (!STORE_OPS.has(op)) {
      throw forbidden(actor, op);
    }
    const targets = storeTargets(state, op, request);
    if (targets.length === 0) {
      return;
    }
    if (!targets.includes(actor.id)) {
      throw forbidden(actor, op);
    }
    return;
  }

  // SUPPLIER
  if (!SUPPLIER_OPS.has(op)) {
    throw forbidden(actor, op);
  }
  const targets = supplierTargets(state, op, request);
  if (targets.length === 0) {
    return;
  }
  if (!targets.includes(actor.id)) {
    throw forbidden(actor, op);
  }
}
