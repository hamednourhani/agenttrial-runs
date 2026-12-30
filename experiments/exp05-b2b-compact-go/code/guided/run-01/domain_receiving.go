package main

// opCreateSupplierPO registers an upstream supplier purchase order.
func (a *App) opCreateSupplierPO(req Request) (any, *AppError) {
	spoID, ap := req.nonEmptyStr("spo_id")
	if ap != nil {
		return nil, ap
	}
	supplierID, ap := req.nonEmptyStr("supplier_id")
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
	if !validUnit(unit) {
		return nil, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
	}
	if _, ok := a.suppliers[supplierID]; !ok {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if !a.supplierValidForSKU(sku, supplierID) {
		return nil, errf("SUPPLIER_MISMATCH", "sku %q belongs to supplier %q", skuID, sku.SupplierID)
	}
	if _, exists := a.supplierPOs[spoID]; exists {
		return nil, errf("DUPLICATE_ID", "supplier po %q already exists", spoID)
	}
	pack, ap := a.resolvePack(sku, supplierID, true)
	if ap != nil {
		return nil, ap
	}
	orderedEach, ap := convertQuantityWithPack(pack, quantity, unit)
	if ap != nil {
		return nil, ap
	}
	if moq := a.moqFor(skuID, supplierID); orderedEach < moq {
		return nil, errf("MOQ_NOT_MET",
			"order of %d each is below the minimum order quantity %d for sku %q and supplier %q",
			orderedEach, moq, skuID, supplierID)
	}
	if orderedEach%pack.UnitsPerCase != 0 {
		return nil, errf("CASE_MULTIPLE_VIOLATION",
			"order of %d each is not a whole number of cases (%d each per case) for sku %q and supplier %q",
			orderedEach, pack.UnitsPerCase, skuID, supplierID)
	}
	spo := &SupplierPO{
		SPOID:        spoID,
		SupplierID:   supplierID,
		DCID:         dcID,
		SKUID:        skuID,
		OrderedEach:  orderedEach,
		ReceivedEach: 0,
		Status:       "CREATED",
	}
	a.supplierPOs[spoID] = spo
	return spo, nil
}

// opAcknowledgeSupplierPO transitions a CREATED supplier PO to ACKNOWLEDGED.
func (a *App) opAcknowledgeSupplierPO(req Request) (any, *AppError) {
	spoID, ap := req.nonEmptyStr("spo_id")
	if ap != nil {
		return nil, ap
	}
	spo, ok := a.supplierPOs[spoID]
	if !ok {
		return nil, errf("NOT_FOUND", "supplier po %q does not exist", spoID)
	}
	if spo.Status != "CREATED" {
		return nil, errf("INVALID_STATE", "supplier po %q in status %q cannot be acknowledged", spoID, spo.Status)
	}
	spo.Status = "ACKNOWLEDGED"
	return spo, nil
}

// opReceiveSupplierGoods records a goods-received note against an acknowledged
// supplier PO and credits DC available stock from the external vendor.
func (a *App) opReceiveSupplierGoods(req Request) (any, *AppError) {
	grnID, ap := req.nonEmptyStr("grn_id")
	if ap != nil {
		return nil, ap
	}
	spoID, ap := req.nonEmptyStr("spo_id")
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
	if a.grnIDs[grnID] {
		return nil, errf("DUPLICATE_ID", "grn %q already exists", grnID)
	}
	spo, ok := a.supplierPOs[spoID]
	if !ok {
		return nil, errf("NOT_FOUND", "supplier po %q does not exist", spoID)
	}
	if spo.Status != "ACKNOWLEDGED" && spo.Status != "PARTIALLY_RECEIVED" {
		return nil, errf("INVALID_STATE", "supplier po %q in status %q cannot be received", spoID, spo.Status)
	}
	sku, ok := a.skus[spo.SKUID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", spo.SKUID)
	}
	// The supplier PO's own supplier determines the pack sizes used to
	// interpret CASE/PALLET quantities on this receipt.
	pack, ap := a.resolvePack(sku, spo.SupplierID, true)
	if ap != nil {
		return nil, ap
	}
	receivedEach, ap := convertQuantityWithPack(pack, quantity, unit)
	if ap != nil {
		return nil, ap
	}
	if receivedEach > spo.OrderedEach-spo.ReceivedEach {
		return nil, errf("OVER_RECEIPT", "receipt of %d each exceeds remaining %d each for supplier po %q",
			receivedEach, spo.OrderedEach-spo.ReceivedEach, spoID)
	}

	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("GRN:" + grnID),
		FromBucket:   bucketExternalVendor,
		ToBucket:     dcAvailableBucket(spo.DCID),
		SKUID:        spo.SKUID,
		QuantityEach: receivedEach,
	})
	a.grnIDs[grnID] = true
	spo.ReceivedEach += receivedEach
	if spo.ReceivedEach == spo.OrderedEach {
		spo.Status = "RECEIVED"
	} else {
		spo.Status = "PARTIALLY_RECEIVED"
	}
	a.recordEvent(eventSPOReceived, spo.SPOID, "", spo.DCID, spo.SKUID, receivedEach, 0)
	return map[string]any{
		"grn_id":              grnID,
		"spo_id":              spoID,
		"dc_id":               spo.DCID,
		"sku_id":              spo.SKUID,
		"received_each":       receivedEach,
		"total_received_each": spo.ReceivedEach,
		"status":              spo.Status,
	}, nil
}
