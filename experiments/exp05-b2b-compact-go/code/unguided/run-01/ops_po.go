package main

import "fmt"

// ---------- Part 3: store replenishment PO submission ----------

func (s *State) submitPO(r reqMap) (any, *apiErr) {
	poID, e := r.trimmedStr("po_id")
	if e != nil {
		return nil, e
	}
	storeID, e := r.trimmedStr("store_id")
	if e != nil {
		return nil, e
	}
	dcID, e := r.trimmedStr("dc_id")
	if e != nil {
		return nil, e
	}
	unitPrice, e := r.integer("unit_price")
	if e != nil {
		return nil, e
	}
	if unitPrice < 0 {
		return nil, errCode("INVALID_VALUE", "unit_price must be >= 0")
	}
	linesRaw, e := r.array("lines")
	if e != nil {
		return nil, e
	}
	if len(linesRaw) == 0 {
		return nil, errCode("INVALID_VALUE", "lines must be a non-empty array")
	}

	st, ok := s.stores[storeID]
	if !ok {
		return nil, errCode("NOT_FOUND", "store %q is not registered", storeID)
	}
	dc, ok := s.dcs[dcID]
	if !ok {
		return nil, errCode("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, exists := s.pos[poID]; exists {
		return nil, errCode("DUPLICATE_ID", "po %q already exists", poID)
	}

	// Convert and aggregate line quantities (in EACH) per sku, first-seen order.
	order := make([]string, 0, len(linesRaw))
	agg := make(map[string]int64, len(linesRaw))
	for _, raw := range linesRaw {
		lm, ok := raw.(map[string]any)
		if !ok {
			return nil, errCode("INVALID_TYPE", "each line must be a JSON object")
		}
		lr := reqMap(lm)
		skuID, le := lr.trimmedStr("sku_id")
		if le != nil {
			return nil, le
		}
		qty, le := lr.integer("quantity")
		if le != nil {
			return nil, le
		}
		unit, le := lr.enumStr("unit", validUnits)
		if le != nil {
			return nil, le
		}
		sku, ok := s.skus[skuID]
		if !ok {
			return nil, errCode("NOT_FOUND", "sku %q is not registered", skuID)
		}
		if qty <= 0 {
			return nil, errCode("INVALID_VALUE", "line quantity must be > 0")
		}
		each, ce := convertQuantity(sku, qty, unit)
		if ce != nil {
			return nil, ce
		}
		if _, seen := agg[skuID]; !seen {
			order = append(order, skuID)
		}
		sum, ae := addInt64(agg[skuID], each)
		if ae != nil {
			return nil, ae
		}
		agg[skuID] = sum
	}

	lines := make([]POLine, 0, len(order))
	var totalEach int64
	for _, skuID := range order {
		lines = append(lines, POLine{SKUID: skuID, QuantityEach: agg[skuID]})
		sum, ae := addInt64(totalEach, agg[skuID])
		if ae != nil {
			return nil, ae
		}
		totalEach = sum
	}

	totalCost, ce := mulInt64(totalEach, unitPrice)
	if ce != nil {
		return nil, ce
	}

	// Credit invariant.
	if st.CreditUsed+totalCost > st.CreditLimit {
		return nil, errCode("CREDIT_LIMIT_EXCEEDED",
			"store %q credit limit exceeded: used %d + cost %d > limit %d",
			st.StoreID, st.CreditUsed, totalCost, st.CreditLimit)
	}

	// Availability invariant for every aggregated SKU.
	avail := dcAvailableBucket(dc.DCID)
	for _, ln := range lines {
		if s.balance(avail, ln.SKUID) < ln.QuantityEach {
			return nil, errCode("INSUFFICIENT_STOCK",
				"bucket %q has insufficient stock for sku %q", avail, ln.SKUID)
		}
	}

	// All checks passed: apply reservations atomically.
	reserved := dcReservedBucket(dc.DCID)
	for _, ln := range lines {
		mvID := s.uniqueMovementID(fmt.Sprintf("PO:%s:%s", poID, ln.SKUID))
		s.applyMovement(Movement{
			MovementID:   mvID,
			FromBucket:   avail,
			ToBucket:     reserved,
			SKUID:        ln.SKUID,
			QuantityEach: ln.QuantityEach,
		})
	}
	st.CreditUsed += totalCost

	po := &PurchaseOrder{
		POID:      poID,
		StoreID:   st.StoreID,
		DCID:      dc.DCID,
		Status:    "RESERVED",
		TotalCost: totalCost,
		Lines:     lines,
	}
	s.pos[poID] = po
	return po, nil
}

func (s *State) getPO(r reqMap) (any, *apiErr) {
	poID, e := r.trimmedStr("po_id")
	if e != nil {
		return nil, e
	}
	po, ok := s.pos[poID]
	if !ok {
		return nil, errCode("NOT_FOUND", "po %q does not exist", poID)
	}
	return po, nil
}

// ---------- Part 4: inbound supplier receiving ----------

func (s *State) createSupplierPO(r reqMap) (any, *apiErr) {
	spoID, e := r.trimmedStr("spo_id")
	if e != nil {
		return nil, e
	}
	supID, e := r.trimmedStr("supplier_id")
	if e != nil {
		return nil, e
	}
	dcID, e := r.trimmedStr("dc_id")
	if e != nil {
		return nil, e
	}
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

	if _, ok := s.suppliers[supID]; !ok {
		return nil, errCode("NOT_FOUND", "supplier %q is not registered", supID)
	}
	dc, ok := s.dcs[dcID]
	if !ok {
		return nil, errCode("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, ok := s.skus[skuID]
	if !ok {
		return nil, errCode("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if _, exists := s.spos[spoID]; exists {
		return nil, errCode("DUPLICATE_ID", "supplier po %q already exists", spoID)
	}
	if sku.SupplierID != supID {
		return nil, errCode("SUPPLIER_MISMATCH",
			"sku %q belongs to supplier %q, not %q", skuID, sku.SupplierID, supID)
	}
	if qty <= 0 {
		return nil, errCode("INVALID_VALUE", "quantity must be > 0")
	}
	orderedEach, ce := convertQuantity(sku, qty, unit)
	if ce != nil {
		return nil, ce
	}

	spo := &SupplierPO{
		SPOID:        spoID,
		SupplierID:   supID,
		DCID:         dc.DCID,
		SKUID:        sku.SKUID,
		OrderedEach:  orderedEach,
		ReceivedEach: 0,
		Status:       "CREATED",
	}
	s.spos[spoID] = spo
	return spo, nil
}

func (s *State) acknowledgeSupplierPO(r reqMap) (any, *apiErr) {
	spoID, e := r.trimmedStr("spo_id")
	if e != nil {
		return nil, e
	}
	spo, ok := s.spos[spoID]
	if !ok {
		return nil, errCode("NOT_FOUND", "supplier po %q does not exist", spoID)
	}
	if spo.Status != "CREATED" {
		return nil, errCode("INVALID_STATE",
			"supplier po %q cannot be acknowledged from status %q", spoID, spo.Status)
	}
	spo.Status = "ACKNOWLEDGED"
	return spo, nil
}

func (s *State) receiveSupplierGoods(r reqMap) (any, *apiErr) {
	grnID, e := r.trimmedStr("grn_id")
	if e != nil {
		return nil, e
	}
	spoID, e := r.trimmedStr("spo_id")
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

	if s.grns[grnID] {
		return nil, errCode("DUPLICATE_ID", "grn %q already exists", grnID)
	}
	spo, ok := s.spos[spoID]
	if !ok {
		return nil, errCode("NOT_FOUND", "supplier po %q does not exist", spoID)
	}
	if spo.Status != "ACKNOWLEDGED" && spo.Status != "PARTIALLY_RECEIVED" {
		return nil, errCode("INVALID_STATE",
			"supplier po %q cannot receive goods from status %q", spoID, spo.Status)
	}
	if qty <= 0 {
		return nil, errCode("INVALID_VALUE", "quantity must be > 0")
	}
	sku := s.skus[spo.SKUID]
	receiptEach, ce := convertQuantity(sku, qty, unit)
	if ce != nil {
		return nil, ce
	}
	if spo.ReceivedEach+receiptEach > spo.OrderedEach {
		return nil, errCode("OVER_RECEIPT",
			"receipt of %d would exceed ordered quantity %d for supplier po %q",
			receiptEach, spo.OrderedEach, spoID)
	}

	// Everything validated: apply the movement and update the supplier PO.
	mvID := s.uniqueMovementID("GRN:" + grnID)
	s.applyMovement(Movement{
		MovementID:   mvID,
		FromBucket:   bucketExternalVendor,
		ToBucket:     dcAvailableBucket(spo.DCID),
		SKUID:        spo.SKUID,
		QuantityEach: receiptEach,
	})
	s.grns[grnID] = true
	spo.ReceivedEach += receiptEach
	if spo.ReceivedEach == spo.OrderedEach {
		spo.Status = "RECEIVED"
	} else {
		spo.Status = "PARTIALLY_RECEIVED"
	}

	return GRNResult{
		GRNID:             grnID,
		SPOID:             spo.SPOID,
		DCID:              spo.DCID,
		SKUID:             spo.SKUID,
		ReceivedEach:      receiptEach,
		TotalReceivedEach: spo.ReceivedEach,
		Status:            spo.Status,
	}, nil
}

// ---------- Part 5: WMS shipment event ingestion ----------

func (s *State) ingestWMSDispatch(r reqMap) (any, *apiErr) {
	eventID, e := r.trimmedStr("event_id")
	if e != nil {
		return nil, e
	}
	idemKey, e := r.trimmedStr("idempotency_key")
	if e != nil {
		return nil, e
	}
	poID, e := r.trimmedStr("po_id")
	if e != nil {
		return nil, e
	}
	shipmentID, e := r.trimmedStr("shipment_id")
	if e != nil {
		return nil, e
	}

	// Idempotency: replay the stored success response for a known key.
	if prior, ok := s.dispatchByEvent[eventID]; ok {
		return prior, nil
	}
	if prior, ok := s.dispatchByIdem[idemKey]; ok {
		return prior, nil
	}

	po, ok := s.pos[poID]
	if !ok {
		return nil, errCode("NOT_FOUND", "po %q does not exist", poID)
	}
	if po.Status != "RESERVED" {
		return nil, errCode("INVALID_STATE",
			"po %q cannot be dispatched from status %q", poID, po.Status)
	}

	reserved := dcReservedBucket(po.DCID)
	var totalDispatched int64
	for _, ln := range po.Lines {
		sum, ae := addInt64(totalDispatched, ln.QuantityEach)
		if ae != nil {
			return nil, ae
		}
		totalDispatched = sum
	}

	for _, ln := range po.Lines {
		mvID := s.uniqueMovementID(fmt.Sprintf("DISPATCH:%s:%s", eventID, ln.SKUID))
		s.applyMovement(Movement{
			MovementID:   mvID,
			FromBucket:   reserved,
			ToBucket:     bucketInTransit,
			SKUID:        ln.SKUID,
			QuantityEach: ln.QuantityEach,
		})
	}
	po.Status = "DISPATCHED"

	result := &DispatchResult{
		EventID:             eventID,
		IdempotencyKey:      idemKey,
		POID:                po.POID,
		ShipmentID:          shipmentID,
		DCID:                po.DCID,
		Status:              "DISPATCHED",
		TotalDispatchedEach: totalDispatched,
	}
	s.dispatchByEvent[eventID] = result
	s.dispatchByIdem[idemKey] = result
	return result, nil
}
