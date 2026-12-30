package main

import "strings"

// Cross-cutting actor authorization.
//
// Every mutating operation accepts an optional "actor" object of the shape
// {"type": "STORE" | "SUPPLIER" | "WMS" | "ADMIN" | "SYSTEM", "id": "<non-empty>"}.
// When omitted (or null) the actor defaults to SYSTEM, which preserves full
// backward compatibility. Authorization is evaluated in the routing layer
// before the owning domain module runs, so a rejected call can never touch the
// ledger, store credit or any other state.

// Actor is the authenticated caller of a mutating operation. ID is empty only
// for the implicit default SYSTEM actor.
type Actor struct {
	Type string
	ID   string
}

// validActorTypes enumerates the accepted actor types.
var validActorTypes = map[string]bool{
	"STORE":    true,
	"SUPPLIER": true,
	"WMS":      true,
	"ADMIN":    true,
	"SYSTEM":   true,
}

// mutatingOps lists every operation that can change ledger, credit or domain
// state; only these enforce actor permissions.
var mutatingOps = map[string]bool{
	"register_supplier":                true,
	"register_dc":                      true,
	"register_store":                   true,
	"register_sku":                     true,
	"register_vendor_pack":             true,
	"set_sku_order_rules":              true,
	"stock_in":                         true,
	"stock_out":                        true,
	"submit_po":                        true,
	"set_store_dc_affinity":            true,
	"cancel_po":                        true,
	"amend_po":                         true,
	"set_clock":                        true,
	"advance_clock":                    true,
	"inject_balance_drift":             true,
	"reconcile_sku":                    true,
	"rebuild_projection":               true,
	"create_supplier_po":               true,
	"acknowledge_supplier_po":          true,
	"receive_supplier_goods":           true,
	"receive_cross_dock":               true,
	"ingest_wms_dispatch":              true,
	"ingest_store_receipt":             true,
	"record_store_discrepancy_receipt": true,
	"create_rma":                       true,
	"dispose_rma":                      true,
	"initiate_dc_transfer":             true,
	"complete_dc_transfer":             true,
	"allocate_fair_share":              true,
	"release_allocation":               true,
	"receive_lot":                      true,
	"reserve_fefo_po":                  true,
	"quarantine_expired_lots":          true,
	"set_vmi_config":                   true,
	"report_store_consumption":         true,
	"vmi_replenish":                    true,
	"set_supplier_credit":              true,
	// ack_outbox is a mutating ADMIN/SYSTEM-only op: no restricted role lists it.
	"ack_outbox":                       true,
}

// storeActorOps are the operations a STORE actor may perform, and only for the
// store it identifies.
var storeActorOps = map[string]bool{
	"submit_po":                true,
	"reserve_fefo_po":          true,
	"cancel_po":                true,
	"amend_po":                 true,
	"ingest_store_receipt":     true,
	"create_rma":               true,
	"report_store_consumption": true,
}

// supplierActorOps are the operations a SUPPLIER actor may perform, and only
// for the supplier it identifies. receive_cross_dock is not a WMS operation:
// it is driven by the supplier's inbound goods.
var supplierActorOps = map[string]bool{
	"create_supplier_po":      true,
	"acknowledge_supplier_po": true,
	"receive_supplier_goods":  true,
	"receive_cross_dock":      true,
	"vmi_replenish":           true,
}

// wmsActorOps are the operations a WMS actor may perform (no id match needed).
var wmsActorOps = map[string]bool{
	"ingest_wms_dispatch":     true,
	"ingest_store_receipt":    true,
	"stock_in":                true,
	"stock_out":               true,
	"receive_lot":             true,
	"quarantine_expired_lots": true,
	"initiate_dc_transfer":    true,
	"complete_dc_transfer":    true,
}

// parseActor reads the optional "actor" field. Absent/null means SYSTEM; any
// other value must be a well-formed actor object with a known type and a
// non-empty string id.
func parseActor(req Request) (Actor, *AppError) {
	v, ok := req["actor"]
	if !ok || v == nil {
		return Actor{Type: "SYSTEM"}, nil
	}
	m, ok := v.(map[string]any)
	if !ok {
		return Actor{}, errf("INVALID_ACTOR", "field \"actor\" must be a JSON object")
	}
	actorReq := Request(m)

	rawType, ok := actorReq["type"]
	if !ok {
		return Actor{}, errf("INVALID_ACTOR", "actor is missing required field \"type\"")
	}
	typeStr, ok := rawType.(string)
	if !ok {
		return Actor{}, errf("INVALID_TYPE", "field \"actor.type\" must be a string")
	}
	actorType := strings.TrimSpace(typeStr)
	if !validActorTypes[actorType] {
		return Actor{}, errf("INVALID_ACTOR",
			"actor type %q must be one of STORE, SUPPLIER, WMS, ADMIN, SYSTEM", typeStr)
	}

	rawID, ok := actorReq["id"]
	if !ok {
		return Actor{}, errf("INVALID_ACTOR", "actor is missing required field \"id\"")
	}
	idStr, ok := rawID.(string)
	if !ok {
		return Actor{}, errf("INVALID_TYPE", "field \"actor.id\" must be a string")
	}
	id := strings.TrimSpace(idStr)
	if id == "" {
		return Actor{}, errf("INVALID_VALUE", "field \"actor.id\" must be a non-empty string")
	}
	return Actor{Type: actorType, ID: id}, nil
}

// storeTargetForOp resolves the store a STORE-restricted operation acts on.
// The boolean is false when the target cannot be resolved from the request (or
// from existing state), in which case the owning operation reports its own
// error before any mutation.
func (a *App) storeTargetForOp(op string, req Request) (string, bool) {
	switch op {
	case "cancel_po", "amend_po", "ingest_store_receipt":
		poID, ap := req.nonEmptyStr("po_id")
		if ap != nil {
			return "", false
		}
		po, ok := a.pos[poID]
		if !ok {
			return "", false
		}
		return po.StoreID, true
	default: // submit_po, reserve_fefo_po, create_rma, report_store_consumption
		storeID, ap := req.nonEmptyStr("store_id")
		if ap != nil {
			return "", false
		}
		return storeID, true
	}
}

// supplierTargetForOp resolves the supplier a SUPPLIER-restricted operation acts
// on, either directly from the request or from the supplier PO it targets.
func (a *App) supplierTargetForOp(op string, req Request) (string, bool) {
	switch op {
	case "acknowledge_supplier_po", "receive_supplier_goods", "receive_cross_dock":
		spoID, ap := req.nonEmptyStr("spo_id")
		if ap != nil {
			return "", false
		}
		spo, ok := a.supplierPOs[spoID]
		if !ok {
			return "", false
		}
		return spo.SupplierID, true
	default: // create_supplier_po, vmi_replenish
		supplierID, ap := req.nonEmptyStr("supplier_id")
		if ap != nil {
			return "", false
		}
		return supplierID, true
	}
}

// authorizeActor validates the request's actor and checks it against the
// operation's permission matrix.
func (a *App) authorizeActor(op string, req Request) *AppError {
	actor, ap := parseActor(req)
	if ap != nil {
		return ap
	}
	switch actor.Type {
	case "SYSTEM", "ADMIN":
		return nil
	case "WMS":
		if wmsActorOps[op] {
			return nil
		}
		return errf("FORBIDDEN", "actor type WMS is not permitted to perform %q", op)
	case "STORE":
		if !storeActorOps[op] {
			return errf("FORBIDDEN", "actor type STORE is not permitted to perform %q", op)
		}
		target, ok := a.storeTargetForOp(op, req)
		if !ok {
			return nil
		}
		if target == actor.ID {
			return nil
		}
		return errf("FORBIDDEN",
			"store actor %q is not permitted to perform %q on store %q", actor.ID, op, target)
	case "SUPPLIER":
		if !supplierActorOps[op] {
			return errf("FORBIDDEN", "actor type SUPPLIER is not permitted to perform %q", op)
		}
		target, ok := a.supplierTargetForOp(op, req)
		if !ok {
			return nil
		}
		if target == actor.ID {
			return nil
		}
		return errf("FORBIDDEN",
			"supplier actor %q is not permitted to perform %q on supplier %q", actor.ID, op, target)
	}
	return errf("INVALID_ACTOR", "actor type %q is not supported", actor.Type)
}
