package main

import "strings"

var validUnits = map[string]bool{"EACH": true, "CASE": true, "PALLET": true}
var validTiers = map[string]bool{"FLAGSHIP": true, "STANDARD": true, "OUTLET": true}

// ---------- Part 1: master data ----------

func (s *State) registerSupplier(r reqMap) (any, *apiErr) {
	id, e := r.trimmedStr("supplier_id")
	if e != nil {
		return nil, e
	}
	name, e := r.trimmedStr("name")
	if e != nil {
		return nil, e
	}
	if _, exists := s.suppliers[id]; exists {
		return nil, errCode("DUPLICATE_ID", "supplier %q is already registered", id)
	}
	sup := &Supplier{SupplierID: id, Name: name}
	s.suppliers[id] = sup
	return sup, nil
}

func (s *State) registerDC(r reqMap) (any, *apiErr) {
	id, e := r.trimmedStr("dc_id")
	if e != nil {
		return nil, e
	}
	name, e := r.trimmedStr("name")
	if e != nil {
		return nil, e
	}
	region, e := r.trimmedStr("region")
	if e != nil {
		return nil, e
	}
	if _, exists := s.dcs[id]; exists {
		return nil, errCode("DUPLICATE_ID", "dc %q is already registered", id)
	}
	dc := &DistributionCenter{DCID: id, Name: name, Region: region}
	s.dcs[id] = dc
	return dc, nil
}

func (s *State) registerStore(r reqMap) (any, *apiErr) {
	id, e := r.trimmedStr("store_id")
	if e != nil {
		return nil, e
	}
	name, e := r.trimmedStr("name")
	if e != nil {
		return nil, e
	}
	tier, e := r.enumStr("tier", validTiers)
	if e != nil {
		return nil, e
	}
	limit, e := r.integer("credit_limit")
	if e != nil {
		return nil, e
	}
	if limit < 0 {
		return nil, errCode("INVALID_VALUE", "credit_limit must be >= 0")
	}
	if _, exists := s.stores[id]; exists {
		return nil, errCode("DUPLICATE_ID", "store %q is already registered", id)
	}
	st := &Store{StoreID: id, Name: name, Tier: tier, CreditLimit: limit}
	s.stores[id] = st
	return st, nil
}

func (s *State) registerSKU(r reqMap) (any, *apiErr) {
	id, e := r.trimmedStr("sku_id")
	if e != nil {
		return nil, e
	}
	name, e := r.trimmedStr("name")
	if e != nil {
		return nil, e
	}
	supID, e := r.trimmedStr("supplier_id")
	if e != nil {
		return nil, e
	}
	upc, e := r.integer("units_per_case")
	if e != nil {
		return nil, e
	}
	cpp, e := r.integer("cases_per_pallet")
	if e != nil {
		return nil, e
	}
	if upc <= 0 {
		return nil, errCode("INVALID_VALUE", "units_per_case must be > 0")
	}
	if cpp <= 0 {
		return nil, errCode("INVALID_VALUE", "cases_per_pallet must be > 0")
	}
	if _, exists := s.skus[id]; exists {
		return nil, errCode("DUPLICATE_ID", "sku %q is already registered", id)
	}
	if _, exists := s.suppliers[supID]; !exists {
		return nil, errCode("NOT_FOUND", "supplier %q is not registered", supID)
	}
	sku := &SKU{SKUID: id, Name: name, SupplierID: supID, UnitsPerCase: upc, CasesPerPallet: cpp}
	s.skus[id] = sku
	return sku, nil
}

func (s *State) convertUOM(r reqMap) (any, *apiErr) {
	skuID, e := r.trimmedStr("sku_id")
	if e != nil {
		return nil, e
	}
	qty, e := r.integer("quantity")
	if e != nil {
		return nil, e
	}
	unit, e := r.enumStr("unit", validUnits)
	if e != nil {
		return nil, e
	}
	sku, ok := s.skus[skuID]
	if !ok {
		return nil, errCode("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if qty <= 0 {
		return nil, errCode("INVALID_VALUE", "quantity must be > 0")
	}
	each, e := convertQuantity(sku, qty, unit)
	if e != nil {
		return nil, e
	}
	return map[string]any{
		"sku_id":        sku.SKUID,
		"quantity_each": each,
		"unit":          "EACH",
	}, nil
}

func (s *State) getEntity(r reqMap) (any, *apiErr) {
	entityType, e := r.enumStr("entity_type", map[string]bool{
		"supplier": true, "dc": true, "store": true, "sku": true,
	})
	if e != nil {
		return nil, e
	}
	id, e := r.trimmedStr("id")
	if e != nil {
		return nil, e
	}
	switch entityType {
	case "supplier":
		if v, ok := s.suppliers[id]; ok {
			return v, nil
		}
	case "dc":
		if v, ok := s.dcs[id]; ok {
			return v, nil
		}
	case "store":
		if v, ok := s.stores[id]; ok {
			return v, nil
		}
	case "sku":
		if v, ok := s.skus[id]; ok {
			return v, nil
		}
	}
	return nil, errCode("NOT_FOUND", "%s %q is not registered", entityType, id)
}

// ---------- Part 2: append-only stock ledger ----------

// parseStockMovement validates the shared fields of stock_in and stock_out.
func (s *State) parseStockMovement(r reqMap) (movementID string, dc *DistributionCenter, sku *SKU, each int64, aerr *apiErr) {
	movementID, aerr = r.trimmedStr("movement_id")
	if aerr != nil {
		return
	}
	dcID, e := r.trimmedStr("dc_id")
	if e != nil {
		aerr = e
		return
	}
	skuID, e := r.trimmedStr("sku_id")
	if e != nil {
		aerr = e
		return
	}
	qty, e := r.integer("quantity")
	if e != nil {
		aerr = e
		return
	}
	unit, e := r.enumStr("unit", validUnits)
	if e != nil {
		aerr = e
		return
	}
	if s.movementIDs[movementID] {
		aerr = errCode("DUPLICATE_ID", "movement %q already exists", movementID)
		return
	}
	dc, ok := s.dcs[dcID]
	if !ok {
		aerr = errCode("NOT_FOUND", "dc %q is not registered", dcID)
		return
	}
	sku, ok = s.skus[skuID]
	if !ok {
		aerr = errCode("NOT_FOUND", "sku %q is not registered", skuID)
		return
	}
	if qty <= 0 {
		aerr = errCode("INVALID_VALUE", "quantity must be > 0")
		return
	}
	each, aerr = convertQuantity(sku, qty, unit)
	return
}

func (s *State) stockIn(r reqMap) (any, *apiErr) {
	movementID, dc, sku, each, e := s.parseStockMovement(r)
	if e != nil {
		return nil, e
	}
	mv := Movement{
		MovementID:   movementID,
		FromBucket:   bucketExternalVendor,
		ToBucket:     dcAvailableBucket(dc.DCID),
		SKUID:        sku.SKUID,
		QuantityEach: each,
	}
	s.applyMovement(mv)
	return mv, nil
}

func (s *State) stockOut(r reqMap) (any, *apiErr) {
	movementID, dc, sku, each, e := s.parseStockMovement(r)
	if e != nil {
		return nil, e
	}
	availBucket := dcAvailableBucket(dc.DCID)
	if s.balance(availBucket, sku.SKUID) < each {
		return nil, errCode("INSUFFICIENT_STOCK",
			"bucket %q has insufficient stock for sku %q", availBucket, sku.SKUID)
	}
	mv := Movement{
		MovementID:   movementID,
		FromBucket:   availBucket,
		ToBucket:     bucketOutbound,
		SKUID:        sku.SKUID,
		QuantityEach: each,
	}
	s.applyMovement(mv)
	return mv, nil
}

func (s *State) getBalance(r reqMap) (any, *apiErr) {
	bucket, e := r.str("bucket")
	if e != nil {
		return nil, e
	}
	if strings.TrimSpace(bucket) == "" {
		return nil, errCode("INVALID_VALUE", `field "bucket" must be a non-empty string`)
	}
	skuID, e := r.trimmedStr("sku_id")
	if e != nil {
		return nil, e
	}
	if _, ok := s.skus[skuID]; !ok {
		return nil, errCode("NOT_FOUND", "sku %q is not registered", skuID)
	}
	return map[string]any{
		"bucket":        bucket,
		"sku_id":        skuID,
		"quantity_each": s.balance(bucket, skuID),
	}, nil
}

func (s *State) exportLedger(r reqMap) (any, *apiErr) {
	movements := make([]Movement, len(s.movements))
	copy(movements, s.movements)
	return map[string]any{"movements": movements}, nil
}
