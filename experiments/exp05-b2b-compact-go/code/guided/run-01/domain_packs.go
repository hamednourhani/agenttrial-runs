package main

// packKey identifies a (sku, supplier) packaging relationship. It is shared by
// vendor pack configurations and per-supplier minimum order quantities.
type packKey struct {
	skuID      string
	supplierID string
}

// PackConfig is the (units_per_case, cases_per_pallet) pair used to convert a
// CASE/PALLET quantity into Each.
type PackConfig struct {
	UnitsPerCase   int64
	CasesPerPallet int64
}

// VendorPack is a supplier-specific pack configuration registered for a SKU
// that is otherwise supplied with the SKU's default pack sizes.
type VendorPack struct {
	SKUID          string `json:"sku_id"`
	SupplierID     string `json:"supplier_id"`
	UnitsPerCase   int64  `json:"units_per_case"`
	CasesPerPallet int64  `json:"cases_per_pallet"`
}

// defaultPack returns the SKU's registered default pack configuration.
func defaultPack(sku *SKU) PackConfig {
	return PackConfig{UnitsPerCase: sku.UnitsPerCase, CasesPerPallet: sku.CasesPerPallet}
}

// convertQuantityWithPack converts a quantity in the given UOM into integral
// Each using explicit pack factors. Unit validity must be checked by callers.
func convertQuantityWithPack(pack PackConfig, quantity int64, unit string) (int64, *AppError) {
	switch unit {
	case "EACH":
		return quantity, nil
	case "CASE":
		return mulInt64(quantity, pack.UnitsPerCase)
	case "PALLET":
		perPallet, ap := mulInt64(pack.CasesPerPallet, pack.UnitsPerCase)
		if ap != nil {
			return 0, ap
		}
		return mulInt64(quantity, perPallet)
	}
	return 0, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
}

// resolvePack resolves the effective pack configuration for a SKU. When no
// supplier override is given the SKU's default pack applies. When a supplier is
// given explicitly it must be either the SKU's default supplier or the holder
// of a registered vendor pack for the SKU.
func (a *App) resolvePack(sku *SKU, supplierID string, explicit bool) (PackConfig, *AppError) {
	if !explicit {
		return defaultPack(sku), nil
	}
	if supplierID == sku.SupplierID {
		return defaultPack(sku), nil
	}
	if vp, ok := a.vendorPacks[packKey{skuID: sku.SKUID, supplierID: supplierID}]; ok {
		return PackConfig{UnitsPerCase: vp.UnitsPerCase, CasesPerPallet: vp.CasesPerPallet}, nil
	}
	return PackConfig{}, errf("SUPPLIER_MISMATCH",
		"supplier %q is not a valid supplier for sku %q", supplierID, sku.SKUID)
}

// supplierValidForSKU reports whether supplierID may supply skuID (its default
// supplier or the holder of a registered vendor pack).
func (a *App) supplierValidForSKU(sku *SKU, supplierID string) bool {
	if supplierID == sku.SupplierID {
		return true
	}
	_, ok := a.vendorPacks[packKey{skuID: sku.SKUID, supplierID: supplierID}]
	return ok
}

// convertForSupplier converts a quantity using the pack configuration resolved
// for the (optional) supplier override. Unit validity must be checked by
// callers.
func (a *App) convertForSupplier(sku *SKU, supplierID string, explicit bool, quantity int64, unit string) (int64, *AppError) {
	pack, ap := a.resolvePack(sku, supplierID, explicit)
	if ap != nil {
		return 0, ap
	}
	return convertQuantityWithPack(pack, quantity, unit)
}

// opRegisterVendorPack registers a supplier-specific pack configuration for an
// already registered (sku, supplier) pair.
func (a *App) opRegisterVendorPack(req Request) (any, *AppError) {
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	supplierID, ap := req.nonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	unitsPerCase, ap := req.positiveInt("units_per_case")
	if ap != nil {
		return nil, ap
	}
	casesPerPallet, ap := req.positiveInt("cases_per_pallet")
	if ap != nil {
		return nil, ap
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if _, ok := a.suppliers[supplierID]; !ok {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	key := packKey{skuID: skuID, supplierID: supplierID}
	if supplierID == sku.SupplierID {
		return nil, errf("DUPLICATE_ID",
			"sku %q already has a pack configuration for default supplier %q", skuID, supplierID)
	}
	if _, exists := a.vendorPacks[key]; exists {
		return nil, errf("DUPLICATE_ID",
			"vendor pack for sku %q and supplier %q is already registered", skuID, supplierID)
	}
	vp := &VendorPack{
		SKUID:          skuID,
		SupplierID:     supplierID,
		UnitsPerCase:   unitsPerCase,
		CasesPerPallet: casesPerPallet,
	}
	a.vendorPacks[key] = vp
	return vp, nil
}
