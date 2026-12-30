package main

// ---------------------------------------------------------------------------
// Task 05: out-of-order event handling, store receipt discrepancies & RMA
// ---------------------------------------------------------------------------

const bucketLossUnsellable = "LOSS:UNSELLABLE"

func storeOnHandBucket(storeID string) string { return "STORE:" + storeID + ":ON_HAND" }
func dcQuarantineBucket(dcID string) string   { return "DC:" + dcID + ":QUARANTINE" }
func vendorCreditBucket(supplierID string) string {
	return "VENDOR_CREDIT:" + supplierID
}

type storeReceiptResult struct {
	EventID           string  `json:"event_id"`
	IdempotencyKey    string  `json:"idempotency_key"`
	POID              string  `json:"po_id"`
	ShipmentID        string  `json:"shipment_id"`
	StoreID           string  `json:"store_id"`
	Status            string  `json:"status"`
	TotalReceivedEach int64   `json:"total_received_each"`
	Anomaly           *string `json:"anomaly"`
}

type discrepancyReceiptResult struct {
	ReceiptID   string `json:"receipt_id"`
	POID        string `json:"po_id"`
	StoreID     string `json:"store_id"`
	SKUID       string `json:"sku_id"`
	ShippedEach int64  `json:"shipped_each"`
	GoodEach    int64  `json:"good_each"`
	DamagedEach int64  `json:"damaged_each"`
	ShortEach   int64  `json:"short_each"`
	Status      string `json:"status"`
}

type RMA struct {
	RMAID        string `json:"rma_id"`
	StoreID      string `json:"store_id"`
	DCID         string `json:"dc_id"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
	TotalCredit  int64  `json:"total_credit"`
	Reason       string `json:"reason"`
	Status       string `json:"status"`
}

type disposeRMAResult struct {
	RMA
	StoreCreditUsed int64 `json:"store_credit_used"`
}

// poLineAggregate sums PO lines per SKU and returns the order of first
// appearance, the per-SKU totals, and the grand total.
func poLineAggregate(po *PurchaseOrder) ([]string, map[string]int64, int64, bool) {
	order := make([]string, 0, len(po.Lines))
	totals := make(map[string]int64, len(po.Lines))
	var sum int64
	for _, line := range po.Lines {
		if _, seen := totals[line.SKUID]; !seen {
			order = append(order, line.SKUID)
		}
		v, ok := addNonNeg(totals[line.SKUID], line.QuantityEach)
		if !ok {
			return nil, nil, 0, false
		}
		totals[line.SKUID] = v
		s, ok := addNonNeg(sum, line.QuantityEach)
		if !ok {
			return nil, nil, 0, false
		}
		sum = s
	}
	return order, totals, sum, true
}

// ---------------------------------------------------------------------------
// Part 1: idempotent, order-independent store receipt ingestion
// ---------------------------------------------------------------------------

func (s *State) opIngestStoreReceipt(r request) (any, *apiError) {
	eventID, aerr := r.reqNonEmpty("event_id")
	if aerr != nil {
		return nil, aerr
	}
	idempotencyKey, aerr := r.reqNonEmpty("idempotency_key")
	if aerr != nil {
		return nil, aerr
	}
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	shipmentID, aerr := r.reqNonEmpty("shipment_id")
	if aerr != nil {
		return nil, aerr
	}

	// Idempotency first: replay the exact original success response.
	if raw, ok := s.receiptByEvent[eventID]; ok {
		return rawJSON(raw), nil
	}
	if raw, ok := s.receiptByKey[idempotencyKey]; ok {
		return rawJSON(raw), nil
	}

	po, ok := s.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}

	order, totals, grandTotal, ok := poLineAggregate(po)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "receipt quantity overflow")
	}

	switch po.Status {
	case "DISPATCHED":
		if po.ShipmentID != shipmentID {
			return nil, errf("SHIPMENT_MISMATCH",
				"shipment %q does not match dispatched shipment %q for po %q",
				shipmentID, po.ShipmentID, poID)
		}
		for _, skuID := range order {
			if s.balance(bucketInTransit, skuID) < totals[skuID] {
				return nil, errf("INSUFFICIENT_STOCK",
					"insufficient in-transit stock for sku %q", skuID)
			}
		}
		storeBucket := storeOnHandBucket(po.StoreID)
		for _, skuID := range order {
			mid := s.genMovementID("RECV:" + eventID)
			s.applyMovement(Movement{
				MovementID:   mid,
				FromBucket:   bucketInTransit,
				ToBucket:     storeBucket,
				SKUID:        skuID,
				QuantityEach: totals[skuID],
			})
		}
		po.Status = "DELIVERED"
		s.appendEvent(eventGoodsReceived, poID, optStrPtr(po.StoreID), optStrPtr(po.DCID), singleSKUPtr(po.Lines), grandTotal, po.TotalCost)

		result := storeReceiptResult{
			EventID:           eventID,
			IdempotencyKey:    idempotencyKey,
			POID:              poID,
			ShipmentID:        shipmentID,
			StoreID:           po.StoreID,
			Status:            "DELIVERED",
			TotalReceivedEach: grandTotal,
			Anomaly:           nil,
		}
		raw := okBytes(result)
		s.receiptByEvent[eventID] = raw
		s.receiptByKey[idempotencyKey] = raw
		return rawJSON(raw), nil

	case "RESERVED":
		// Out-of-order: record the pending receipt without touching the ledger.
		po.ShipmentID = shipmentID
		po.Status = "RECEIPT_PENDING_DISPATCH"

		anomaly := "OUT_OF_ORDER_RECEIPT"
		result := storeReceiptResult{
			EventID:           eventID,
			IdempotencyKey:    idempotencyKey,
			POID:              poID,
			ShipmentID:        shipmentID,
			StoreID:           po.StoreID,
			Status:            "RECEIPT_PENDING_DISPATCH",
			TotalReceivedEach: grandTotal,
			Anomaly:           &anomaly,
		}
		raw := okBytes(result)
		s.receiptByEvent[eventID] = raw
		s.receiptByKey[idempotencyKey] = raw
		return rawJSON(raw), nil

	default:
		return nil, errf("INVALID_STATUS",
			"po %q has status %q and cannot receive a store receipt", poID, po.Status)
	}
}

// ---------------------------------------------------------------------------
// Part 2 / 1: store receipt discrepancies
// ---------------------------------------------------------------------------

func (s *State) opRecordStoreDiscrepancyReceipt(r request) (any, *apiError) {
	receiptID, aerr := r.reqNonEmpty("receipt_id")
	if aerr != nil {
		return nil, aerr
	}
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	goodEach, aerr := r.reqInt("good_each")
	if aerr != nil {
		return nil, aerr
	}
	if goodEach < 0 {
		return nil, errf("VALIDATION_ERROR", "good_each must be >= 0")
	}
	damagedEach, aerr := r.reqInt("damaged_each")
	if aerr != nil {
		return nil, aerr
	}
	if damagedEach < 0 {
		return nil, errf("VALIDATION_ERROR", "damaged_each must be >= 0")
	}
	if s.receiptIDs[receiptID] {
		return nil, errf("DUPLICATE_ID", "receipt_id %q has already been used", receiptID)
	}

	po, ok := s.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	if po.Status != "DISPATCHED" {
		return nil, errf("INVALID_STATUS",
			"po %q has status %q, expected DISPATCHED", poID, po.Status)
	}

	var shippedEach int64
	found := false
	for _, line := range po.Lines {
		if line.SKUID != skuID {
			continue
		}
		found = true
		v, ok := addNonNeg(shippedEach, line.QuantityEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "line quantity overflow for sku %q", skuID)
		}
		shippedEach = v
	}
	if !found {
		return nil, errf("NOT_FOUND", "po %q has no line for sku %q", poID, skuID)
	}

	accounted, ok := addNonNeg(goodEach, damagedEach)
	if !ok || accounted > shippedEach {
		return nil, errf("VALIDATION_ERROR",
			"good_each + damaged_each (%d + %d) exceeds shipped quantity %d",
			goodEach, damagedEach, shippedEach)
	}
	shortEach := shippedEach - accounted
	lossEach, ok := addNonNeg(damagedEach, shortEach)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "loss quantity overflow")
	}
	lossAmount, ok := mulNonNeg(lossEach, po.UnitPrice)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "discrepancy amount overflow")
	}

	if s.balance(bucketInTransit, skuID) < shippedEach {
		return nil, errf("INSUFFICIENT_STOCK",
			"insufficient in-transit stock for sku %q", skuID)
	}

	storeBucket := storeOnHandBucket(po.StoreID)
	if goodEach > 0 {
		mid := s.genMovementID("DISC-GOOD:" + receiptID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   bucketInTransit,
			ToBucket:     storeBucket,
			SKUID:        skuID,
			QuantityEach: goodEach,
		})
	}
	if lossEach > 0 {
		mid := s.genMovementID("DISC-LOSS:" + receiptID)
		s.applyMovement(Movement{
			MovementID:   mid,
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
	s.receiptIDs[receiptID] = true
	s.appendEvent(eventDiscrepancyRecorded, poID, optStrPtr(po.StoreID), optStrPtr(po.DCID), optStrPtr(skuID), lossEach, lossAmount)

	return discrepancyReceiptResult{
		ReceiptID:   receiptID,
		POID:        poID,
		StoreID:     po.StoreID,
		SKUID:       skuID,
		ShippedEach: shippedEach,
		GoodEach:    goodEach,
		DamagedEach: damagedEach,
		ShortEach:   shortEach,
		Status:      status,
	}, nil
}

// ---------------------------------------------------------------------------
// Part 2 / 2-3: reverse logistics (RMA)
// ---------------------------------------------------------------------------

func (s *State) opCreateRMA(r request) (any, *apiError) {
	rmaID, aerr := r.reqNonEmpty("rma_id")
	if aerr != nil {
		return nil, aerr
	}
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	dcID, aerr := r.reqNonEmpty("dc_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	quantity, aerr := r.reqInt("quantity")
	if aerr != nil {
		return nil, aerr
	}
	if quantity <= 0 {
		return nil, errf("VALIDATION_ERROR", "quantity must be > 0")
	}
	unit, aerr := r.reqString("unit")
	if aerr != nil {
		return nil, aerr
	}
	if !validUnit(unit) {
		return nil, errf("VALIDATION_ERROR", "invalid unit %q", unit)
	}
	unitCredit, aerr := r.reqInt("unit_credit")
	if aerr != nil {
		return nil, aerr
	}
	if unitCredit < 0 {
		return nil, errf("VALIDATION_ERROR", "unit_credit must be >= 0")
	}
	reason, aerr := r.reqNonEmpty("reason")
	if aerr != nil {
		return nil, aerr
	}

	if _, exists := s.rmas[rmaID]; exists {
		return nil, errf("DUPLICATE_ID", "rma_id %q already exists", rmaID)
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	qtyEach, ok := convertToEach(sku, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	totalCredit, ok := mulNonNeg(qtyEach, unitCredit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "total credit overflow")
	}

	storeBucket := storeOnHandBucket(storeID)
	if s.balance(storeBucket, skuID) < qtyEach {
		return nil, errf("INSUFFICIENT_STOCK",
			"insufficient on-hand stock in %q for sku %q", storeBucket, skuID)
	}

	mid := s.genMovementID("RMA:" + rmaID)
	s.applyMovement(Movement{
		MovementID:   mid,
		FromBucket:   storeBucket,
		ToBucket:     dcQuarantineBucket(dcID),
		SKUID:        skuID,
		QuantityEach: qtyEach,
	})

	rma := &RMA{
		RMAID:        rmaID,
		StoreID:      storeID,
		DCID:         dcID,
		SKUID:        skuID,
		QuantityEach: qtyEach,
		TotalCredit:  totalCredit,
		Reason:       reason,
		Status:       "IN_QUARANTINE",
	}
	s.rmas[rmaID] = rma
	s.appendEvent(eventRMACreated, rmaID, optStrPtr(storeID), optStrPtr(dcID), optStrPtr(skuID), qtyEach, totalCredit)
	return rma, nil
}

func (s *State) opDisposeRMA(r request) (any, *apiError) {
	rmaID, aerr := r.reqNonEmpty("rma_id")
	if aerr != nil {
		return nil, aerr
	}
	disposition, aerr := r.reqString("disposition")
	if aerr != nil {
		return nil, aerr
	}
	if disposition != "RESTOCK" && disposition != "RETURN_TO_VENDOR" {
		return nil, errf("VALIDATION_ERROR", "invalid disposition %q", disposition)
	}

	rma, exists := s.rmas[rmaID]
	if !exists {
		return nil, errf("NOT_FOUND", "rma %q does not exist", rmaID)
	}
	if rma.Status != "IN_QUARANTINE" {
		return nil, errf("INVALID_STATUS",
			"rma %q has status %q, expected IN_QUARANTINE", rmaID, rma.Status)
	}

	quarantineBucket := dcQuarantineBucket(rma.DCID)
	if s.balance(quarantineBucket, rma.SKUID) < rma.QuantityEach {
		return nil, errf("INSUFFICIENT_STOCK",
			"insufficient quarantine stock in %q for sku %q", quarantineBucket, rma.SKUID)
	}

	switch disposition {
	case "RESTOCK":
		if s.isFrozen(rma.DCID, rma.SKUID) {
			return nil, errf("SKU_FROZEN",
				"sku %q is frozen at dc %q", rma.SKUID, rma.DCID)
		}
		mid := s.genMovementID("RMA-RESTOCK:" + rmaID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   quarantineBucket,
			ToBucket:     dcAvailableBucket(rma.DCID),
			SKUID:        rma.SKUID,
			QuantityEach: rma.QuantityEach,
		})
		rma.Status = "RESTOCKED"
	case "RETURN_TO_VENDOR":
		sku, ok := s.skus[rma.SKUID]
		if !ok {
			return nil, errf("NOT_FOUND", "sku %q is not registered", rma.SKUID)
		}
		mid := s.genMovementID("RMA-VENDOR:" + rmaID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   quarantineBucket,
			ToBucket:     vendorCreditBucket(sku.SupplierID),
			SKUID:        rma.SKUID,
			QuantityEach: rma.QuantityEach,
		})
		rma.Status = "RETURNED_TO_VENDOR"
	}

	refundSupplierID := ""
	if sku, ok := s.skus[rma.SKUID]; ok {
		refundSupplierID = sku.SupplierID
	}
	s.refundCredit(rma.StoreID, refundSupplierID, rma.TotalCredit)
	used := s.storeCreditUsedTotal(rma.StoreID)
	s.appendEvent(eventRMADisposed, rmaID, optStrPtr(rma.StoreID), optStrPtr(rma.DCID), optStrPtr(rma.SKUID), rma.QuantityEach, rma.TotalCredit)

	return disposeRMAResult{RMA: *rma, StoreCreditUsed: used}, nil
}
