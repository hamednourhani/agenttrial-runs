package main

import "strconv"

// ---------------------------------------------------------------------------
// Task 07: dock-to-staging cross-docking
// ---------------------------------------------------------------------------

func dcInboundDockBucket(dcID string) string { return "DC:" + dcID + ":INBOUND_DOCK" }
func dcOutboundStagingBucket(dcID string) string {
	return "DC:" + dcID + ":OUTBOUND_STAGING"
}

type crossDockResult struct {
	GRNID                  string `json:"grn_id"`
	SPOID                  string `json:"spo_id"`
	DCID                   string `json:"dc_id"`
	SKUID                  string `json:"sku_id"`
	TargetPOID             string `json:"target_po_id"`
	StagedPOID             string `json:"staged_po_id"`
	StagedEach             int64  `json:"staged_each"`
	RemainingBackorderEach int64  `json:"remaining_backorder_each"`
	SPOStatus              string `json:"spo_status"`
}

type crossDockATPResult struct {
	DCID            string `json:"dc_id"`
	SKUID           string `json:"sku_id"`
	AsOfDate        string `json:"as_of_date"`
	AvailableEach   int64  `json:"available_each"`
	StagedEach      int64  `json:"staged_each"`
	InboundDockEach int64  `json:"inbound_dock_each"`
	NetATPEach      int64  `json:"net_atp_each"`
}

// nextCrossDockChildID returns the next staged child PO id
// ("<target_po_id>-CD-<n>") together with the sequence number it used. The
// counter is per target PO and only advanced when the cross-dock commits.
func (s *State) nextCrossDockChildID(targetPOID string) (string, int64) {
	n := s.crossDockSeq[targetPOID]
	for {
		n++
		id := targetPOID + "-CD-" + strconv.FormatInt(n, 10)
		if _, exists := s.pos[id]; !exists {
			return id, n
		}
	}
}

// ---------------------------------------------------------------------------
// receive_cross_dock
// ---------------------------------------------------------------------------

func (s *State) opReceiveCrossDock(r request) (any, *apiError) {
	grnID, aerr := r.reqNonEmpty("grn_id")
	if aerr != nil {
		return nil, aerr
	}
	spoID, aerr := r.reqNonEmpty("spo_id")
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
	targetPOID, aerr := r.reqNonEmpty("target_po_id")
	if aerr != nil {
		return nil, aerr
	}

	// GRN ids are shared with receive_supplier_goods.
	if s.grnIDs[grnID] {
		return nil, errf("DUPLICATE_ID", "grn_id %q has already been used", grnID)
	}
	spo, ok := s.spos[spoID]
	if !ok {
		return nil, errf("NOT_FOUND", "spo %q does not exist", spoID)
	}
	if spo.Status != "ACKNOWLEDGED" && spo.Status != "PARTIALLY_RECEIVED" {
		return nil, errf("INVALID_STATUS",
			"spo %q has status %q and cannot be cross-docked against", spoID, spo.Status)
	}
	sku, exists := s.skus[spo.SKUID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", spo.SKUID)
	}
	unitsPerCase, casesPerPallet, aerr := s.resolvePackForSKU(sku, spo.SupplierID, true)
	if aerr != nil {
		return nil, aerr
	}
	qtyEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	newReceived, ok := addNonNeg(spo.ReceivedEach, qtyEach)
	if !ok || newReceived > spo.OrderedEach {
		return nil, errf("OVER_RECEIPT",
			"receipt of %d would exceed ordered quantity %d (already received %d)",
			qtyEach, spo.OrderedEach, spo.ReceivedEach)
	}

	po, exists := s.pos[targetPOID]
	if !exists {
		return nil, errf("NOT_FOUND", "po %q does not exist", targetPOID)
	}
	if po.Status != "BACKORDERED" {
		return nil, errf("INVALID_STATUS",
			"po %q has status %q, expected BACKORDERED", targetPOID, po.Status)
	}
	if po.DCID != spo.DCID {
		return nil, errf("DC_MISMATCH",
			"po %q belongs to dc %q, not %q", targetPOID, po.DCID, spo.DCID)
	}
	lineIdx := -1
	for i, line := range po.Lines {
		if line.SKUID != spo.SKUID {
			continue
		}
		if lineIdx >= 0 {
			return nil, errf("VALIDATION_ERROR",
				"po %q has more than one line for sku %q", targetPOID, spo.SKUID)
		}
		lineIdx = i
	}
	if lineIdx < 0 {
		return nil, errf("VALIDATION_ERROR",
			"po %q has no line for sku %q", targetPOID, spo.SKUID)
	}
	if s.isFrozen(spo.DCID, spo.SKUID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", spo.SKUID, spo.DCID)
	}
	lineEach := po.Lines[lineIdx].QuantityEach
	if qtyEach > lineEach {
		return nil, errf("VALIDATION_ERROR",
			"cross-dock quantity %d exceeds backordered line quantity %d for po %q",
			qtyEach, lineEach, targetPOID)
	}

	if _, exists := s.stores[po.StoreID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", po.StoreID)
	}
	unitPrice := po.UnitPrice
	cost, ok := mulNonNeg(qtyEach, unitPrice)
	if !ok {
		return nil, errf("CREDIT_LIMIT_EXCEEDED", "cross-dock cost overflow")
	}
	// The charged credit bucket follows the target PO line's supplier.
	creditSupplier := s.poLineSupplier(po, spo.SKUID)
	if aerr := s.checkCreditCharges(po.StoreID, map[string]int64{creditSupplier: cost}); aerr != nil {
		return nil, aerr
	}

	// Derived values, computed before any state mutation.
	fullCrossDock := qtyEach == lineEach

	var stagedPOID string
	var childSeq int64
	var remaining int64
	var newTargetCost int64
	var childCost int64
	if fullCrossDock {
		stagedPOID = targetPOID
		remaining = 0
	} else {
		stagedPOID, childSeq = s.nextCrossDockChildID(targetPOID)
		for i, line := range po.Lines {
			q := line.QuantityEach
			if i == lineIdx {
				q = lineEach - qtyEach
			}
			v, ok := addNonNeg(remaining, q)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "backorder quantity overflow")
			}
			remaining = v
		}
		newTargetCost, ok = mulNonNeg(remaining, unitPrice)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "total cost overflow")
		}
		childCost, ok = mulNonNeg(qtyEach, unitPrice)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "total cost overflow")
		}
	}

	// All checks passed: apply mutations atomically.
	inboundBucket := dcInboundDockBucket(spo.DCID)
	stagingBucket := dcOutboundStagingBucket(spo.DCID)
	s.applyMovement(Movement{
		MovementID:   s.genMovementID("XDOCK:" + grnID),
		FromBucket:   bucketExternalVendor,
		ToBucket:     inboundBucket,
		SKUID:        spo.SKUID,
		QuantityEach: qtyEach,
	})
	s.applyMovement(Movement{
		MovementID:   s.genMovementID("XDOCK-STAGE:" + grnID),
		FromBucket:   inboundBucket,
		ToBucket:     stagingBucket,
		SKUID:        spo.SKUID,
		QuantityEach: qtyEach,
	})
	s.grnIDs[grnID] = true

	spo.ReceivedEach = newReceived
	if spo.ReceivedEach == spo.OrderedEach {
		spo.Status = "RECEIVED"
	} else {
		spo.Status = "PARTIALLY_RECEIVED"
	}
	s.chargeCredit(po.StoreID, creditSupplier, cost)

	if fullCrossDock {
		zero := int64(0)
		po.Status = "STAGED"
		po.StagedPOID = targetPOID
		po.RemainingBackorderEach = &zero
		po.CreditEntries = append(po.CreditEntries,
			creditEntry{SKUID: spo.SKUID, SupplierID: creditSupplier, QuantityEach: qtyEach})
		if po.LineSuppliers == nil {
			po.LineSuppliers = map[string]string{}
		}
		if _, set := po.LineSuppliers[spo.SKUID]; !set {
			po.LineSuppliers[spo.SKUID] = creditSupplier
		}
	} else {
		po.Lines[lineIdx].QuantityEach = lineEach - qtyEach
		po.TotalCost = newTargetCost
		po.StagedPOID = stagedPOID
		po.RemainingBackorderEach = &remaining
		s.crossDockSeq[targetPOID] = childSeq
		s.pos[stagedPOID] = &PurchaseOrder{
			POID:          stagedPOID,
			StoreID:       po.StoreID,
			DCID:          po.DCID,
			Status:        "STAGED",
			TotalCost:     childCost,
			Lines:         []POLine{{SKUID: spo.SKUID, QuantityEach: qtyEach}},
			UnitPrice:     unitPrice,
			CreditEntries: []creditEntry{{SKUID: spo.SKUID, SupplierID: creditSupplier, QuantityEach: qtyEach}},
			LineSuppliers: map[string]string{spo.SKUID: creditSupplier},
		}
	}

	s.appendEvent(eventPOStaged, stagedPOID, optStrPtr(po.StoreID), optStrPtr(spo.DCID), optStrPtr(spo.SKUID), qtyEach, cost)

	return crossDockResult{
		GRNID:                  grnID,
		SPOID:                  spoID,
		DCID:                   spo.DCID,
		SKUID:                  spo.SKUID,
		TargetPOID:             targetPOID,
		StagedPOID:             stagedPOID,
		StagedEach:             qtyEach,
		RemainingBackorderEach: remaining,
		SPOStatus:              spo.Status,
	}, nil
}

// ---------------------------------------------------------------------------
// get_cross_dock_atp
// ---------------------------------------------------------------------------

func (s *State) opGetCrossDockATP(r request) (any, *apiError) {
	dcID, aerr := r.reqNonEmpty("dc_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	asOfDate, aerr := s.resolveAsOfDate(r)
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, exists := s.skus[skuID]; !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	available := s.balance(dcAvailableBucket(dcID), skuID)
	var expired int64
	for _, lot := range s.lotsFor(dcID, skuID) {
		if lot.AvailableEach <= 0 || lot.ExpiryDate > asOfDate {
			continue
		}
		combined, ok := addNonNeg(expired, lot.AvailableEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "expired lot quantity overflow")
		}
		expired = combined
	}
	available -= expired

	staged := s.balance(dcOutboundStagingBucket(dcID), skuID)
	inboundDock := s.balance(dcInboundDockBucket(dcID), skuID)

	var inboundPO int64
	for _, spo := range s.spos {
		if spo.DCID != dcID || spo.SKUID != skuID {
			continue
		}
		switch spo.Status {
		case "CREATED", "ACKNOWLEDGED", "PARTIALLY_RECEIVED":
			remaining := spo.OrderedEach - spo.ReceivedEach
			if remaining > 0 {
				combined, ok := addNonNeg(inboundPO, remaining)
				if !ok {
					return nil, errf("VALIDATION_ERROR", "inbound PO quantity overflow")
				}
				inboundPO = combined
			}
		}
	}

	var inTransit int64
	for _, tr := range s.transfers {
		if tr.ToDCID != dcID || tr.SKUID != skuID || tr.Status != "IN_TRANSIT" {
			continue
		}
		combined, ok := addNonNeg(inTransit, tr.QuantityEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "in-transit quantity overflow")
		}
		inTransit = combined
	}

	var backordered int64
	for _, po := range s.pos {
		if po.DCID != dcID || po.Status != "BACKORDERED" {
			continue
		}
		for _, line := range po.Lines {
			if line.SKUID != skuID {
				continue
			}
			combined, ok := addNonNeg(backordered, line.QuantityEach)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "backordered quantity overflow")
			}
			backordered = combined
		}
	}

	netATP := available + inboundPO + inTransit - backordered

	return crossDockATPResult{
		DCID:            dcID,
		SKUID:           skuID,
		AsOfDate:        asOfDate,
		AvailableEach:   available,
		StagedEach:      staged,
		InboundDockEach: inboundDock,
		NetATPEach:      netATP,
	}, nil
}
