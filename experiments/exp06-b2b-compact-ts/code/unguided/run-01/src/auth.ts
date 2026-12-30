// Task 09: cross-cutting actor permission enforcement.
//
// Every mutating operation accepts an optional `actor` field. When it is
// omitted (or null) the caller is treated as SYSTEM, which preserves full
// backward compatibility with earlier tasks. Authorization is evaluated
// before any handler runs, so an unauthorized call can never touch state,
// credit, or the ledger.

import {
  fail,
  isNonEmptyString,
  isPlainObject,
  purchaseOrders,
  supplierPos,
} from "./core.ts";

export const ACTOR_TYPE_VALUES: readonly string[] = [
  "STORE",
  "SUPPLIER",
  "WMS",
  "ADMIN",
  "SYSTEM",
];

export interface Actor {
  type: string;
  id: string;
}

// Operations that never mutate state: the actor shape is still validated when
// present, but no permission rule applies.
const READ_ONLY_OPS: ReadonlySet<string> = new Set([
  "convert_uom",
  "get_entity",
  "get_balance",
  "export_ledger",
  "get_po",
  "get_transfer",
  "get_atp",
  "get_cross_dock_atp",
  "get_clock",
  "get_supplier_credit",
  "get_outbox",
  "get_settlement",
]);

// Operations a STORE actor may perform, restricted to its own store.
const STORE_OPS: ReadonlySet<string> = new Set([
  "submit_po",
  "reserve_fefo_po",
  "cancel_po",
  "amend_po",
  "ingest_store_receipt",
  "create_rma",
  "report_store_consumption",
]);

// Operations a SUPPLIER actor may perform, restricted to its own supplier id.
const SUPPLIER_OPS: ReadonlySet<string> = new Set([
  "create_supplier_po",
  "acknowledge_supplier_po",
  "receive_supplier_goods",
  "receive_cross_dock",
  "vmi_replenish",
]);

// Operations a WMS actor may perform (no id scoping).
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

function actorId(v: unknown): string | null {
  return isNonEmptyString(v) ? v : null;
}

export function parseActor(req: Record<string, unknown>): Actor {
  const raw = req.actor;
  if (raw === undefined || raw === null) {
    return { type: "SYSTEM", id: "SYSTEM" };
  }
  if (!isPlainObject(raw)) {
    fail("VALIDATION_ERROR", "actor must be a JSON object");
  }
  const type = raw.type;
  if (typeof type !== "string" || !ACTOR_TYPE_VALUES.includes(type)) {
    fail(
      "VALIDATION_ERROR",
      `actor.type must be one of ${ACTOR_TYPE_VALUES.map((t) => `"${t}"`).join(", ")}`,
    );
  }
  const id = raw.id;
  if (!isNonEmptyString(id)) {
    fail("VALIDATION_ERROR", "actor.id must be a non-empty string");
  }
  return { type, id };
}

// Resolve the store a STORE-scoped operation targets. Returns null when the
// target store cannot be determined (missing id, unknown PO, ...).
function storeTargetFor(
  op: string,
  req: Record<string, unknown>,
): string | null {
  if (
    op === "submit_po" ||
    op === "reserve_fefo_po" ||
    op === "create_rma" ||
    op === "report_store_consumption"
  ) {
    return actorId(req.store_id);
  }
  if (op === "cancel_po" || op === "amend_po" || op === "ingest_store_receipt") {
    const po_id = actorId(req.po_id);
    if (po_id === null) {
      return null;
    }
    const po = purchaseOrders.get(po_id);
    return po ? po.store_id : null;
  }
  return null;
}

// Resolve the supplier a SUPPLIER-scoped operation targets. For SPO-driven
// operations the SPO's own supplier_id wins; the request's supplier_id is used
// as a fallback when the SPO cannot be resolved.
function supplierTargetFor(
  op: string,
  req: Record<string, unknown>,
): string | null {
  if (op === "create_supplier_po" || op === "vmi_replenish") {
    return actorId(req.supplier_id);
  }
  if (
    op === "acknowledge_supplier_po" ||
    op === "receive_supplier_goods" ||
    op === "receive_cross_dock"
  ) {
    const spo_id = actorId(req.spo_id);
    if (spo_id !== null) {
      const spo = supplierPos.get(spo_id);
      if (spo) {
        return spo.supplier_id;
      }
    }
    return actorId(req.supplier_id);
  }
  return null;
}

export function authorizeRequest(
  op: string,
  req: Record<string, unknown>,
): void {
  const actor = parseActor(req);
  if (READ_ONLY_OPS.has(op)) {
    return;
  }
  if (actor.type === "ADMIN" || actor.type === "SYSTEM") {
    return;
  }
  if (actor.type === "STORE") {
    if (!STORE_OPS.has(op)) {
      fail(
        "FORBIDDEN",
        `Actor of type 'STORE' is not permitted to perform '${op}'`,
      );
    }
    const target = storeTargetFor(op, req);
    if (target === null || target !== actor.id) {
      fail(
        "FORBIDDEN",
        `Actor '${actor.id}' is not permitted to perform '${op}' for store '${target ?? "unknown"}'`,
      );
    }
    return;
  }
  if (actor.type === "SUPPLIER") {
    if (!SUPPLIER_OPS.has(op)) {
      fail(
        "FORBIDDEN",
        `Actor of type 'SUPPLIER' is not permitted to perform '${op}'`,
      );
    }
    const target = supplierTargetFor(op, req);
    if (target === null || target !== actor.id) {
      fail(
        "FORBIDDEN",
        `Actor '${actor.id}' is not permitted to perform '${op}' for supplier '${target ?? "unknown"}'`,
      );
    }
    return;
  }
  // WMS
  if (!WMS_OPS.has(op)) {
    fail(
      "FORBIDDEN",
      `Actor of type 'WMS' is not permitted to perform '${op}'`,
    );
  }
}
