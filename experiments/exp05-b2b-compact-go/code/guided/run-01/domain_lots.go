package main

import "sort"

// bucketLossExpired is the sink bucket for quarantined expired stock.
const bucketLossExpired = "LOSS:EXPIRED"

// Lot is the lot-level (batch) tracking record of one DC receipt, carrying its
// expiry date and the three quantity buckets it can occupy. Lots are additive
// to the ledger: every lot quantity change also emits a ledger movement.
type Lot struct {
	LotID         string
	DCID          string
	SKUID         string
	ExpiryDate    string
	AvailableEach int64
	ReservedEach  int64
	ExpiredEach   int64
}

// LotDetail is the wire representation of a lot.
type LotDetail struct {
	LotID         string `json:"lot_id"`
	DCID          string `json:"dc_id"`
	SKUID         string `json:"sku_id"`
	ExpiryDate    string `json:"expiry_date"`
	AvailableEach int64  `json:"available_each"`
	ReservedEach  int64  `json:"reserved_each"`
	ExpiredEach   int64  `json:"expired_each"`
}

func (l *Lot) detail() LotDetail {
	return LotDetail{
		LotID:         l.LotID,
		DCID:          l.DCID,
		SKUID:         l.SKUID,
		ExpiryDate:    l.ExpiryDate,
		AvailableEach: l.AvailableEach,
		ReservedEach:  l.ReservedEach,
		ExpiredEach:   l.ExpiredEach,
	}
}

// lotAllocation is one FEFO consumption of a single lot.
type lotAllocation struct {
	lot          *Lot
	quantityEach int64
}

func (la lotAllocation) wire() map[string]any {
	return map[string]any{
		"lot_id":        la.lot.LotID,
		"expiry_date":   la.lot.ExpiryDate,
		"quantity_each": la.quantityEach,
	}
}

// lotsAtLocation returns every lot of a (dc, sku) pair in insertion order.
func (a *App) lotsAtLocation(dcID, skuID string) []*Lot {
	out := make([]*Lot, 0, len(a.lotOrder))
	for _, id := range a.lotOrder {
		lot, ok := a.lots[id]
		if !ok {
			continue
		}
		if lot.DCID == dcID && lot.SKUID == skuID {
			out = append(out, lot)
		}
	}
	return out
}

// sortLotsByFEFO orders lots by expiry_date ascending with lot_id ascending as
// the deterministic tie-break.
func sortLotsByFEFO(lots []*Lot) {
	sort.SliceStable(lots, func(i, j int) bool {
		if lots[i].ExpiryDate != lots[j].ExpiryDate {
			return lots[i].ExpiryDate < lots[j].ExpiryDate
		}
		return lots[i].LotID < lots[j].LotID
	})
}

// eligibleLots returns the lots of a (dc, sku) pair that may be reserved as of
// asOfDate (expiry_date > as_of_date) with positive available stock, ordered by
// First-Expired-First-Out. Untracked (non-lot) stock is never included.
func (a *App) eligibleLots(dcID, skuID, asOfDate string) []*Lot {
	lots := make([]*Lot, 0)
	for _, lot := range a.lotsAtLocation(dcID, skuID) {
		if lot.AvailableEach <= 0 {
			continue
		}
		if !dateEligible(lot.ExpiryDate, asOfDate) {
			continue
		}
		lots = append(lots, lot)
	}
	sortLotsByFEFO(lots)
	return lots
}

// opReceiveLot registers a new lot-tracked DC receipt and credits the DC
// available bucket for the converted Each quantity.
func (a *App) opReceiveLot(req Request) (any, *AppError) {
	lotID, ap := req.nonEmptyStr("lot_id")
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
	expiryDate, ap := req.isoDate("expiry_date")
	if ap != nil {
		return nil, ap
	}

	if _, exists := a.lots[lotID]; exists {
		return nil, errf("DUPLICATE_ID", "lot %q already exists", lotID)
	}
	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if a.isFrozen(dcID, skuID) {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", dcID, skuID)
	}
	supplierID, hasSupplier, ap := req.optionalNonEmptyStr("supplier_id")
	if ap != nil {
		return nil, ap
	}
	quantityEach, ap := a.convertForSupplier(sku, supplierID, hasSupplier, quantity, unit)
	if ap != nil {
		return nil, ap
	}

	a.appendMovement(Movement{
		MovementID:   a.freshMovementID("LOT:" + lotID),
		FromBucket:   bucketExternalVendor,
		ToBucket:     dcAvailableBucket(dcID),
		SKUID:        skuID,
		QuantityEach: quantityEach,
	})
	lot := &Lot{
		LotID:         lotID,
		DCID:          dcID,
		SKUID:         skuID,
		ExpiryDate:    expiryDate,
		AvailableEach: quantityEach,
	}
	a.lots[lotID] = lot
	a.lotOrder = append(a.lotOrder, lotID)
	return lot.detail(), nil
}

// opReserveFEFOPO allocates a store PO exclusively from eligible lots at a DC
// using First-Expired-First-Out order. Validation, credit and lot sufficiency
// are all checked before any state changes, so failures are atomic.
func (a *App) opReserveFEFOPO(req Request) (any, *AppError) {
	poID, ap := req.nonEmptyStr("po_id")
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
	if !validUnit(unit) {
		return nil, errf("INVALID_UNIT", "unit %q must be one of EACH, CASE, PALLET", unit)
	}
	unitPrice, ap := req.nonNegativeInt("unit_price")
	if ap != nil {
		return nil, ap
	}
	asOfDate, ap := a.resolveAsOfDate(req)
	if ap != nil {
		return nil, ap
	}
	expiresAt, ap := a.resolveTTLDays(req)
	if ap != nil {
		return nil, ap
	}

	if _, exists := a.pos[poID]; exists {
		return nil, errf("DUPLICATE_ID", "po %q already exists", poID)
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
	if a.isFrozen(dcID, skuID) {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", dcID, skuID)
	}
	quantityEach, ap := convertQuantityToEach(sku, quantity, unit)
	if ap != nil {
		return nil, ap
	}
	if ap := a.checkOrderMultiple(skuID, quantityEach); ap != nil {
		return nil, ap
	}
	totalCost, ap := mulInt64(quantityEach, unitPrice)
	if ap != nil {
		return nil, ap
	}
	// FEFO reservations are charged to the SKU's default supplier bucket.
	charges := []supplierCharge{{supplierID: sku.SupplierID, amount: totalCost}}
	if ap := a.checkSupplierCharges(storeID, charges); ap != nil {
		return nil, ap
	}

	// Plan the FEFO consumption before mutating anything.
	remaining := quantityEach
	allocations := make([]lotAllocation, 0)
	for _, lot := range a.eligibleLots(dcID, skuID, asOfDate) {
		if remaining == 0 {
			break
		}
		take := lot.AvailableEach
		if take > remaining {
			take = remaining
		}
		allocations = append(allocations, lotAllocation{lot: lot, quantityEach: take})
		remaining -= take
	}
	if remaining > 0 {
		return nil, errf("INSUFFICIENT_AVAILABLE",
			"dc %q has insufficient eligible lot stock for sku %q as of %s", dcID, skuID, asOfDate)
	}

	availableBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	for _, alloc := range allocations {
		alloc.lot.AvailableEach -= alloc.quantityEach
		alloc.lot.ReservedEach += alloc.quantityEach
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID("PO:" + poID + ":" + alloc.lot.LotID),
			FromBucket:   availableBucket,
			ToBucket:     reservedBucket,
			SKUID:        skuID,
			QuantityEach: alloc.quantityEach,
		})
	}
	a.chargeSupplierCharges(storeID, charges)
	lotAllocs := make([]lotAllocation, len(allocations))
	copy(lotAllocs, allocations)
	po := &PO{
		POID:      poID,
		StoreID:   storeID,
		DCID:      dcID,
		Status:    "RESERVED",
		TotalCost: totalCost,
		UnitPrice: unitPrice,
		Lines:     []POLine{{SKUID: skuID, QuantityEach: quantityEach}},
		Groups: []poLineGroup{{
			skuID:        skuID,
			supplierID:   sku.SupplierID,
			quantityEach: quantityEach,
		}},
		ExpiresAt: expiresAt,
		LotAllocs: lotAllocs,
	}
	po.recordCreditCharges(charges)
	a.pos[poID] = po
	a.recordEvent(eventPOReserved, po.POID, po.StoreID, po.DCID,
		skuID, quantityEach, totalCost)

	wireAllocations := make([]map[string]any, 0, len(allocations))
	for _, alloc := range allocations {
		wireAllocations = append(wireAllocations, alloc.wire())
	}
	return map[string]any{
		"po_id":           poID,
		"store_id":        storeID,
		"dc_id":           dcID,
		"sku_id":          skuID,
		"status":          "RESERVED",
		"total_cost":      totalCost,
		"quantity_each":   quantityEach,
		"lot_allocations": wireAllocations,
	}, nil
}

// opQuarantineExpiredLots moves all remaining available stock of lots that are
// expired as of as_of_date into the LOSS:EXPIRED bucket.
func (a *App) opQuarantineExpiredLots(req Request) (any, *AppError) {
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

	doomed := make([]*Lot, 0)
	for _, lot := range a.lotsAtLocation(dcID, skuID) {
		if lot.AvailableEach <= 0 {
			continue
		}
		if !dateExpired(lot.ExpiryDate, asOfDate) {
			continue
		}
		doomed = append(doomed, lot)
	}
	sort.SliceStable(doomed, func(i, j int) bool { return doomed[i].LotID < doomed[j].LotID })

	// Pre-compute the total so an overflow aborts before any mutation.
	var quarantinedTotal int64
	for _, lot := range doomed {
		total, ap := addInt64(quarantinedTotal, lot.AvailableEach)
		if ap != nil {
			return nil, ap
		}
		quarantinedTotal = total
	}

	availableBucket := dcAvailableBucket(dcID)
	lines := make([]map[string]any, 0, len(doomed))
	for _, lot := range doomed {
		moved := lot.AvailableEach
		lot.AvailableEach = 0
		lot.ExpiredEach += moved
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID("QUARANTINE:" + lot.LotID),
			FromBucket:   availableBucket,
			ToBucket:     bucketLossExpired,
			SKUID:        skuID,
			QuantityEach: moved,
		})
		lines = append(lines, map[string]any{
			"lot_id":           lot.LotID,
			"quarantined_each": moved,
		})
	}
	return map[string]any{
		"dc_id":            dcID,
		"sku_id":           skuID,
		"as_of_date":       asOfDate,
		"quarantined_each": quarantinedTotal,
		"lots":             lines,
	}, nil
}
