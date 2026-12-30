package main

// validateStockMovement parses and validates the shared fields of stock_in and
// stock_out, returning the converted Each quantity. No state is mutated.
func (a *App) validateStockMovement(req Request) (movementID, dcID, skuID string, quantityEach int64, ap *AppError) {
	movementID, ap = req.nonEmptyStr("movement_id")
	if ap != nil {
		return
	}
	dcID, ap = req.nonEmptyStr("dc_id")
	if ap != nil {
		return
	}
	skuID, ap = req.nonEmptyStr("sku_id")
	if ap != nil {
		return
	}
	quantity, qap := req.positiveInt("quantity")
	if qap != nil {
		ap = qap
		return
	}
	unit, uap := req.nonEmptyStr("unit")
	if uap != nil {
		ap = uap
		return
	}
	if !validUnit(unit) {
		ap = errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
		return
	}
	if _, ok := a.dcs[dcID]; !ok {
		ap = errf("NOT_FOUND", "dc %q is not registered", dcID)
		return
	}
	sku, ok := a.skus[skuID]
	if !ok {
		ap = errf("NOT_FOUND", "sku %q is not registered", skuID)
		return
	}
	if a.movementIDs[movementID] {
		ap = errf("DUPLICATE_ID", "movement %q already exists", movementID)
		return
	}
	quantityEach, ap = convertQuantityToEach(sku, quantity, unit)
	return
}

func (a *App) opStockIn(req Request) (any, *AppError) {
	movementID, dcID, skuID, quantityEach, ap := a.validateStockMovement(req)
	if ap != nil {
		return nil, ap
	}
	toBucket := dcAvailableBucket(dcID)
	a.appendMovement(Movement{
		MovementID:   movementID,
		FromBucket:   bucketExternalVendor,
		ToBucket:     toBucket,
		SKUID:        skuID,
		QuantityEach: quantityEach,
	})
	return map[string]any{
		"movement_id":   movementID,
		"from_bucket":   bucketExternalVendor,
		"to_bucket":     toBucket,
		"sku_id":        skuID,
		"quantity_each": quantityEach,
	}, nil
}

func (a *App) opStockOut(req Request) (any, *AppError) {
	movementID, dcID, skuID, quantityEach, ap := a.validateStockMovement(req)
	if ap != nil {
		return nil, ap
	}
	fromBucket := dcAvailableBucket(dcID)
	if a.balance(fromBucket, skuID) < quantityEach {
		return nil, errf("INSUFFICIENT_STOCK", "bucket %q has insufficient stock for sku %q", fromBucket, skuID)
	}
	a.appendMovement(Movement{
		MovementID:   movementID,
		FromBucket:   fromBucket,
		ToBucket:     bucketOutboundConsumed,
		SKUID:        skuID,
		QuantityEach: quantityEach,
	})
	return map[string]any{
		"movement_id":   movementID,
		"from_bucket":   fromBucket,
		"to_bucket":     bucketOutboundConsumed,
		"sku_id":        skuID,
		"quantity_each": quantityEach,
	}, nil
}

func (a *App) opGetBalance(req Request) (any, *AppError) {
	bucket, ap := req.nonEmptyStr("bucket")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	return map[string]any{
		"bucket":        bucket,
		"sku_id":        skuID,
		"quantity_each": a.balance(bucket, skuID),
	}, nil
}

func (a *App) opExportLedger(req Request) (any, *AppError) {
	movements := make([]Movement, len(a.movements))
	copy(movements, a.movements)
	return map[string]any{"movements": movements}, nil
}
