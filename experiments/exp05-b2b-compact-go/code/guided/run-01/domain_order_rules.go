package main

// Order rules: a per-SKU order multiple (store reservation paths) and
// per-(sku, supplier) minimum order quantities (supplier PO creation). Defaults
// are order_multiple_each = 1 and moq_each = 1, which leave every pre-existing
// behaviour unchanged.

// orderMultipleFor returns the SKU's configured order multiple (default 1).
func (a *App) orderMultipleFor(skuID string) int64 {
	if mult, ok := a.orderMultiples[skuID]; ok && mult > 1 {
		return mult
	}
	return 1
}

// moqFor returns the configured minimum order quantity for a (sku, supplier)
// pair (default 1).
func (a *App) moqFor(skuID, supplierID string) int64 {
	if moq, ok := a.supplierMOQs[packKey{skuID: skuID, supplierID: supplierID}]; ok && moq > 1 {
		return moq
	}
	return 1
}

// floorToMultiple rounds quantity down to a whole number of `mult` units,
// never going below zero.
func floorToMultiple(quantity, mult int64) int64 {
	if quantity <= 0 {
		return 0
	}
	if mult <= 1 {
		return quantity
	}
	return (quantity / mult) * mult
}

// checkOrderMultiple validates that an Each quantity is an exact multiple of
// the SKU's configured order multiple.
func (a *App) checkOrderMultiple(skuID string, quantityEach int64) *AppError {
	mult := a.orderMultipleFor(skuID)
	if mult <= 1 {
		return nil
	}
	if quantityEach%mult != 0 {
		return errf("ORDER_MULTIPLE_VIOLATION",
			"sku %q quantity %d each is not a multiple of its order multiple %d", skuID, quantityEach, mult)
	}
	return nil
}

// opSetSkuOrderRules configures a SKU's order multiple and/or a per-supplier
// minimum order quantity, preserving whichever setting is not being updated.
func (a *App) opSetSkuOrderRules(req Request) (any, *AppError) {
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	mult, hasMult, ap := req.optionalIntStrict("order_multiple_each")
	if ap != nil {
		return nil, ap
	}
	if hasMult && mult < 1 {
		return nil, errf("INVALID_VALUE", "field \"order_multiple_each\" must be >= 1")
	}

	supplierID, hasSupplier, ap := req.optionalNonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	moq, hasMOQ, ap := req.optionalIntStrict("moq_each")
	if ap != nil {
		return nil, ap
	}
	if hasMOQ && moq < 1 {
		return nil, errf("INVALID_VALUE", "field \"moq_each\" must be >= 1")
	}
	if hasSupplier != hasMOQ {
		return nil, errf("INVALID_VALUE", "fields \"supplier_id\" and \"moq_each\" must be provided together")
	}
	if !hasMult && !hasSupplier {
		return nil, errf("INVALID_VALUE",
			"must provide \"order_multiple_each\" or both \"supplier_id\" and \"moq_each\"")
	}
	if hasSupplier && !a.supplierValidForSKU(sku, supplierID) {
		return nil, errf("SUPPLIER_MISMATCH",
			"supplier %q is not a valid supplier for sku %q", supplierID, skuID)
	}

	if hasMult {
		a.orderMultiples[skuID] = mult
	}
	if hasSupplier {
		a.supplierMOQs[packKey{skuID: skuID, supplierID: supplierID}] = moq
	}

	moqs := map[string]int64{}
	for key, value := range a.supplierMOQs {
		if key.skuID == skuID {
			moqs[key.supplierID] = value
		}
	}
	return map[string]any{
		"sku_id":              skuID,
		"order_multiple_each": a.orderMultipleFor(skuID),
		"supplier_moqs":       moqs,
	}, nil
}
