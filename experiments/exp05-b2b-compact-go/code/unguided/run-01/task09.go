package main

import "strings"

// ---------------------------------------------------------------------------
// Task 09 / Part 1: cross-cutting actor permission enforcement
// ---------------------------------------------------------------------------

type actor struct {
	Type string
	ID   string
}

var validActorTypes = map[string]bool{
	"STORE":    true,
	"SUPPLIER": true,
	"WMS":      true,
	"ADMIN":    true,
	"SYSTEM":   true,
}

// mutatingOps enumerates every operation that mutates state, credit or the
// ledger. Read-only operations are not subject to actor authorization.
var mutatingOps = map[string]bool{
	"register_supplier":                true,
	"register_dc":                      true,
	"register_store":                   true,
	"register_sku":                     true,
	"stock_in":                         true,
	"stock_out":                        true,
	"submit_po":                        true,
	"create_supplier_po":               true,
	"acknowledge_supplier_po":          true,
	"receive_supplier_goods":           true,
	"ingest_wms_dispatch":              true,
	"ingest_store_receipt":             true,
	"record_store_discrepancy_receipt": true,
	"create_rma":                       true,
	"dispose_rma":                      true,
	"inject_balance_drift":             true,
	"reconcile_sku":                    true,
	"rebuild_projection":               true,
	"set_store_dc_affinity":            true,
	"initiate_dc_transfer":             true,
	"complete_dc_transfer":             true,
	"allocate_fair_share":              true,
	"receive_lot":                      true,
	"reserve_fefo_po":                  true,
	"quarantine_expired_lots":          true,
	"register_vendor_pack":             true,
	"set_sku_order_rules":              true,
	"receive_cross_dock":               true,
	"cancel_po":                        true,
	"amend_po":                         true,
	"release_allocation":               true,
	"set_clock":                        true,
	"advance_clock":                    true,
	"set_vmi_config":                   true,
	"report_store_consumption":         true,
	"vmi_replenish":                    true,
	"set_supplier_credit":              true,
	"ack_outbox":                       true,
}

// Operations a STORE actor may invoke, split by how the target store is
// resolved (request field vs. the PO's store).
var storeRequestStoreOps = map[string]bool{
	"submit_po":                true,
	"reserve_fefo_po":          true,
	"create_rma":               true,
	"report_store_consumption": true,
}

var storePOOps = map[string]bool{
	"cancel_po":            true,
	"amend_po":             true,
	"ingest_store_receipt": true,
}

// Operations a SUPPLIER actor may invoke, split by how the target supplier is
// resolved (request field vs. the supplier PO's supplier).
var supplierRequestOps = map[string]bool{
	"create_supplier_po": true,
	"vmi_replenish":      true,
}

var supplierSPOOps = map[string]bool{
	"acknowledge_supplier_po": true,
	"receive_supplier_goods":  true,
	"receive_cross_dock":      true,
}

var wmsOps = map[string]bool{
	"ingest_wms_dispatch":     true,
	"ingest_store_receipt":    true,
	"stock_in":                true,
	"stock_out":               true,
	"receive_lot":             true,
	"quarantine_expired_lots": true,
	"initiate_dc_transfer":    true,
	"complete_dc_transfer":    true,
}

// reqStringField returns a non-empty string field when present with the right
// type; any other shape reports ok == false.
func reqStringField(r request, key string) (string, bool) {
	v, present := r[key]
	if !present {
		return "", false
	}
	s, ok := v.(string)
	if !ok || strings.TrimSpace(s) == "" {
		return "", false
	}
	return s, true
}

func parseActor(r request) (*actor, *apiError) {
	v, present := r["actor"]
	if !present || v == nil {
		return &actor{Type: "SYSTEM"}, nil
	}
	obj, ok := v.(map[string]any)
	if !ok {
		return nil, errf("INVALID_ACTOR", "field \"actor\" must be an object")
	}
	tv, ok := obj["type"]
	if !ok {
		return nil, errf("INVALID_ACTOR", "field \"actor.type\" is required")
	}
	ts, ok := tv.(string)
	if !ok {
		return nil, errf("INVALID_ACTOR", "field \"actor.type\" must be a string")
	}
	if !validActorTypes[ts] {
		return nil, errf("INVALID_ACTOR", "unknown actor type %q", ts)
	}
	idv, ok := obj["id"]
	if !ok {
		return nil, errf("INVALID_ACTOR", "field \"actor.id\" is required")
	}
	ids, ok := idv.(string)
	if !ok {
		return nil, errf("INVALID_ACTOR", "field \"actor.id\" must be a string")
	}
	if strings.TrimSpace(ids) == "" {
		return nil, errf("INVALID_ACTOR", "field \"actor.id\" must be a non-empty string")
	}
	return &actor{Type: ts, ID: ids}, nil
}

func forbidden(a *actor, op string) *apiError {
	return errf("FORBIDDEN", "actor %s/%s is not permitted to perform %q", a.Type, a.ID, op)
}

// authorizeOp enforces role permissions before any state mutation happens.
func (s *State) authorizeOp(op string, a *actor, r request) *apiError {
	switch a.Type {
	case "SYSTEM", "ADMIN":
		return nil

	case "STORE":
		if storeRequestStoreOps[op] {
			target, ok := reqStringField(r, "store_id")
			if !ok || target != a.ID {
				return forbidden(a, op)
			}
			return nil
		}
		if storePOOps[op] {
			poID, ok := reqStringField(r, "po_id")
			if !ok {
				return forbidden(a, op)
			}
			po, exists := s.pos[poID]
			if !exists || po.StoreID != a.ID {
				return forbidden(a, op)
			}
			return nil
		}
		return forbidden(a, op)

	case "SUPPLIER":
		if supplierRequestOps[op] {
			target, ok := reqStringField(r, "supplier_id")
			if !ok || target != a.ID {
				return forbidden(a, op)
			}
			return nil
		}
		if supplierSPOOps[op] {
			spoID, ok := reqStringField(r, "spo_id")
			if !ok {
				return forbidden(a, op)
			}
			spo, exists := s.spos[spoID]
			if !exists || spo.SupplierID != a.ID {
				return forbidden(a, op)
			}
			return nil
		}
		return forbidden(a, op)

	case "WMS":
		if !wmsOps[op] {
			return forbidden(a, op)
		}
		return nil
	}
	return forbidden(a, op)
}

// ---------------------------------------------------------------------------
// Task 09 / Part 2: Vendor-Managed Inventory (VMI)
// ---------------------------------------------------------------------------

type VMIConfig struct {
	SupplierID string `json:"supplier_id"`
	StoreID    string `json:"store_id"`
	SKUID      string `json:"sku_id"`
	DCID       string `json:"dc_id"`
	CoverDays  int64  `json:"cover_days"`
	UnitPrice  int64  `json:"unit_price"`
}

type consumptionResult struct {
	StoreID              string `json:"store_id"`
	SKUID                string `json:"sku_id"`
	Day                  string `json:"day"`
	TotalConsumedDayEach int64  `json:"total_consumed_day_each"`
}

type vmiReplenishResult struct {
	POID             string `json:"po_id"`
	SupplierID       string `json:"supplier_id"`
	StoreID          string `json:"store_id"`
	DCID             string `json:"dc_id"`
	SKUID            string `json:"sku_id"`
	QuantityEach     int64  `json:"quantity_each"`
	TotalCost        int64  `json:"total_cost"`
	MaxReplenishEach int64  `json:"max_replenish_each"`
	Status           string `json:"status"`
}

func vmiConfigKey(supplierID, storeID, skuID string) string {
	return supplierID + "\x1f" + storeID + "\x1f" + skuID
}

func consumptionKey(storeID, skuID, day string) string {
	return storeID + "\x1f" + skuID + "\x1f" + day
}

func (s *State) opSetVMIConfig(r request) (any, *apiError) {
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	dcID, aerr := r.reqNonEmpty("dc_id")
	if aerr != nil {
		return nil, aerr
	}
	coverDays, aerr := r.reqInt("cover_days")
	if aerr != nil {
		return nil, aerr
	}
	if coverDays < 1 {
		return nil, errf("VALIDATION_ERROR", "cover_days must be >= 1")
	}
	unitPrice, aerr := r.reqInt("unit_price")
	if aerr != nil {
		return nil, aerr
	}
	if unitPrice < 0 {
		return nil, errf("VALIDATION_ERROR", "unit_price must be >= 0")
	}

	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if _, _, perr := s.resolvePackForSKU(sku, supplierID, true); perr != nil {
		return nil, perr
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}

	cfg := &VMIConfig{
		SupplierID: supplierID,
		StoreID:    storeID,
		SKUID:      skuID,
		DCID:       dcID,
		CoverDays:  coverDays,
		UnitPrice:  unitPrice,
	}
	s.vmiConfigs[vmiConfigKey(supplierID, storeID, skuID)] = cfg
	return cfg, nil
}

func (s *State) opReportStoreConsumption(r request) (any, *apiError) {
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	consumedEach, aerr := r.reqInt("consumed_each")
	if aerr != nil {
		return nil, aerr
	}
	if consumedEach <= 0 {
		return nil, errf("VALIDATION_ERROR", "consumed_each must be > 0")
	}
	day, aerr := r.reqString("day")
	if aerr != nil {
		return nil, aerr
	}
	if !validISODate(day) {
		return nil, errf("VALIDATION_ERROR", "day %q must be a valid ISO date (YYYY-MM-DD)", day)
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, exists := s.skus[skuID]; !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	key := consumptionKey(storeID, skuID, day)
	total, ok := addNonNeg(s.storeConsumption[key], consumedEach)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "consumption total overflow")
	}
	s.storeConsumption[key] = total

	return consumptionResult{
		StoreID:              storeID,
		SKUID:                skuID,
		Day:                  day,
		TotalConsumedDayEach: total,
	}, nil
}

func (s *State) opVMIReplenish(r request) (any, *apiError) {
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	quantity, aerr := r.reqInt("quantity")
	if aerr != nil {
		return nil, aerr
	}
	if quantity <= 0 {
		return nil, errf("VALIDATION_ERROR", "quantity must be > 0")
	}
	unit, aerr := r.reqString("unit")
	if aerr != nil {
		return nil, aerr
	}
	if !validUnit(unit) {
		return nil, errf("VALIDATION_ERROR", "invalid unit %q", unit)
	}
	asOfDate, aerr := s.resolveAsOfDate(r)
	if aerr != nil {
		return nil, aerr
	}

	cfg, ok := s.vmiConfigs[vmiConfigKey(supplierID, storeID, skuID)]
	if !ok {
		return nil, errf("NOT_FOUND",
			"no VMI configuration exists for supplier %q, store %q and sku %q",
			supplierID, storeID, skuID)
	}
	if _, exists := s.pos[poID]; exists {
		return nil, errf("DUPLICATE_ID", "po_id %q already exists", poID)
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	unitsPerCase, casesPerPallet, aerr := s.resolvePackForSKU(sku, supplierID, true)
	if aerr != nil {
		return nil, aerr
	}
	qtyEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}

	// Trailing 7-day consumption across [as_of_date - 6 days, as_of_date].
	var trailing int64
	for i := int64(0); i <= 6; i++ {
		day := addDaysISO(asOfDate, -i)
		v := s.storeConsumption[consumptionKey(storeID, skuID, day)]
		combined, ok := addNonNeg(trailing, v)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "trailing consumption overflow")
		}
		trailing = combined
	}
	scaled, ok := mulNonNeg(trailing, cfg.CoverDays)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "replenishment cap overflow")
	}
	maxReplenish := scaled / 7

	if qtyEach > maxReplenish {
		return nil, errf("VMI_CAP_EXCEEDED",
			"quantity %d exceeds maximum replenishment %d for sku %q at store %q",
			qtyEach, maxReplenish, skuID, storeID)
	}
	if mult := s.orderMultipleFor(skuID); qtyEach%mult != 0 {
		return nil, errf("VALIDATION_ERROR",
			"quantity %d for sku %q must be an exact multiple of order_multiple_each %d",
			qtyEach, skuID, mult)
	}
	if s.isFrozen(cfg.DCID, skuID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, cfg.DCID)
	}
	availBucket := dcAvailableBucket(cfg.DCID)
	if s.balance(availBucket, skuID) < qtyEach {
		return nil, errf("INSUFFICIENT_STOCK",
			"insufficient available stock in %q for sku %q", availBucket, skuID)
	}
	totalCost, ok := mulNonNeg(qtyEach, cfg.UnitPrice)
	if !ok {
		return nil, errf("CREDIT_LIMIT_EXCEEDED", "total cost overflow")
	}
	creditUsed := s.creditUsedFor(storeID, supplierID)
	newUsed, ok := addNonNeg(creditUsed, totalCost)
	if !ok || newUsed > s.effectiveCreditLimit(storeID, supplierID) {
		return nil, errf("CREDIT_LIMIT_EXCEEDED",
			"credit limit exceeded for store %q and supplier %q", storeID, supplierID)
	}

	// All checks passed: apply mutations atomically.
	mid := s.genMovementID("VMI:" + poID)
	s.applyMovement(Movement{
		MovementID:   mid,
		FromBucket:   availBucket,
		ToBucket:     dcReservedBucket(cfg.DCID),
		SKUID:        skuID,
		QuantityEach: qtyEach,
	})
	s.chargeCredit(storeID, supplierID, totalCost)

	s.pos[poID] = &PurchaseOrder{
		POID:          poID,
		StoreID:       storeID,
		DCID:          cfg.DCID,
		Status:        "RESERVED",
		TotalCost:     totalCost,
		Lines:         []POLine{{SKUID: skuID, QuantityEach: qtyEach}},
		UnitPrice:     cfg.UnitPrice,
		CreditEntries: []creditEntry{{SKUID: skuID, SupplierID: supplierID, QuantityEach: qtyEach}},
		LineSuppliers: map[string]string{skuID: supplierID},
	}
	s.appendEvent(eventPOReserved, poID, optStrPtr(storeID), optStrPtr(cfg.DCID), optStrPtr(skuID), qtyEach, totalCost)

	return vmiReplenishResult{
		POID:             poID,
		SupplierID:       supplierID,
		StoreID:          storeID,
		DCID:             cfg.DCID,
		SKUID:            skuID,
		QuantityEach:     qtyEach,
		TotalCost:        totalCost,
		MaxReplenishEach: maxReplenish,
		Status:           "RESERVED",
	}, nil
}
