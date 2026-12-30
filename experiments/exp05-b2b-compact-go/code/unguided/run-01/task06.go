package main

import (
	"encoding/json"
	"strings"
)

// ---------------------------------------------------------------------------
// Task 06: vendor-specific pack sizes, order multiples, MOQ & supplier cases
// ---------------------------------------------------------------------------

type VendorPack struct {
	SKUID          string `json:"sku_id"`
	SupplierID     string `json:"supplier_id"`
	UnitsPerCase   int64  `json:"units_per_case"`
	CasesPerPallet int64  `json:"cases_per_pallet"`
}

type skuOrderRulesResult struct {
	SKUID             string           `json:"sku_id"`
	OrderMultipleEach int64            `json:"order_multiple_each"`
	SupplierMOQs      map[string]int64 `json:"supplier_moqs"`
}

func vendorPackKey(skuID, supplierID string) string {
	return skuID + "\x1f" + supplierID
}

// orderMultipleFor returns the configured order multiple for a SKU (default 1).
func (s *State) orderMultipleFor(skuID string) int64 {
	if v, ok := s.orderMultiples[skuID]; ok && v >= 1 {
		return v
	}
	return 1
}

// moqFor returns the configured MOQ for a (sku, supplier) pair (default 1).
func (s *State) moqFor(skuID, supplierID string) int64 {
	if m := s.supplierMOQs[skuID]; m != nil {
		if v, ok := m[supplierID]; ok && v >= 1 {
			return v
		}
	}
	return 1
}

// resolvePackForSKU resolves the (units_per_case, cases_per_pallet) pair to use
// for a SKU. When no supplier override is provided, or when the override equals
// the SKU's default supplier, the SKU's default pack sizes are used. Any other
// supplier must have a registered vendor pack for the SKU.
func (s *State) resolvePackForSKU(sku *SKU, supplierID string, provided bool) (int64, int64, *apiError) {
	if !provided || supplierID == sku.SupplierID {
		return sku.UnitsPerCase, sku.CasesPerPallet, nil
	}
	vp, ok := s.vendorPacks[vendorPackKey(sku.SKUID, supplierID)]
	if !ok {
		return 0, 0, errf("SUPPLIER_MISMATCH",
			"supplier %q is not linked to sku %q", supplierID, sku.SKUID)
	}
	return vp.UnitsPerCase, vp.CasesPerPallet, nil
}

// optSupplierID reads an optional nullable supplier_id override. A missing or
// null value means "use the SKU's default supplier".
func (r request) optSupplierID() (string, bool, *apiError) {
	v, ok := r["supplier_id"]
	if !ok || v == nil {
		return "", false, nil
	}
	str, ok := v.(string)
	if !ok {
		return "", false, errf("INVALID_TYPE", "field %q must be a string", "supplier_id")
	}
	if strings.TrimSpace(str) == "" {
		return "", false, errf("VALIDATION_ERROR", "field %q must be a non-empty string", "supplier_id")
	}
	return str, true, nil
}

// optStrictInt reads an optional strict integer field. The value must be a
// JSON integer literal; floats, strings, booleans and null are rejected.
func (r request) optStrictInt(key string) (int64, bool, *apiError) {
	v, ok := r[key]
	if !ok {
		return 0, false, nil
	}
	n, ok := v.(json.Number)
	if !ok {
		return 0, false, errf("INVALID_TYPE", "field %q must be a JSON integer", key)
	}
	iv, ok := parseStrictInt(n.String())
	if !ok {
		return 0, false, errf("INVALID_TYPE", "field %q must be a strict integer literal", key)
	}
	return iv, true, nil
}

func floorToMultiple(v, mult int64) int64 {
	if v <= 0 {
		return 0
	}
	if mult <= 1 {
		return v
	}
	return (v / mult) * mult
}

// ---------------------------------------------------------------------------
// register_vendor_pack
// ---------------------------------------------------------------------------

func (s *State) opRegisterVendorPack(r request) (any, *apiError) {
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	unitsPerCase, aerr := r.reqInt("units_per_case")
	if aerr != nil {
		return nil, aerr
	}
	if unitsPerCase <= 0 {
		return nil, errf("VALIDATION_ERROR", "units_per_case must be > 0")
	}
	casesPerPallet, aerr := r.reqInt("cases_per_pallet")
	if aerr != nil {
		return nil, aerr
	}
	if casesPerPallet <= 0 {
		return nil, errf("VALIDATION_ERROR", "cases_per_pallet must be > 0")
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if _, exists := s.suppliers[supplierID]; !exists {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	if supplierID == sku.SupplierID {
		return nil, errf("DUPLICATE_ID",
			"a pack configuration already exists for sku %q and supplier %q", skuID, supplierID)
	}
	key := vendorPackKey(skuID, supplierID)
	if _, exists := s.vendorPacks[key]; exists {
		return nil, errf("DUPLICATE_ID",
			"a pack configuration already exists for sku %q and supplier %q", skuID, supplierID)
	}
	vp := &VendorPack{
		SKUID:          skuID,
		SupplierID:     supplierID,
		UnitsPerCase:   unitsPerCase,
		CasesPerPallet: casesPerPallet,
	}
	s.vendorPacks[key] = vp
	return vp, nil
}

// ---------------------------------------------------------------------------
// set_sku_order_rules
// ---------------------------------------------------------------------------

func (s *State) opSetSKUOrderRules(r request) (any, *apiError) {
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}

	mult, hasMult, aerr := r.optStrictInt("order_multiple_each")
	if aerr != nil {
		return nil, aerr
	}
	if hasMult && mult < 1 {
		return nil, errf("VALIDATION_ERROR", "order_multiple_each must be >= 1")
	}

	supplierID, hasSupplier, aerr := r.optSupplierID()
	if aerr != nil {
		return nil, aerr
	}

	moq, hasMOQ, aerr := r.optStrictInt("moq_each")
	if aerr != nil {
		return nil, aerr
	}
	if hasMOQ && moq < 1 {
		return nil, errf("VALIDATION_ERROR", "moq_each must be >= 1")
	}

	if hasSupplier != hasMOQ {
		return nil, errf("VALIDATION_ERROR",
			"supplier_id and moq_each must be provided together")
	}
	if !hasMult && !hasSupplier {
		return nil, errf("VALIDATION_ERROR",
			"must provide order_multiple_each or both supplier_id and moq_each")
	}

	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	if hasSupplier {
		if _, _, perr := s.resolvePackForSKU(sku, supplierID, true); perr != nil {
			return nil, perr
		}
	}

	if hasMult {
		s.orderMultiples[skuID] = mult
	}
	if hasSupplier {
		if s.supplierMOQs[skuID] == nil {
			s.supplierMOQs[skuID] = map[string]int64{}
		}
		s.supplierMOQs[skuID][supplierID] = moq
	}

	moqs := make(map[string]int64)
	if stored := s.supplierMOQs[skuID]; stored != nil {
		for k, v := range stored {
			moqs[k] = v
		}
	}
	return skuOrderRulesResult{
		SKUID:             skuID,
		OrderMultipleEach: s.orderMultipleFor(skuID),
		SupplierMOQs:      moqs,
	}, nil
}
