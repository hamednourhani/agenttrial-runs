package main

// opCreateRMA opens a reverse-logistics return: store on-hand stock moves into
// the DC quarantine bucket and the return's total credit is recorded for the
// later credit reversal performed by dispose_rma.
func (a *App) opCreateRMA(req Request) (any, *AppError) {
	rmaID, ap := req.nonEmptyStr("rma_id")
	if ap != nil {
		return nil, ap
	}
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	dcID, ap := req.nonEmptyStr("dc_id")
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
	unitCredit, ap := req.nonNegativeInt("unit_credit")
	if ap != nil {
		return nil, ap
	}
	reason, ap := req.nonEmptyStr("reason")
	if ap != nil {
		return nil, ap
	}

	if !validUnit(unit) {
		return nil, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
	}
	if _, exists := a.rmas[rmaID]; exists {
		return nil, errf("DUPLICATE_ID", "rma %q already exists", rmaID)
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

	quantityEach, ap := convertQuantityToEach(sku, quantity, unit)
	if ap != nil {
		return nil, ap
	}
	storeBucket := storeOnHandBucket(storeID)
	if a.balance(storeBucket, skuID) < quantityEach {
		return nil, errf("INSUFFICIENT_STOCK",
			"store %q holds insufficient on-hand stock for sku %q", storeID, skuID)
	}
	totalCredit, ap := mulInt64(quantityEach, unitCredit)
	if ap != nil {
		return nil, ap
	}
	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("RMA:" + rmaID),
		FromBucket:   storeBucket,
		ToBucket:     dcQuarantineBucket(dcID),
		SKUID:        skuID,
		QuantityEach: quantityEach,
	})

	rma := &RMA{
		RMAID:        rmaID,
		StoreID:      storeID,
		DCID:         dcID,
		SKUID:        skuID,
		QuantityEach: quantityEach,
		TotalCredit:  totalCredit,
		Reason:       reason,
		Status:       "IN_QUARANTINE",
	}
	a.rmas[rmaID] = rma
	a.recordEvent(eventRMACreated, rma.RMAID, rma.StoreID, rma.DCID,
		rma.SKUID, rma.QuantityEach, rma.TotalCredit)
	return rma, nil
}

// opDisposeRMA resolves a quarantined RMA either back into DC available stock
// or out to the vendor in exchange for vendor credit, and reverses the return's
// credit against the store's credit used.
func (a *App) opDisposeRMA(req Request) (any, *AppError) {
	rmaID, ap := req.nonEmptyStr("rma_id")
	if ap != nil {
		return nil, ap
	}
	disposition, ap := req.nonEmptyStr("disposition")
	if ap != nil {
		return nil, ap
	}
	if disposition != "RESTOCK" && disposition != "RETURN_TO_VENDOR" {
		return nil, errf("INVALID_DISPOSITION", "disposition %q must be RESTOCK or RETURN_TO_VENDOR", disposition)
	}
	rma, ok := a.rmas[rmaID]
	if !ok {
		return nil, errf("NOT_FOUND", "rma %q does not exist", rmaID)
	}
	if rma.Status != "IN_QUARANTINE" {
		return nil, errf("INVALID_STATE", "rma %q in status %q cannot be disposed", rmaID, rma.Status)
	}
	sku, ok := a.skus[rma.SKUID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", rma.SKUID)
	}
	if _, ok := a.stores[rma.StoreID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", rma.StoreID)
	}

	var toBucket, newStatus string
	switch disposition {
	case "RESTOCK":
		if a.isFrozen(rma.DCID, rma.SKUID) {
			return nil, errf("LOCATION_FROZEN",
				"location (%s, %s) is frozen pending reconciliation", rma.DCID, rma.SKUID)
		}
		toBucket = dcAvailableBucket(rma.DCID)
		newStatus = "RESTOCKED"
	case "RETURN_TO_VENDOR":
		toBucket = vendorCreditBucket(sku.SupplierID)
		newStatus = "RETURNED_TO_VENDOR"
	}

	// The reversal targets the (store, supplier) bucket the SKU's credit belongs
	// to, floored at that bucket's used credit; the reported figure is the sum
	// of credit_used across every supplier bucket of the store.
	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("RMA-DISPOSE:" + rmaID),
		FromBucket:   dcQuarantineBucket(rma.DCID),
		ToBucket:     toBucket,
		SKUID:        rma.SKUID,
		QuantityEach: rma.QuantityEach,
	})
	a.refundSupplierCredit(rma.StoreID, sku.SupplierID, rma.TotalCredit)
	storeCreditUsed := a.totalCreditUsed(rma.StoreID)
	rma.Status = newStatus
	a.recordEvent(eventRMADisposed, rma.RMAID, rma.StoreID, rma.DCID,
		rma.SKUID, rma.QuantityEach, rma.TotalCredit)

	return map[string]any{
		"rma_id":            rma.RMAID,
		"store_id":          rma.StoreID,
		"dc_id":             rma.DCID,
		"sku_id":            rma.SKUID,
		"quantity_each":     rma.QuantityEach,
		"total_credit":      rma.TotalCredit,
		"reason":            rma.Reason,
		"status":            rma.Status,
		"store_credit_used": storeCreditUsed,
	}, nil
}
