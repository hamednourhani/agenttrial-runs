package main

// Pre-dispatch PO cancellation, decrease-only amendment and the shared release
// semantics (reserved/staged stock back to DC AVAILABLE, FEFO lot restoration
// and store credit refund) used by cancel_po and by clock-driven expiry.

// cancellableStatuses are the leaf PO statuses whose own stock reservation can
// be released by cancel_po. Everything else (DISPATCHED, CANCELLED, EXPIRED,
// DELIVERED, DELIVERED_WITH_DISCREPANCY, RECEIPT_PENDING_DISPATCH) is rejected.
var cancellableStatuses = map[string]bool{
	"RESERVED":    true,
	"STAGED":      true,
	"BACKORDERED": true,
}

// poReleaseEach returns the stock Each that cancelling or expiring po would
// release, with overflow detection and no state mutation.
func poReleaseEach(po *PO) (int64, *AppError) {
	if po.Status == "RESERVED" || po.Status == "STAGED" {
		return poTotalEach(po)
	}
	return 0, nil
}

// applyPORelease releases a PO's reserved or staged stock back to DC AVAILABLE,
// restores any FEFO lot allocations, refunds the exact (store, supplier) credit
// buckets the PO charged and stamps the terminal status. Callers must verify
// po.Status is cancellable/expirable and pre-validate poReleaseEach so no
// failure can occur mid-apply.
func (a *App) applyPORelease(po *PO, verb, terminal string) (int64, int64, *AppError) {
	var released, refunded int64
	available := dcAvailableBucket(po.DCID)

	switch po.Status {
	case "RESERVED", "STAGED":
		total, ap := poTotalEach(po)
		if ap != nil {
			return 0, 0, ap
		}
		fromBucket := dcReservedBucket(po.DCID)
		if po.Status == "STAGED" {
			fromBucket = dcOutboundStagingBucket(po.DCID)
		}
		for _, line := range po.Lines {
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID(verb + ":" + po.POID + ":" + line.SKUID),
				FromBucket:   fromBucket,
				ToBucket:     available,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
		}
		if po.Status == "RESERVED" {
			for _, alloc := range po.LotAllocs {
				alloc.lot.ReservedEach -= alloc.quantityEach
				alloc.lot.AvailableEach += alloc.quantityEach
			}
		}
		released = total
		refund, ap := a.refundPOCredit(po)
		if ap != nil {
			return 0, 0, ap
		}
		refunded = refund

	case "BACKORDERED":
		// Nothing was reserved or charged for a backordered PO.
	}

	po.Status = terminal
	return released, refunded, nil
}

// refreshRootAfterChild recomputes a SPLIT / PARTIALLY_CANCELLED root status
// after one of its children became CANCELLED or EXPIRED.
func (a *App) refreshRootAfterChild(poID string) {
	po, ok := a.pos[poID]
	if !ok || po.ParentPOID == "" {
		return
	}
	root, ok := a.pos[po.ParentPOID]
	if !ok {
		return
	}
	if root.Status != "SPLIT" && root.Status != "PARTIALLY_CANCELLED" {
		return
	}
	allCancelled := true
	allExpired := len(root.Children) > 0
	for _, childID := range root.Children {
		child, ok := a.pos[childID]
		if !ok {
			allCancelled = false
			allExpired = false
			continue
		}
		if child.Status != "CANCELLED" {
			allCancelled = false
		}
		if child.Status != "EXPIRED" {
			allExpired = false
		}
	}
	switch {
	case allExpired:
		root.Status = "EXPIRED"
	case allCancelled:
		root.Status = "CANCELLED"
	default:
		root.Status = "PARTIALLY_CANCELLED"
	}
}

// opCancelPO cancels a pre-dispatch PO, releasing its reserved or staged stock,
// restoring FEFO lot allocations and refunding store credit. SPLIT and
// PARTIALLY_CANCELLED roots cascade atomically to all non-cancelled children.
func (a *App) opCancelPO(req Request) (any, *AppError) {
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	if _, ap := req.nonEmptyStr("reason"); ap != nil {
		return nil, ap
	}
	po, ok := a.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}

	isRoot := po.Status == "SPLIT" || po.Status == "PARTIALLY_CANCELLED"
	targets := make([]*PO, 0, 1)
	if isRoot {
		for _, childID := range po.Children {
			child, ok := a.pos[childID]
			if !ok {
				return nil, errf("INVALID_STATE", "child po %q of split root %q does not exist", childID, poID)
			}
			if child.Status == "CANCELLED" {
				continue
			}
			if !cancellableStatuses[child.Status] {
				return nil, errf("INVALID_STATE",
					"child po %q in status %q cannot be cancelled", childID, child.Status)
			}
			targets = append(targets, child)
		}
	} else {
		if !cancellableStatuses[po.Status] {
			return nil, errf("INVALID_STATE", "po %q in status %q cannot be cancelled", poID, po.Status)
		}
		targets = append(targets, po)
	}

	// Pre-validate every release before mutating anything so a cascade is atomic.
	for _, target := range targets {
		if _, ap := poReleaseEach(target); ap != nil {
			return nil, ap
		}
	}

	var released, refunded int64
	for _, target := range targets {
		r, f, ap := a.applyPORelease(target, "CANCEL", "CANCELLED")
		if ap != nil {
			return nil, ap
		}
		// One PO_CANCELLED event per leaf PO actually cancelled, carrying the
		// stock Each that leaf released and the credit it refunded.
		a.recordEvent(eventPOCancelled, target.POID, target.StoreID, target.DCID,
			poSingleSKUID(target.Lines), r, f)
		total, ap := addInt64(released, r)
		if ap != nil {
			return nil, ap
		}
		released = total
		refundSum, ap := addInt64(refunded, f)
		if ap != nil {
			return nil, ap
		}
		refunded = refundSum
	}

	if isRoot {
		po.Status = "CANCELLED"
	} else {
		a.refreshRootAfterChild(po.POID)
	}

	return map[string]any{
		"po_id":           poID,
		"status":          "CANCELLED",
		"released_each":   released,
		"refunded_credit": refunded,
	}, nil
}

// opAmendPO applies a decrease-only amendment to a RESERVED, non-FEFO leaf PO:
// each decreased SKU's delta returns from DC RESERVED to DC AVAILABLE, the
// matching credit is refunded and the PO lines/total_cost are updated.
func (a *App) opAmendPO(req Request) (any, *AppError) {
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	rawLines, ap := req.array("lines")
	if ap != nil {
		return nil, ap
	}
	if len(rawLines) == 0 {
		return nil, errf("INVALID_VALUE", "lines must be a non-empty list")
	}

	po, ok := a.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	if po.Status != "RESERVED" {
		return nil, errf("INVALID_STATE", "po %q in status %q cannot be amended", poID, po.Status)
	}
	if len(po.Children) > 0 {
		return nil, errf("INVALID_STATE", "split root po %q cannot be amended", poID)
	}
	if len(po.LotAllocs) > 0 {
		return nil, errf("INVALID_STATE", "FEFO lot-allocated po %q cannot be amended", poID)
	}

	demand, ap := a.aggregatePOLines(rawLines)
	if ap != nil {
		return nil, ap
	}
	existing := make(map[packKey]bool, len(po.Groups))
	skuGroupCount := make(map[string]int, len(po.Groups))
	soleGroupKey := make(map[string]packKey, len(po.Groups))
	for _, group := range po.Groups {
		key := packKey{skuID: group.skuID, supplierID: group.supplierID}
		existing[key] = true
		skuGroupCount[group.skuID]++
		soleGroupKey[group.skuID] = key
	}
	// newQtyByGroup maps the amendment's aggregated demand onto the PO's
	// existing (sku, supplier) groups. A group matches its own supplier group;
	// when the PO holds exactly one group for that SKU the amendment amends that
	// group, so an amendment need not repeat a submit-time supplier override.
	newQtyByGroup := make(map[packKey]int64, len(po.Groups))
	for _, group := range demand.groups {
		if skuGroupCount[group.skuID] == 0 {
			return nil, errf("INVALID_VALUE",
				"amendment may not introduce new sku %q", group.skuID)
		}
		key := packKey{skuID: group.skuID, supplierID: group.supplierID}
		if !existing[key] {
			if skuGroupCount[group.skuID] != 1 {
				return nil, errf("INVALID_VALUE",
					"amendment may not introduce supplier %q for sku %q", group.supplierID, group.skuID)
			}
			key = soleGroupKey[group.skuID]
		}
		total, ap := addInt64(newQtyByGroup[key], group.quantityEach)
		if ap != nil {
			return nil, ap
		}
		newQtyByGroup[key] = total
	}

	// Per-SKU totals of the amendment, used for the aggregated PO lines.
	newQtyBySKU := make(map[string]int64, len(po.Lines))
	newGroups := make([]poLineGroup, 0, len(po.Groups))
	deltaGroups := make([]poLineGroup, 0, len(po.Groups))
	for _, group := range po.Groups {
		newQty := newQtyByGroup[packKey{skuID: group.skuID, supplierID: group.supplierID}]
		if newQty > group.quantityEach {
			return nil, errf("INVALID_VALUE",
				"amendment may not increase sku %q from %d to %d each", group.skuID, group.quantityEach, newQty)
		}
		if delta := group.quantityEach - newQty; delta > 0 {
			deltaGroups = append(deltaGroups, poLineGroup{
				skuID:        group.skuID,
				supplierID:   group.supplierID,
				quantityEach: delta,
			})
		}
		if newQty == 0 {
			continue
		}
		newGroups = append(newGroups, poLineGroup{
			skuID:        group.skuID,
			supplierID:   group.supplierID,
			quantityEach: newQty,
		})
		sum, ap := addInt64(newQtyBySKU[group.skuID], newQty)
		if ap != nil {
			return nil, ap
		}
		newQtyBySKU[group.skuID] = sum
	}

	// Walk the existing line order, dropping any SKU omitted from the amendment.
	newLines := make([]POLine, 0, len(po.Lines))
	var newTotalEach, netReduction int64
	for _, line := range po.Lines {
		newQty := newQtyBySKU[line.SKUID]
		if newQty > line.QuantityEach {
			return nil, errf("INVALID_VALUE",
				"amendment may not increase sku %q from %d to %d each", line.SKUID, line.QuantityEach, newQty)
		}
		delta := line.QuantityEach - newQty
		total, ap := addInt64(netReduction, delta)
		if ap != nil {
			return nil, ap
		}
		netReduction = total
		if newQty == 0 {
			continue
		}
		if ap := a.checkOrderMultiple(line.SKUID, newQty); ap != nil {
			return nil, ap
		}
		newLines = append(newLines, POLine{SKUID: line.SKUID, QuantityEach: newQty})
		sum, ap := addInt64(newTotalEach, newQty)
		if ap != nil {
			return nil, ap
		}
		newTotalEach = sum
	}
	if newTotalEach == 0 {
		return nil, errf("INVALID_VALUE", "amendment may not reduce every line to zero")
	}
	if netReduction == 0 {
		return nil, errf("INVALID_VALUE", "amendment produces no net reduction")
	}

	newTotalCost, ap := mulInt64(newTotalEach, po.UnitPrice)
	if ap != nil {
		return nil, ap
	}

	reserved := dcReservedBucket(po.DCID)
	available := dcAvailableBucket(po.DCID)
	for _, group := range deltaGroups {
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID("AMEND:" + poID + ":" + group.skuID),
			FromBucket:   reserved,
			ToBucket:     available,
			SKUID:        group.skuID,
			QuantityEach: group.quantityEach,
		})
	}
	reductions, ap := supplierChargesForGroups(deltaGroups, po.UnitPrice)
	if ap != nil {
		return nil, ap
	}
	refunded, ap := a.reducePOCredit(po, reductions)
	if ap != nil {
		return nil, ap
	}
	po.Lines = newLines
	po.Groups = newGroups
	po.TotalCost = newTotalCost
	a.recordEvent(eventPOAmended, po.POID, po.StoreID, po.DCID,
		poSingleSKUID(newLines), netReduction, refunded)

	return map[string]any{
		"po_id":           poID,
		"status":          "RESERVED",
		"released_each":   netReduction,
		"refunded_credit": refunded,
		"total_cost":      newTotalCost,
		"lines":           newLines,
	}, nil
}
