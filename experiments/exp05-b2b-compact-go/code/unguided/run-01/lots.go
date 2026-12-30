package main

import (
	"sort"
	"time"
)

// ---------------------------------------------------------------------------
// Task 04 / Part 1: batch & FEFO lot management
// ---------------------------------------------------------------------------

const lossExpiredBucket = "LOSS:EXPIRED"

type Lot struct {
	LotID         string `json:"lot_id"`
	DCID          string `json:"dc_id"`
	SKUID         string `json:"sku_id"`
	ExpiryDate    string `json:"expiry_date"`
	AvailableEach int64  `json:"available_each"`
	ReservedEach  int64  `json:"reserved_each"`
	ExpiredEach   int64  `json:"expired_each"`
}

type lotResult struct {
	LotID         string `json:"lot_id"`
	DCID          string `json:"dc_id"`
	SKUID         string `json:"sku_id"`
	ExpiryDate    string `json:"expiry_date"`
	AvailableEach int64  `json:"available_each"`
	ReservedEach  int64  `json:"reserved_each"`
	ExpiredEach   int64  `json:"expired_each"`
}

type lotAllocation struct {
	LotID        string `json:"lot_id"`
	ExpiryDate   string `json:"expiry_date"`
	QuantityEach int64  `json:"quantity_each"`
}

type reserveFEFOResult struct {
	POID           string          `json:"po_id"`
	StoreID        string          `json:"store_id"`
	DCID           string          `json:"dc_id"`
	SKUID          string          `json:"sku_id"`
	Status         string          `json:"status"`
	TotalCost      int64           `json:"total_cost"`
	QuantityEach   int64           `json:"quantity_each"`
	LotAllocations []lotAllocation `json:"lot_allocations"`
}

type quarantineLotEntry struct {
	LotID           string `json:"lot_id"`
	QuarantinedEach int64  `json:"quarantined_each"`
}

type quarantineResult struct {
	DCID            string               `json:"dc_id"`
	SKUID           string               `json:"sku_id"`
	AsOfDate        string               `json:"as_of_date"`
	QuarantinedEach int64                `json:"quarantined_each"`
	Lots            []quarantineLotEntry `json:"lots"`
}

type atpLot struct {
	LotID         string `json:"lot_id"`
	ExpiryDate    string `json:"expiry_date"`
	AvailableEach int64  `json:"available_each"`
}

type atpResult struct {
	DCID            string   `json:"dc_id"`
	SKUID           string   `json:"sku_id"`
	AvailableEach   int64    `json:"available_each"`
	ReservedEach    int64    `json:"reserved_each"`
	InboundPOEach   int64    `json:"inbound_po_each"`
	InTransitInEach int64    `json:"in_transit_in_each"`
	BackorderedEach int64    `json:"backordered_each"`
	NetATPEach      int64    `json:"net_atp_each"`
	Lots            []atpLot `json:"lots"`
}

// validISODate accepts only strict 10-character calendar dates in YYYY-MM-DD
// form, rejecting malformed strings and impossible calendar dates.
func validISODate(s string) bool {
	if len(s) != 10 {
		return false
	}
	if s[4] != '-' || s[7] != '-' {
		return false
	}
	for i := 0; i < 10; i++ {
		if i == 4 || i == 7 {
			continue
		}
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	t, err := time.Parse("2006-01-02", s)
	if err != nil {
		return false
	}
	return t.Format("2006-01-02") == s
}

// optDate accepts an optional strict ISO date; a missing or null value means
// "not provided".
func (r request) optDate(key string) (string, bool, *apiError) {
	v, ok := r[key]
	if !ok || v == nil {
		return "", false, nil
	}
	s, ok := v.(string)
	if !ok {
		return "", false, errf("INVALID_TYPE", "field %q must be a string", key)
	}
	if !validISODate(s) {
		return "", false, errf("VALIDATION_ERROR", "field %q must be a valid ISO date (YYYY-MM-DD)", key)
	}
	return s, true, nil
}

func (s *State) lotsFor(dcID, skuID string) []*Lot {
	out := make([]*Lot, 0)
	for _, lot := range s.lots {
		if lot.DCID == dcID && lot.SKUID == skuID {
			out = append(out, lot)
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].ExpiryDate != out[j].ExpiryDate {
			return out[i].ExpiryDate < out[j].ExpiryDate
		}
		return out[i].LotID < out[j].LotID
	})
	return out
}

func (s *State) opReceiveLot(r request) (any, *apiError) {
	lotID, aerr := r.reqNonEmpty("lot_id")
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
	expiryDate, aerr := r.reqString("expiry_date")
	if aerr != nil {
		return nil, aerr
	}
	if !validISODate(expiryDate) {
		return nil, errf("VALIDATION_ERROR", "expiry_date %q must be a valid ISO date (YYYY-MM-DD)", expiryDate)
	}

	if _, exists := s.lots[lotID]; exists {
		return nil, errf("DUPLICATE_ID", "lot_id %q already exists", lotID)
	}
	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	supID, supProvided, aerr := r.optSupplierID()
	if aerr != nil {
		return nil, aerr
	}
	unitsPerCase, casesPerPallet, aerr := s.resolvePackForSKU(sku, supID, supProvided)
	if aerr != nil {
		return nil, aerr
	}
	if s.isFrozen(dcID, skuID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, dcID)
	}
	qtyEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}

	lot := &Lot{
		LotID:         lotID,
		DCID:          dcID,
		SKUID:         skuID,
		ExpiryDate:    expiryDate,
		AvailableEach: qtyEach,
		ReservedEach:  0,
		ExpiredEach:   0,
	}
	s.lots[lotID] = lot

	mid := s.genMovementID("LOT:" + lotID)
	s.applyMovement(Movement{
		MovementID:   mid,
		FromBucket:   bucketExternalVendor,
		ToBucket:     dcAvailableBucket(dcID),
		SKUID:        skuID,
		QuantityEach: qtyEach,
	})

	return lotResult{
		LotID:         lotID,
		DCID:          dcID,
		SKUID:         skuID,
		ExpiryDate:    expiryDate,
		AvailableEach: qtyEach,
		ReservedEach:  0,
		ExpiredEach:   0,
	}, nil
}

func (s *State) opReserveFEFOPO(r request) (any, *apiError) {
	poID, aerr := r.reqNonEmpty("po_id")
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
	unitPrice, aerr := r.reqInt("unit_price")
	if aerr != nil {
		return nil, aerr
	}
	if unitPrice < 0 {
		return nil, errf("VALIDATION_ERROR", "unit_price must be >= 0")
	}
	asOfDate, aerr := s.resolveAsOfDate(r)
	if aerr != nil {
		return nil, aerr
	}
	expiresAt, aerr := s.parseTTLDays(r)
	if aerr != nil {
		return nil, aerr
	}

	if _, exists := s.pos[poID]; exists {
		return nil, errf("DUPLICATE_ID", "po_id %q already exists", poID)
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
	if s.isFrozen(dcID, skuID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, dcID)
	}

	qtyEach, ok := convertToEach(sku, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	if mult := s.orderMultipleFor(skuID); qtyEach%mult != 0 {
		return nil, errf("VALIDATION_ERROR",
			"quantity %d for sku %q must be an exact multiple of order_multiple_each %d",
			qtyEach, skuID, mult)
	}

	totalCost, ok := mulNonNeg(qtyEach, unitPrice)
	if !ok {
		return nil, errf("CREDIT_LIMIT_EXCEEDED", "total cost overflow")
	}
	creditSupplierID := sku.SupplierID
	creditUsed := s.creditUsedFor(storeID, creditSupplierID)
	newUsed, ok := addNonNeg(creditUsed, totalCost)
	if !ok || newUsed > s.effectiveCreditLimit(storeID, creditSupplierID) {
		return nil, errf("CREDIT_LIMIT_EXCEEDED",
			"credit limit exceeded for store %q and supplier %q", storeID, creditSupplierID)
	}

	// Eligible lots: expiry_date > as_of_date, available_each > 0, FEFO order.
	eligible := make([]*Lot, 0)
	for _, lot := range s.lotsFor(dcID, skuID) {
		if lot.AvailableEach > 0 && lot.ExpiryDate > asOfDate {
			eligible = append(eligible, lot)
		}
	}
	var totalEligible int64
	for _, lot := range eligible {
		combined, ok := addNonNeg(totalEligible, lot.AvailableEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "eligible lot quantity overflow")
		}
		totalEligible = combined
	}
	if totalEligible < qtyEach {
		return nil, errf("INSUFFICIENT_STOCK", "insufficient eligible lot stock at dc %q for sku %q", dcID, skuID)
	}

	// All checks passed: apply mutations atomically.
	remaining := qtyEach
	allocations := make([]lotAllocation, 0, len(eligible))
	availBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	for _, lot := range eligible {
		if remaining == 0 {
			break
		}
		take := lot.AvailableEach
		if take > remaining {
			take = remaining
		}
		lot.AvailableEach -= take
		lot.ReservedEach += take
		remaining -= take
		allocations = append(allocations, lotAllocation{
			LotID:        lot.LotID,
			ExpiryDate:   lot.ExpiryDate,
			QuantityEach: take,
		})
		mid := s.genMovementID("FEFO:" + poID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   availBucket,
			ToBucket:     reservedBucket,
			SKUID:        skuID,
			QuantityEach: take,
		})
	}

	s.chargeCredit(storeID, creditSupplierID, totalCost)
	s.pos[poID] = &PurchaseOrder{
		POID:           poID,
		StoreID:        storeID,
		DCID:           dcID,
		Status:         "RESERVED",
		TotalCost:      totalCost,
		Lines:          []POLine{{SKUID: skuID, QuantityEach: qtyEach}},
		UnitPrice:      unitPrice,
		ExpiresAt:      expiresAt,
		LotAllocations: allocations,
		CreditEntries:  []creditEntry{{SKUID: skuID, SupplierID: creditSupplierID, QuantityEach: qtyEach}},
		LineSuppliers:  map[string]string{skuID: creditSupplierID},
	}
	s.appendEvent(eventPOReserved, poID, optStrPtr(storeID), optStrPtr(dcID), optStrPtr(skuID), qtyEach, totalCost)

	return reserveFEFOResult{
		POID:           poID,
		StoreID:        storeID,
		DCID:           dcID,
		SKUID:          skuID,
		Status:         "RESERVED",
		TotalCost:      totalCost,
		QuantityEach:   qtyEach,
		LotAllocations: allocations,
	}, nil
}

func (s *State) opQuarantineExpiredLots(r request) (any, *apiError) {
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

	availBucket := dcAvailableBucket(dcID)
	lots := make([]quarantineLotEntry, 0)
	var quarantined int64
	for _, lot := range s.lotsFor(dcID, skuID) {
		if lot.AvailableEach <= 0 || lot.ExpiryDate > asOfDate {
			continue
		}
		moved := lot.AvailableEach
		lot.AvailableEach = 0
		lot.ExpiredEach += moved
		combined, ok := addNonNeg(quarantined, moved)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "quarantine quantity overflow")
		}
		quarantined = combined
		lots = append(lots, quarantineLotEntry{LotID: lot.LotID, QuarantinedEach: moved})
		mid := s.genMovementID("QUAR:" + lot.LotID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   availBucket,
			ToBucket:     lossExpiredBucket,
			SKUID:        skuID,
			QuantityEach: moved,
		})
	}
	// lotsFor already sorts by (expiry_date, lot_id); re-sort by lot_id as required.
	sort.SliceStable(lots, func(i, j int) bool { return lots[i].LotID < lots[j].LotID })

	return quarantineResult{
		DCID:            dcID,
		SKUID:           skuID,
		AsOfDate:        asOfDate,
		QuarantinedEach: quarantined,
		Lots:            lots,
	}, nil
}

// ---------------------------------------------------------------------------
// Task 04 / Part 2: cross-echelon available-to-promise query
// ---------------------------------------------------------------------------

func (s *State) opGetATP(r request) (any, *apiError) {
	dcID, aerr := r.reqNonEmpty("dc_id")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, exists := s.skus[skuID]; !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	asOfDate, hasAsOf, aerr := r.optDate("as_of_date")
	if aerr != nil {
		return nil, aerr
	}
	if !hasAsOf && s.clockSet {
		asOfDate = s.clockNow
		hasAsOf = true
	}

	available := s.balance(dcAvailableBucket(dcID), skuID)
	reserved := s.balance(dcReservedBucket(dcID), skuID)

	lots := make([]atpLot, 0)
	var expiredRemaining int64
	for _, lot := range s.lotsFor(dcID, skuID) {
		if lot.AvailableEach <= 0 {
			continue
		}
		if hasAsOf && lot.ExpiryDate <= asOfDate {
			combined, ok := addNonNeg(expiredRemaining, lot.AvailableEach)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "expired lot quantity overflow")
			}
			expiredRemaining = combined
			continue
		}
		lots = append(lots, atpLot{
			LotID:         lot.LotID,
			ExpiryDate:    lot.ExpiryDate,
			AvailableEach: lot.AvailableEach,
		})
	}
	if hasAsOf {
		available -= expiredRemaining
	}

	var inbound int64
	for _, spo := range s.spos {
		if spo.DCID != dcID || spo.SKUID != skuID {
			continue
		}
		switch spo.Status {
		case "CREATED", "ACKNOWLEDGED", "PARTIALLY_RECEIVED":
			remaining := spo.OrderedEach - spo.ReceivedEach
			if remaining > 0 {
				combined, ok := addNonNeg(inbound, remaining)
				if !ok {
					return nil, errf("VALIDATION_ERROR", "inbound PO quantity overflow")
				}
				inbound = combined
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

	netATP := available + inbound + inTransit - backordered

	return atpResult{
		DCID:            dcID,
		SKUID:           skuID,
		AvailableEach:   available,
		ReservedEach:    reserved,
		InboundPOEach:   inbound,
		InTransitInEach: inTransit,
		BackorderedEach: backordered,
		NetATPEach:      netATP,
		Lots:            lots,
	}, nil
}
