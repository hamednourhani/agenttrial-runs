package main

import "fmt"

// opReceiveCrossDock receives inbound supplier goods and routes them straight
// to outbound staging for a specific BACKORDERED store PO, bypassing
// DC:<dc>:AVAILABLE entirely. Every rule is validated before any ledger,
// credit, supplier PO or replenishment PO mutation so failures are atomic.
func (a *App) opReceiveCrossDock(req Request) (any, *AppError) {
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
	targetPOID, ap := req.nonEmptyStr("target_po_id")
	if ap != nil {
		return nil, ap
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

	po, ok := a.pos[targetPOID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", targetPOID)
	}
	if po.Status != "BACKORDERED" {
		return nil, errf("INVALID_STATE", "target po %q in status %q is not backordered", targetPOID, po.Status)
	}
	if po.DCID != spo.DCID {
		return nil, errf("PO_MISMATCH",
			"target po %q is routed to dc %q, not dc %q of supplier po %q", targetPOID, po.DCID, spo.DCID, spoID)
	}
	lineIdx := -1
	for i, line := range po.Lines {
		if line.SKUID != spo.SKUID {
			continue
		}
		if lineIdx >= 0 {
			return nil, errf("PO_MISMATCH",
				"target po %q has more than one line for sku %q", targetPOID, spo.SKUID)
		}
		lineIdx = i
	}
	if lineIdx < 0 {
		return nil, errf("PO_MISMATCH",
			"target po %q has no line for sku %q at dc %q", targetPOID, spo.SKUID, spo.DCID)
	}
	if a.isFrozen(spo.DCID, spo.SKUID) {
		return nil, errf("LOCATION_FROZEN",
			"location (%s, %s) is frozen pending reconciliation", spo.DCID, spo.SKUID)
	}

	sku, ok := a.skus[spo.SKUID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", spo.SKUID)
	}
	// The supplier PO's own supplier determines the pack factors interpreting
	// CASE/PALLET quantities.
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
	targetLineEach := po.Lines[lineIdx].QuantityEach
	if receivedEach > targetLineEach {
		return nil, errf("EXCEEDS_PO_LINE",
			"cross-dock of %d each exceeds the %d each backordered on po %q for sku %q",
			receivedEach, targetLineEach, targetPOID, spo.SKUID)
	}

	if _, ok := a.stores[po.StoreID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", po.StoreID)
	}
	creditCost, ap := mulInt64(receivedEach, po.UnitPrice)
	if ap != nil {
		return nil, ap
	}
	// Cross-docked goods are charged to the supplier PO's own supplier bucket.
	charges := []supplierCharge{{supplierID: spo.SupplierID, amount: creditCost}}
	if ap := a.checkSupplierCharges(po.StoreID, charges); ap != nil {
		return nil, ap
	}

	full := receivedEach == targetLineEach
	remaining := targetLineEach - receivedEach
	var stagedPOID string
	var child *PO
	if full {
		stagedPOID = po.POID
	} else {
		remainingCost, ap := mulInt64(remaining, po.UnitPrice)
		if ap != nil {
			return nil, ap
		}
		stagedCost, ap := mulInt64(receivedEach, po.UnitPrice)
		if ap != nil {
			return nil, ap
		}
		childID := a.nextCrossDockChildID(targetPOID)
		child = &PO{
			POID:      childID,
			StoreID:   po.StoreID,
			DCID:      po.DCID,
			Status:    "STAGED",
			TotalCost: stagedCost,
			UnitPrice: po.UnitPrice,
			Lines:     []POLine{{SKUID: spo.SKUID, QuantityEach: receivedEach}},
			Groups: []poLineGroup{{
				skuID:        spo.SKUID,
				supplierID:   spo.SupplierID,
				quantityEach: receivedEach,
			}},
		}
		po.Lines[lineIdx].QuantityEach = remaining
		po.TotalCost = remainingCost
		po.reduceCreditGroup(spo.SKUID, spo.SupplierID, receivedEach)
		stagedPOID = childID
	}

	// Two ledger legs: vendor -> inbound dock, then inbound dock -> staging.
	// DC:<dc>:AVAILABLE is never touched.
	inboundBucket := dcInboundDockBucket(spo.DCID)
	stagingBucket := dcOutboundStagingBucket(spo.DCID)
	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("GRN:" + grnID),
		FromBucket:   bucketExternalVendor,
		ToBucket:     inboundBucket,
		SKUID:        spo.SKUID,
		QuantityEach: receivedEach,
	})
	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("CROSSDOCK:" + grnID),
		FromBucket:   inboundBucket,
		ToBucket:     stagingBucket,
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
	a.chargeSupplierCharges(po.StoreID, charges)

	if child != nil {
		child.recordCreditCharges(charges)
		a.pos[child.POID] = child
	} else {
		po.Status = "STAGED"
		po.recordCreditCharges(charges)
	}
	a.recordEvent(eventPOStaged, stagedPOID, po.StoreID, spo.DCID,
		spo.SKUID, receivedEach, creditCost)

	return map[string]any{
		"grn_id":                   grnID,
		"spo_id":                   spoID,
		"dc_id":                    spo.DCID,
		"sku_id":                   spo.SKUID,
		"target_po_id":             targetPOID,
		"staged_po_id":             stagedPOID,
		"staged_each":              receivedEach,
		"remaining_backorder_each": remaining,
		"spo_status":               spo.Status,
	}, nil
}

// nextCrossDockChildID allocates the next staged child id for a target PO,
// starting at "<target_po_id>-CD-1" and incrementing per partial cross-dock.
func (a *App) nextCrossDockChildID(targetPOID string) string {
	for {
		a.crossDockSeq[targetPOID]++
		id := fmt.Sprintf("%s-CD-%d", targetPOID, a.crossDockSeq[targetPOID])
		if _, exists := a.pos[id]; !exists {
			return id
		}
	}
}

// opGetCrossDockATP reports the cross-dock aware available-to-promise view of a
// (dc, sku) location: non-expired available stock, outbound staged stock,
// inbound dock stock and the shared net-ATP figure (which excludes staged
// stock).
func (a *App) opGetCrossDockATP(req Request) (any, *AppError) {
	dcID, ap := req.nonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	asOfDate, ap := a.resolveAsOfDate(req)
	if ap != nil {
		return nil, ap
	}

	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	availableEach := a.balance(dcAvailableBucket(dcID), skuID)
	expiredExposure, ap := a.expiredExposureEach(dcID, skuID, asOfDate)
	if ap != nil {
		return nil, ap
	}
	availableEach, ap = addSignedInt64(availableEach, -expiredExposure)
	if ap != nil {
		return nil, ap
	}

	inboundPOEach, ap := a.inboundSupplierPOEach(dcID, skuID)
	if ap != nil {
		return nil, ap
	}
	inTransitInEach, ap := a.inboundTransferEach(dcID, skuID)
	if ap != nil {
		return nil, ap
	}
	backorderedEach, ap := a.backorderedPOEach(dcID, skuID)
	if ap != nil {
		return nil, ap
	}
	netATP, ap := computeNetATPEach(availableEach, inboundPOEach, inTransitInEach, backorderedEach)
	if ap != nil {
		return nil, ap
	}

	return map[string]any{
		"dc_id":             dcID,
		"sku_id":            skuID,
		"as_of_date":        asOfDate,
		"available_each":    availableEach,
		"staged_each":       a.balance(dcOutboundStagingBucket(dcID), skuID),
		"inbound_dock_each": a.balance(dcInboundDockBucket(dcID), skuID),
		"net_atp_each":      netATP,
	}, nil
}
