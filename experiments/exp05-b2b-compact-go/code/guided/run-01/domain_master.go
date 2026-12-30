package main

// validTiers enumerates allowed store tiers.
var validTiers = map[string]bool{
	"FLAGSHIP": true,
	"STANDARD": true,
	"OUTLET":   true,
}

func validUnit(u string) bool {
	return u == "EACH" || u == "CASE" || u == "PALLET"
}

// convertQuantityToEach converts a quantity in the given UOM into integral Each
// using the SKU's default packaging factors. Unit validity must be checked by
// callers. Callers honoring a supplier override use App.convertForSupplier.
func convertQuantityToEach(sku *SKU, quantity int64, unit string) (int64, *AppError) {
	return convertQuantityWithPack(defaultPack(sku), quantity, unit)
}

func (a *App) opRegisterSupplier(req Request) (any, *AppError) {
	id, ap := req.nonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	name, ap := req.nonEmptyStr("name")
	if ap != nil {
		return nil, ap
	}
	if _, exists := a.suppliers[id]; exists {
		return nil, errf("DUPLICATE_ID", "supplier %q is already registered", id)
	}
	s := &Supplier{SupplierID: id, Name: name}
	a.suppliers[id] = s
	return s, nil
}

func (a *App) opRegisterDC(req Request) (any, *AppError) {
	id, ap := req.nonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	name, ap := req.nonEmptyStr("name")
	if ap != nil {
		return nil, ap
	}
	region, ap := req.nonEmptyStr("region")
	if ap != nil {
		return nil, ap
	}
	if _, exists := a.dcs[id]; exists {
		return nil, errf("DUPLICATE_ID", "dc %q is already registered", id)
	}
	dc := &DC{DCID: id, Name: name, Region: region}
	a.dcs[id] = dc
	return dc, nil
}

func (a *App) opRegisterStore(req Request) (any, *AppError) {
	id, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	name, ap := req.nonEmptyStr("name")
	if ap != nil {
		return nil, ap
	}
	tier, ap := req.nonEmptyStr("tier")
	if ap != nil {
		return nil, ap
	}
	if !validTiers[tier] {
		return nil, errf("INVALID_TIER", "tier %q must be one of FLAGSHIP, STANDARD, OUTLET", tier)
	}
	creditLimit, ap := req.nonNegativeInt("credit_limit")
	if ap != nil {
		return nil, ap
	}
	if _, exists := a.stores[id]; exists {
		return nil, errf("DUPLICATE_ID", "store %q is already registered", id)
	}
	st := &Store{StoreID: id, Name: name, Tier: tier, CreditLimit: creditLimit}
	a.stores[id] = st
	return st, nil
}

func (a *App) opRegisterSKU(req Request) (any, *AppError) {
	id, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	name, ap := req.nonEmptyStr("name")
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
	if _, exists := a.suppliers[supplierID]; !exists {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	if _, exists := a.skus[id]; exists {
		return nil, errf("DUPLICATE_ID", "sku %q is already registered", id)
	}
	sku := &SKU{
		SKUID:          id,
		Name:           name,
		SupplierID:     supplierID,
		UnitsPerCase:   unitsPerCase,
		CasesPerPallet: casesPerPallet,
	}
	a.skus[id] = sku
	return sku, nil
}

func (a *App) opConvertUOM(req Request) (any, *AppError) {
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
	sku, exists := a.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	supplierID, hasSupplier, ap := req.optionalNonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	each, ap := a.convertForSupplier(sku, supplierID, hasSupplier, quantity, unit)
	if ap != nil {
		return nil, ap
	}
	return map[string]any{
		"sku_id":        skuID,
		"quantity_each": each,
		"unit":          "EACH",
	}, nil
}

func (a *App) opGetEntity(req Request) (any, *AppError) {
	entityType, ap := req.nonEmptyStr("entity_type")
	if ap != nil {
		return nil, ap
	}
	id, ap := req.nonEmptyStr("id")
	if ap != nil {
		return nil, ap
	}
	switch entityType {
	case "supplier":
		if s, ok := a.suppliers[id]; ok {
			return s, nil
		}
	case "dc":
		if dc, ok := a.dcs[id]; ok {
			return dc, nil
		}
	case "store":
		if st, ok := a.stores[id]; ok {
			return st, nil
		}
	case "sku":
		if sku, ok := a.skus[id]; ok {
			return sku, nil
		}
	default:
		return nil, errf("INVALID_VALUE", "entity_type %q must be one of supplier, dc, store, sku", entityType)
	}
	return nil, errf("NOT_FOUND", "%s %q is not registered", entityType, id)
}
