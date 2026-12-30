package main

// submitPOInput is the fully validated, aggregated form of a submit_po request,
// shared by every execution path (single DC, affinity routed, split).
type submitPOInput struct {
	poID       string
	storeID    string
	dcID       string
	hasDCID    bool
	allowSplit bool
	unitPrice  int64
	// expiresAt is the reservation expiry date derived from optional ttl_days
	// (empty means the reservation never expires).
	expiresAt string

	// demand carries the aggregated per-(sku, supplier) groups plus the per-SKU
	// totals used for availability, order multiples and affinity routing.
	demand *poDemand
	// order is the unique SKU list in first-seen order; aggregated maps each SKU
	// to its total Each demand.
	order      []string
	aggregated map[string]int64
	// lines are the aggregated (sku, supplier) PO lines, each remembering its
	// supplier so credit is charged to and refunded from the right bucket.
	lines []POLine

	totalEach int64
	totalCost int64
	// requestedCharges is the full requested cost split per touched supplier;
	// it gates the order atomically before anything is reserved or charged.
	requestedCharges []supplierCharge
}

// poLineGroup is one aggregated (sku, supplier) demand of a PO request.
type poLineGroup struct {
	skuID        string
	supplierID   string
	quantityEach int64
}

// poDemand is the aggregated demand of a PO request: per-(sku, supplier) groups
// in first-seen order plus the per-SKU totals derived from them.
type poDemand struct {
	groups     []poLineGroup
	order      []string
	aggregated map[string]int64
	groupIdx   map[packKey]int
}

// lines materializes the aggregated demand as PO lines, one per SKU in
// first-seen order. Credit is tracked separately per (sku, supplier) group, so
// a SKU ordered from several suppliers still reports a single aggregated line.
func (d *poDemand) lines() []POLine {
	lines := make([]POLine, 0, len(d.order))
	for _, skuID := range d.order {
		lines = append(lines, POLine{SKUID: skuID, QuantityEach: d.aggregated[skuID]})
	}
	return lines
}

// groupCopies returns a defensive copy of the aggregated (sku, supplier) groups.
func (d *poDemand) groupCopies() []poLineGroup {
	groups := make([]poLineGroup, len(d.groups))
	copy(groups, d.groups)
	return groups
}

// aggregatePOLines converts requested lines to Each and aggregates repeated
// (sku, supplier) demand in first-seen order. A line's supplier is its own
// supplier_id when provided, otherwise the SKU's default registered supplier.
func (a *App) aggregatePOLines(rawLines []any) (*poDemand, *AppError) {
	demand := &poDemand{
		aggregated: make(map[string]int64, len(rawLines)),
		groupIdx:   make(map[packKey]int, len(rawLines)),
	}
	for i, raw := range rawLines {
		m, ok := raw.(map[string]any)
		if !ok {
			return nil, errf("INVALID_TYPE", "lines[%d] must be a JSON object", i)
		}
		line := Request(m)
		skuID, ap := line.nonEmptyStr("sku_id")
		if ap != nil {
			return nil, ap
		}
		quantity, ap := line.positiveInt("quantity")
		if ap != nil {
			return nil, ap
		}
		unit, ap := line.nonEmptyStr("unit")
		if ap != nil {
			return nil, ap
		}
		if !validUnit(unit) {
			return nil, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
		}
		sku, ok := a.skus[skuID]
		if !ok {
			return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
		}
		supplierID, hasSupplier, ap := line.optionalNonEmptyStr("supplier_id")
		if ap != nil {
			return nil, ap
		}
		lineSupplier := sku.SupplierID
		if hasSupplier {
			lineSupplier = supplierID
		}
		each, ap := a.convertForSupplier(sku, supplierID, hasSupplier, quantity, unit)
		if ap != nil {
			return nil, ap
		}
		key := packKey{skuID: skuID, supplierID: lineSupplier}
		if gi, seen := demand.groupIdx[key]; seen {
			total, ap := addInt64(demand.groups[gi].quantityEach, each)
			if ap != nil {
				return nil, ap
			}
			demand.groups[gi].quantityEach = total
		} else {
			demand.groupIdx[key] = len(demand.groups)
			demand.groups = append(demand.groups, poLineGroup{
				skuID:        skuID,
				supplierID:   lineSupplier,
				quantityEach: each,
			})
		}
		if prev, seen := demand.aggregated[skuID]; seen {
			total, ap := addInt64(prev, each)
			if ap != nil {
				return nil, ap
			}
			demand.aggregated[skuID] = total
		} else {
			demand.order = append(demand.order, skuID)
			demand.aggregated[skuID] = each
		}
	}
	return demand, nil
}

// parseSubmitPO validates the request envelope and line structure without
// mutating any state.
func (a *App) parseSubmitPO(req Request) (*submitPOInput, *AppError) {
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	dcID, hasDCID, ap := req.optionalNonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	unitPrice, ap := req.nonNegativeInt("unit_price")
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
	allowSplit, ap := req.optionalBool("allow_split")
	if ap != nil {
		return nil, ap
	}
	expiresAt, ap := a.resolveTTLDays(req)
	if ap != nil {
		return nil, ap
	}

	if _, ok := a.stores[storeID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if hasDCID {
		if _, ok := a.dcs[dcID]; !ok {
			return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
		}
	}
	if _, exists := a.pos[poID]; exists {
		return nil, errf("DUPLICATE_ID", "po %q already exists", poID)
	}

	demand, ap := a.aggregatePOLines(rawLines)
	if ap != nil {
		return nil, ap
	}

	// Every aggregated SKU quantity must respect the SKU's order multiple.
	for _, skuID := range demand.order {
		if ap := a.checkOrderMultiple(skuID, demand.aggregated[skuID]); ap != nil {
			return nil, ap
		}
	}

	var totalEach int64
	for _, skuID := range demand.order {
		total, ap := addInt64(totalEach, demand.aggregated[skuID])
		if ap != nil {
			return nil, ap
		}
		totalEach = total
	}
	totalCost, ap := mulInt64(totalEach, unitPrice)
	if ap != nil {
		return nil, ap
	}

	lines := demand.lines()
	requestedCharges, ap := supplierChargesForGroups(demand.groups, unitPrice)
	if ap != nil {
		return nil, ap
	}

	return &submitPOInput{
		poID:             poID,
		storeID:          storeID,
		dcID:             dcID,
		hasDCID:          hasDCID,
		allowSplit:       allowSplit,
		unitPrice:        unitPrice,
		demand:           demand,
		order:            demand.order,
		aggregated:       demand.aggregated,
		lines:            lines,
		totalEach:        totalEach,
		totalCost:        totalCost,
		requestedCharges: requestedCharges,
		expiresAt:        expiresAt,
	}, nil
}

// reserveLines moves each line from DC AVAILABLE into DC RESERVED under the
// given PO identity. Callers must have verified availability beforehand.
func (a *App) reserveLines(poID, dcID string, lines []POLine) {
	availableBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	for _, line := range lines {
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID("PO:" + poID + ":" + line.SKUID),
			FromBucket:   availableBucket,
			ToBucket:     reservedBucket,
			SKUID:        line.SKUID,
			QuantityEach: line.QuantityEach,
		})
	}
}

// opSubmitPO validates and atomically reserves stock for a store replenishment
// purchase order, optionally routing by store affinity and splitting partially
// available orders into immediate and backorder children.
func (a *App) opSubmitPO(req Request) (any, *AppError) {
	in, ap := a.parseSubmitPO(req)
	if ap != nil {
		return nil, ap
	}
	if in.hasDCID {
		return a.submitPOAtDC(in, in.dcID)
	}

	priority, ok := a.dcPriorityFor(in.storeID)
	if !ok {
		return nil, errf("AFFINITY_NOT_CONFIGURED", "store %q has no dc affinity configured", in.storeID)
	}
	if in.allowSplit {
		dcID, ap := a.selectBestSplitDC(priority, in.order, in.aggregated)
		if ap != nil {
			return nil, ap
		}
		return a.submitPOAtDC(in, dcID)
	}
	dcID, ap := a.selectFullFulfillmentDC(priority, in.order, in.aggregated)
	if ap != nil {
		return nil, ap
	}
	return a.submitPOAtDC(in, dcID)
}

// submitPOAtDC applies the shared frozen-location and full-order credit
// invariants at a resolved DC, then dispatches to the all-or-nothing or split
// execution path. Credit is checked per touched (store, supplier) bucket
// atomically: every supplier must fit the full requested cost before any bucket
// is charged.
func (a *App) submitPOAtDC(in *submitPOInput, dcID string) (any, *AppError) {
	if skuID, frozen := a.firstFrozenSKU(dcID, in.order); frozen {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", dcID, skuID)
	}
	if ap := a.checkSupplierCharges(in.storeID, in.requestedCharges); ap != nil {
		return nil, ap
	}
	if !in.allowSplit {
		return a.submitAllOrNothing(in, dcID)
	}
	return a.submitSplit(in, dcID)
}

// submitAllOrNothing reserves every aggregated line or fails with no effects.
func (a *App) submitAllOrNothing(in *submitPOInput, dcID string) (any, *AppError) {
	availableBucket := dcAvailableBucket(dcID)
	for _, skuID := range in.order {
		if a.balance(availableBucket, skuID) < in.aggregated[skuID] {
			return nil, errf("INSUFFICIENT_AVAILABLE", "dc %q has insufficient available stock for sku %q", dcID, skuID)
		}
	}
	a.reserveLines(in.poID, dcID, in.lines)
	a.chargeSupplierCharges(in.storeID, in.requestedCharges)
	po := &PO{
		POID:      in.poID,
		StoreID:   in.storeID,
		DCID:      dcID,
		Status:    "RESERVED",
		TotalCost: in.totalCost,
		UnitPrice: in.unitPrice,
		Lines:     in.lines,
		Groups:    in.demand.groupCopies(),
		ExpiresAt: in.expiresAt,
	}
	po.recordCreditCharges(in.requestedCharges)
	a.pos[in.poID] = po
	a.recordEvent(eventPOReserved, po.POID, po.StoreID, po.DCID,
		poSingleSKUID(po.Lines), in.totalEach, in.totalCost)
	return po.detail(), nil
}

// submitSplit partitions aggregated demand into immediately reservable and
// backordered portions, emitting child POs when both are non-empty. Immediate
// reservations are charged per touched (store, supplier) bucket; the backorder
// portion is never charged (the full requested cost was already checked).
func (a *App) submitSplit(in *submitPOInput, dcID string) (any, *AppError) {
	availableBucket := dcAvailableBucket(dcID)
	immediateLines := make([]POLine, 0, len(in.order))
	backorderLines := make([]POLine, 0, len(in.order))
	immediateBySKU := make(map[string]int64, len(in.order))
	var immediateEach, backorderEach int64

	// Immediate reservations happen in whole order multiples per SKU; anything
	// below one multiple (or beyond the DC balance) is backordered.
	for _, skuID := range in.order {
		requested := in.aggregated[skuID]
		available := a.balance(availableBucket, skuID)
		if available < 0 {
			available = 0
		}
		immediate := available
		if immediate > requested {
			immediate = requested
		}
		immediate = floorToMultiple(immediate, a.orderMultipleFor(skuID))
		immediateBySKU[skuID] = immediate
		if immediate > 0 {
			immediateLines = append(immediateLines, POLine{SKUID: skuID, QuantityEach: immediate})
			total, ap := addInt64(immediateEach, immediate)
			if ap != nil {
				return nil, ap
			}
			immediateEach = total
		}
		if backorder := requested - immediate; backorder > 0 {
			backorderLines = append(backorderLines, POLine{SKUID: skuID, QuantityEach: backorder})
			total, ap := addInt64(backorderEach, backorder)
			if ap != nil {
				return nil, ap
			}
			backorderEach = total
		}
	}

	// Draw each SKU's immediate quantity from its supplier groups in first-seen
	// order so the immediate cost is charged (and refundable) per supplier.
	remainingImmediate := make(map[string]int64, len(in.order))
	for skuID, qty := range immediateBySKU {
		remainingImmediate[skuID] = qty
	}
	immediateGroups := make([]poLineGroup, 0, len(in.demand.groups))
	backorderGroups := make([]poLineGroup, 0, len(in.demand.groups))
	for _, group := range in.demand.groups {
		take := remainingImmediate[group.skuID]
		if take > group.quantityEach {
			take = group.quantityEach
		}
		if take < 0 {
			take = 0
		}
		remainingImmediate[group.skuID] -= take
		if take > 0 {
			immediateGroups = append(immediateGroups, poLineGroup{
				skuID:        group.skuID,
				supplierID:   group.supplierID,
				quantityEach: take,
			})
		}
		if rest := group.quantityEach - take; rest > 0 {
			backorderGroups = append(backorderGroups, poLineGroup{
				skuID:        group.skuID,
				supplierID:   group.supplierID,
				quantityEach: rest,
			})
		}
	}

	immediateCost, ap := mulInt64(immediateEach, in.unitPrice)
	if ap != nil {
		return nil, ap
	}
	backorderCost, ap := mulInt64(backorderEach, in.unitPrice)
	if ap != nil {
		return nil, ap
	}
	immediateCharges, ap := supplierChargesForGroups(immediateGroups, in.unitPrice)
	if ap != nil {
		return nil, ap
	}

	// Full availability: a single fully reserved PO, nothing backordered.
	if backorderEach == 0 {
		a.reserveLines(in.poID, dcID, in.lines)
		a.chargeSupplierCharges(in.storeID, in.requestedCharges)
		po := &PO{
			POID:      in.poID,
			StoreID:   in.storeID,
			DCID:      dcID,
			Status:    "RESERVED",
			TotalCost: in.totalCost,
			UnitPrice: in.unitPrice,
			Lines:     in.lines,
			Groups:    in.demand.groupCopies(),
			ExpiresAt: in.expiresAt,
		}
		po.recordCreditCharges(in.requestedCharges)
		a.pos[in.poID] = po
		a.recordEvent(eventPOReserved, po.POID, po.StoreID, po.DCID,
			poSingleSKUID(po.Lines), in.totalEach, in.totalCost)
		return po.detail(), nil
	}

	// Zero availability: a single backordered PO with no stock or credit effect.
	if immediateEach == 0 {
		po := &PO{
			POID:      in.poID,
			StoreID:   in.storeID,
			DCID:      dcID,
			Status:    "BACKORDERED",
			TotalCost: 0,
			UnitPrice: in.unitPrice,
			Lines:     in.lines,
			Groups:    in.demand.groupCopies(),
		}
		a.pos[in.poID] = po
		return po.detail(), nil
	}

	// Partial availability: root SPLIT PO plus an immediate and a backorder child.
	childIDA := in.poID + "-A"
	childIDB := in.poID + "-B"
	if _, exists := a.pos[childIDA]; exists {
		return nil, errf("DUPLICATE_ID", "po %q already exists", childIDA)
	}
	if _, exists := a.pos[childIDB]; exists {
		return nil, errf("DUPLICATE_ID", "po %q already exists", childIDB)
	}

	a.reserveLines(childIDA, dcID, immediateLines)
	a.chargeSupplierCharges(in.storeID, immediateCharges)

	childA := &PO{
		POID:       childIDA,
		StoreID:    in.storeID,
		DCID:       dcID,
		Status:     "RESERVED",
		TotalCost:  immediateCost,
		UnitPrice:  in.unitPrice,
		Lines:      immediateLines,
		Groups:     immediateGroups,
		ExpiresAt:  in.expiresAt,
		ParentPOID: in.poID,
	}
	childA.recordCreditCharges(immediateCharges)
	childB := &PO{
		POID:       childIDB,
		StoreID:    in.storeID,
		DCID:       dcID,
		Status:     "BACKORDERED",
		TotalCost:  backorderCost,
		UnitPrice:  in.unitPrice,
		Lines:      backorderLines,
		Groups:     backorderGroups,
		ParentPOID: in.poID,
	}
	root := &PO{
		POID:      in.poID,
		StoreID:   in.storeID,
		DCID:      dcID,
		Status:    "SPLIT",
		TotalCost: immediateCost,
		UnitPrice: in.unitPrice,
		Lines:     in.lines,
		Groups:    in.demand.groupCopies(),
		Children:  []string{childIDA, childIDB},
	}
	a.pos[childIDA] = childA
	a.pos[childIDB] = childB
	a.pos[in.poID] = root
	a.recordEvent(eventPOReserved, childA.POID, childA.StoreID, childA.DCID,
		poSingleSKUID(childA.Lines), immediateEach, immediateCost)
	return root.detail(), nil
}

func (a *App) opGetPO(req Request) (any, *AppError) {
	poID, ap := req.nonEmptyStr("po_id")
	if ap != nil {
		return nil, ap
	}
	po, ok := a.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	return po.detail(), nil
}
