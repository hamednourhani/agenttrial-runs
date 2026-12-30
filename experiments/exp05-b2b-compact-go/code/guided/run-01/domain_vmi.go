package main

// Vendor-Managed Inventory (VMI).
//
// A supplier may place replenishment POs directly for a store/SKU it manages,
// but only out of a fixed DC and only up to a cap derived from the store's
// trailing 7 days of reported consumption:
//
//	max_replenish_each = (trailing_7d_each * cover_days) // 7
//
// Configurations are keyed by (supplier_id, store_id, sku_id) and replaced
// wholesale; consumption is accumulated per (store_id, sku_id, day).

// vmiKey identifies one VMI configuration.
type vmiKey struct {
	supplierID string
	storeID    string
	skuID      string
}

// consumptionKey identifies one accumulated daily store consumption figure.
type consumptionKey struct {
	storeID string
	skuID   string
	day     string
}

// VMIConfig is a supplier-managed replenishment agreement: supplierID supplies
// skuID to storeID out of dcID, capped at coverDays of trailing consumption at
// unitPrice per Each.
type VMIConfig struct {
	SupplierID string
	StoreID    string
	SKUID      string
	DCID       string
	CoverDays  int64
	UnitPrice  int64
}

// vmiTrailingWindowDays is the length of the trailing consumption window.
const vmiTrailingWindowDays = 7

// opSetVMIConfig creates or replaces the VMI configuration for a
// (supplier, store, sku) triple.
func (a *App) opSetVMIConfig(req Request) (any, *AppError) {
	supplierID, ap := req.nonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	dcID, ap := req.nonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	coverDays, ap := req.intStrict("cover_days")
	if ap != nil {
		return nil, ap
	}
	if coverDays < 1 {
		return nil, errf("INVALID_VALUE", "field \"cover_days\" must be >= 1")
	}
	unitPrice, ap := req.intStrict("unit_price")
	if ap != nil {
		return nil, ap
	}
	if unitPrice < 0 {
		return nil, errf("INVALID_VALUE", "field \"unit_price\" must be >= 0")
	}

	if _, ok := a.stores[storeID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if !a.supplierValidForSKU(sku, supplierID) {
		return nil, errf("SUPPLIER_MISMATCH",
			"supplier %q is not a valid supplier for sku %q", supplierID, skuID)
	}

	a.vmiConfigs[vmiKey{supplierID: supplierID, storeID: storeID, skuID: skuID}] = &VMIConfig{
		SupplierID: supplierID,
		StoreID:    storeID,
		SKUID:      skuID,
		DCID:       dcID,
		CoverDays:  coverDays,
		UnitPrice:  unitPrice,
	}
	return map[string]any{
		"supplier_id": supplierID,
		"store_id":    storeID,
		"sku_id":      skuID,
		"dc_id":       dcID,
		"cover_days":  coverDays,
		"unit_price":  unitPrice,
	}, nil
}

// opReportStoreConsumption accumulates a store's daily consumption for a SKU.
func (a *App) opReportStoreConsumption(req Request) (any, *AppError) {
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	consumedEach, ap := req.positiveInt("consumed_each")
	if ap != nil {
		return nil, ap
	}
	day, ap := req.isoDate("day")
	if ap != nil {
		return nil, ap
	}

	if _, ok := a.stores[storeID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	key := consumptionKey{storeID: storeID, skuID: skuID, day: day}
	total, ap := addInt64(a.consumption[key], consumedEach)
	if ap != nil {
		return nil, ap
	}
	a.consumption[key] = total
	return map[string]any{
		"store_id":                storeID,
		"sku_id":                  skuID,
		"day":                     day,
		"total_consumed_day_each": total,
	}, nil
}

// trailingConsumptionEach sums a (store, sku) pair's reported consumption over
// the inclusive window [asOfDate - 6 days, asOfDate].
func (a *App) trailingConsumptionEach(storeID, skuID, asOfDate string) (int64, *AppError) {
	start, ap := shiftISODate("as_of_date", asOfDate, -(vmiTrailingWindowDays - 1))
	if ap != nil {
		return 0, ap
	}
	var total int64
	for key, consumed := range a.consumption {
		if key.storeID != storeID || key.skuID != skuID {
			continue
		}
		if key.day < start || key.day > asOfDate {
			continue
		}
		next, ap := addInt64(total, consumed)
		if ap != nil {
			return 0, ap
		}
		total = next
	}
	return total, nil
}

// opVMIReplenish places a supplier-managed replenishment PO against an existing
// VMI configuration, capped by trailing store consumption, and reserves the
// stock and store credit atomically.
func (a *App) opVMIReplenish(req Request) (any, *AppError) {
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	supplierID, ap := req.nonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	quantity, ap := req.positiveInt("quantity")
	if ap != nil {
		return nil, ap
	}
	unit, ap := req.nonEmptyStr("unit")
	if ap != nil {
		return nil, ap
	}
	if !validUnit(unit) {
		return nil, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
	}
	asOfDate, ap := a.resolveAsOfDate(req)
	if ap != nil {
		return nil, ap
	}

	cfg, ok := a.vmiConfigs[vmiKey{supplierID: supplierID, storeID: storeID, skuID: skuID}]
	if !ok {
		return nil, errf("NOT_FOUND",
			"no vmi configuration for supplier %q, store %q and sku %q", supplierID, storeID, skuID)
	}
	if _, exists := a.pos[poID]; exists {
		return nil, errf("DUPLICATE_ID", "po %q already exists", poID)
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if _, ok := a.stores[storeID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}

	quantityEach, ap := a.convertForSupplier(sku, supplierID, true, quantity, unit)
	if ap != nil {
		return nil, ap
	}

	trailingEach, ap := a.trailingConsumptionEach(storeID, skuID, asOfDate)
	if ap != nil {
		return nil, ap
	}
	coveredEach, ap := mulInt64(trailingEach, cfg.CoverDays)
	if ap != nil {
		return nil, ap
	}
	maxReplenishEach := coveredEach / vmiTrailingWindowDays
	if quantityEach > maxReplenishEach {
		return nil, errf("VMI_CAP_EXCEEDED",
			"replenishment of %d each exceeds the vmi cap of %d each for sku %q at store %q as of %q",
			quantityEach, maxReplenishEach, skuID, storeID, asOfDate)
	}
	if ap := a.checkOrderMultiple(skuID, quantityEach); ap != nil {
		return nil, ap
	}
	if a.isFrozen(cfg.DCID, skuID) {
		return nil, errf("LOCATION_FROZEN",
			"location (%s, %s) is frozen pending reconciliation", cfg.DCID, skuID)
	}
	availableBucket := dcAvailableBucket(cfg.DCID)
	if a.balance(availableBucket, skuID) < quantityEach {
		return nil, errf("INSUFFICIENT_AVAILABLE",
			"dc %q has insufficient available stock for sku %q", cfg.DCID, skuID)
	}
	totalCost, ap := mulInt64(quantityEach, cfg.UnitPrice)
	if ap != nil {
		return nil, ap
	}
	// A VMI replenishment is charged to the managing supplier's bucket.
	charges := []supplierCharge{{supplierID: supplierID, amount: totalCost}}
	if ap := a.checkSupplierCharges(storeID, charges); ap != nil {
		return nil, ap
	}

	lines := []POLine{{SKUID: skuID, QuantityEach: quantityEach}}
	a.reserveLines(poID, cfg.DCID, lines)
	a.chargeSupplierCharges(storeID, charges)
	po := &PO{
		POID:       poID,
		StoreID:    storeID,
		DCID:       cfg.DCID,
		Status:     "RESERVED",
		TotalCost:  totalCost,
		UnitPrice:  cfg.UnitPrice,
		Lines:      lines,
		Groups: []poLineGroup{{
			skuID:        skuID,
			supplierID:   supplierID,
			quantityEach: quantityEach,
		}},
		SupplierID: supplierID,
	}
	po.recordCreditCharges(charges)
	a.pos[poID] = po
	a.recordEvent(eventPOReserved, po.POID, po.StoreID, po.DCID,
		skuID, quantityEach, totalCost)
	return map[string]any{
		"po_id":              poID,
		"supplier_id":        supplierID,
		"store_id":           storeID,
		"dc_id":              cfg.DCID,
		"sku_id":             skuID,
		"quantity_each":      quantityEach,
		"total_cost":         totalCost,
		"max_replenish_each": maxReplenishEach,
		"status":             "RESERVED",
	}, nil
}
