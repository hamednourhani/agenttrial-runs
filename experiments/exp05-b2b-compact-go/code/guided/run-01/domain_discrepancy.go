package main

// opRecordStoreDiscrepancyReceipt records a store delivery that is damaged or
// short. Every shipped unit is conserved: good units land in store on-hand,
// damaged plus short units land in LOSS:UNSELLABLE, and nothing leaves
// IN_TRANSIT without being accounted for.
func (a *App) opRecordStoreDiscrepancyReceipt(req Request) (any, *AppError) {
	receiptID, ap := req.nonEmptyStr("receipt_id")
	if ap != nil {
		return nil, ap
	}
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	goodEach, ap := req.nonNegativeInt("good_each")
	if ap != nil {
		return nil, ap
	}
	damagedEach, ap := req.nonNegativeInt("damaged_each")
	if ap != nil {
		return nil, ap
	}

	if a.discrepancyReceipts[receiptID] {
		return nil, errf("DUPLICATE_ID", "receipt %q already exists", receiptID)
	}
	po, ok := a.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	if po.Status != "DISPATCHED" {
		return nil, errf("INVALID_STATE", "po %q in status %q cannot receive a discrepancy receipt", poID, po.Status)
	}
	var shippedEach int64
	found := false
	for _, line := range po.Lines {
		if line.SKUID == skuID {
			shippedEach = line.QuantityEach
			found = true
			break
		}
	}
	if !found {
		return nil, errf("NOT_FOUND", "po %q has no line for sku %q", poID, skuID)
	}

	accounted, ap := addInt64(goodEach, damagedEach)
	if ap != nil {
		return nil, ap
	}
	if accounted > shippedEach {
		return nil, errf("OVER_RECEIPT",
			"good_each + damaged_each (%d) exceeds shipped_each (%d) for sku %q", accounted, shippedEach, skuID)
	}
	shortEach := shippedEach - accounted
	lossEach, ap := addInt64(damagedEach, shortEach)
	if ap != nil {
		return nil, ap
	}
	// The discrepancy credit is the loss valued at the PO's unit price; it is
	// computed before any mutation so an overflow aborts atomically.
	lossAmount, ap := mulInt64(lossEach, po.UnitPrice)
	if ap != nil {
		return nil, ap
	}

	storeBucket := storeOnHandBucket(po.StoreID)
	if goodEach > 0 {
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID("RECEIPT:" + receiptID + ":" + skuID + ":GOOD"),
			FromBucket:   bucketInTransit,
			ToBucket:     storeBucket,
			SKUID:        skuID,
			QuantityEach: goodEach,
		})
	}
	if lossEach > 0 {
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID("RECEIPT:" + receiptID + ":" + skuID + ":LOSS"),
			FromBucket:   bucketInTransit,
			ToBucket:     bucketLossUnsellable,
			SKUID:        skuID,
			QuantityEach: lossEach,
		})
	}

	status := "DELIVERED"
	if lossEach > 0 {
		status = "DELIVERED_WITH_DISCREPANCY"
	}
	po.Status = status
	a.discrepancyReceipts[receiptID] = true
	a.recordEvent(eventDiscrepancyRecorded, po.POID, po.StoreID, po.DCID,
		skuID, lossEach, lossAmount)

	return map[string]any{
		"receipt_id":   receiptID,
		"po_id":        poID,
		"store_id":     po.StoreID,
		"sku_id":       skuID,
		"shipped_each": shippedEach,
		"good_each":    goodEach,
		"damaged_each": damagedEach,
		"short_each":   shortEach,
		"status":       status,
	}, nil
}
