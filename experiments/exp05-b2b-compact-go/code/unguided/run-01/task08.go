package main

import (
	"encoding/json"
	"sort"
	"time"
)

// ---------------------------------------------------------------------------
// Task 08: PO cancellation, amendment & allocation release; business clock
// ---------------------------------------------------------------------------

// fairShareAllocation is the persistent record of an allocate_fair_share
// allocation so that it can later be released or expired.
type fairShareAllocation struct {
	AllocationID string
	DCID         string
	SKUID        string
	Entries      []fairShareAllocationEntry
	Status       string // ACTIVE, RELEASED, EXPIRED
	ExpiresAt    string
}

type clockResult struct {
	Now string `json:"now"`
}

type clockGetResult struct {
	Now *string `json:"now"`
}

type advanceClockResult struct {
	Now            string   `json:"now"`
	ExpiredIDs     []string `json:"expired_ids"`
	ReleasedEach   int64    `json:"released_each"`
	RefundedCredit int64    `json:"refunded_credit"`
}

type cancelPOResult struct {
	POID           string `json:"po_id"`
	Status         string `json:"status"`
	ReleasedEach   int64  `json:"released_each"`
	RefundedCredit int64  `json:"refunded_credit"`
}

type amendPOResult struct {
	POID           string   `json:"po_id"`
	Status         string   `json:"status"`
	ReleasedEach   int64    `json:"released_each"`
	RefundedCredit int64    `json:"refunded_credit"`
	TotalCost      int64    `json:"total_cost"`
	Lines          []POLine `json:"lines"`
}

type releaseAllocationResult struct {
	AllocationID string `json:"allocation_id"`
	DCID         string `json:"dc_id"`
	SKUID        string `json:"sku_id"`
	ReleasedEach int64  `json:"released_each"`
	Status       string `json:"status"`
}

// ---------------------------------------------------------------------------
// Shared helpers: TTL, dates, credit refunds, split roots
// ---------------------------------------------------------------------------

func addDaysISO(iso string, days int64) string {
	t, err := time.Parse("2006-01-02", iso)
	if err != nil {
		return ""
	}
	return t.AddDate(0, 0, int(days)).Format("2006-01-02")
}

// parseTTLDays reads the optional ttl_days field and resolves it against the
// business clock. A missing or null value means "never expires".
func (s *State) parseTTLDays(r request) (string, *apiError) {
	v, present := r["ttl_days"]
	if !present || v == nil {
		return "", nil
	}
	n, ok := v.(json.Number)
	if !ok {
		return "", errf("INVALID_TYPE", "field \"ttl_days\" must be a JSON integer")
	}
	days, ok := parseStrictInt(n.String())
	if !ok {
		return "", errf("INVALID_TYPE", "field \"ttl_days\" must be a strict integer literal")
	}
	if days < 1 {
		return "", errf("VALIDATION_ERROR", "ttl_days must be >= 1")
	}
	if !s.clockSet {
		return "", errf("CLOCK_NOT_SET", "the business clock must be set before ttl_days can be used")
	}
	if days > 3650000 {
		return "", errf("VALIDATION_ERROR", "ttl_days is out of range")
	}
	expires := addDaysISO(s.clockNow, days)
	if expires == "" || !validISODate(expires) {
		return "", errf("VALIDATION_ERROR", "ttl_days is out of range")
	}
	return expires, nil
}

// resolveAsOfDate returns the effective as_of_date for lot-aware operations:
// an explicit value always wins, otherwise the business clock date is used.
// When neither is available the request is rejected.
func (s *State) resolveAsOfDate(r request) (string, *apiError) {
	asOf, hasAsOf, aerr := r.optDate("as_of_date")
	if aerr != nil {
		return "", aerr
	}
	if hasAsOf {
		return asOf, nil
	}
	if s.clockSet {
		return s.clockNow, nil
	}
	return "", errf("VALIDATION_ERROR",
		"as_of_date is required when the business clock is not set")
}

// restoreLotAllocations puts reserved FEFO lot quantities back to available.
func (s *State) restoreLotAllocations(po *PurchaseOrder) {
	for _, alloc := range po.LotAllocations {
		if alloc.QuantityEach <= 0 {
			continue
		}
		lot, ok := s.lots[alloc.LotID]
		if !ok {
			continue
		}
		if lot.ReservedEach >= alloc.QuantityEach {
			lot.ReservedEach -= alloc.QuantityEach
		} else {
			lot.ReservedEach = 0
		}
		lot.AvailableEach += alloc.QuantityEach
	}
}

// refreshSplitRoot recomputes a split root's status from its children.
func (s *State) refreshSplitRoot(root *PurchaseOrder) {
	if root == nil || len(root.Children) == 0 {
		return
	}
	if root.Status != "SPLIT" && root.Status != "PARTIALLY_CANCELLED" {
		return
	}
	allCancelled := true
	allExpired := true
	for _, childID := range root.Children {
		status := ""
		if child, ok := s.pos[childID]; ok {
			status = child.Status
		}
		if status != "CANCELLED" {
			allCancelled = false
		}
		if status != "EXPIRED" {
			allExpired = false
		}
	}
	switch {
	case allCancelled:
		root.Status = "CANCELLED"
	case allExpired:
		root.Status = "EXPIRED"
	default:
		root.Status = "PARTIALLY_CANCELLED"
	}
}

func poCancellableStatus(status string) bool {
	switch status {
	case "RESERVED", "STAGED", "BACKORDERED", "SPLIT", "PARTIALLY_CANCELLED":
		return true
	}
	return false
}

// releasePOStock releases the physical reservation held by a PO using the
// bucket appropriate to its current status and refunds its credit. The caller
// is responsible for the PO status transition.
func (s *State) releasePOStock(po *PurchaseOrder) (int64, int64, *apiError) {
	var from string
	switch po.Status {
	case "RESERVED":
		from = dcReservedBucket(po.DCID)
	case "STAGED":
		from = dcOutboundStagingBucket(po.DCID)
	case "BACKORDERED":
		return 0, 0, nil
	default:
		return 0, 0, errf("INVALID_STATUS",
			"po %q has status %q and cannot release stock", po.POID, po.Status)
	}

	var released int64
	for _, line := range po.Lines {
		v, ok := addNonNeg(released, line.QuantityEach)
		if !ok {
			return 0, 0, errf("VALIDATION_ERROR", "release quantity overflow")
		}
		released = v
	}

	to := dcAvailableBucket(po.DCID)
	for _, line := range po.Lines {
		if line.QuantityEach <= 0 {
			continue
		}
		mid := s.genMovementID("PO-RELEASE:" + po.POID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   from,
			ToBucket:     to,
			SKUID:        line.SKUID,
			QuantityEach: line.QuantityEach,
		})
	}
	if po.Status == "RESERVED" {
		s.restoreLotAllocations(po)
	}
	refunded := s.refundPOCredit(po)
	return released, refunded, nil
}

// releaseAllocationStock moves every store's allocation back from the DC
// reserved bucket to available, returning the total released quantity.
func (s *State) releaseAllocationStock(al *fairShareAllocation) int64 {
	if al == nil {
		return 0
	}
	from := dcReservedBucket(al.DCID)
	to := dcAvailableBucket(al.DCID)
	var released int64
	for _, e := range al.Entries {
		if e.AllocatedEach <= 0 {
			continue
		}
		mid := s.genMovementID("ALLOC-RELEASE:" + al.AllocationID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   from,
			ToBucket:     to,
			SKUID:        al.SKUID,
			QuantityEach: e.AllocatedEach,
		})
		released += e.AllocatedEach
	}
	return released
}

// ---------------------------------------------------------------------------
// cancel_po
// ---------------------------------------------------------------------------

func (s *State) opCancelPO(r request) (any, *apiError) {
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	if _, aerr := r.reqNonEmpty("reason"); aerr != nil {
		return nil, aerr
	}
	po, ok := s.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	if !poCancellableStatus(po.Status) {
		return nil, errf("INVALID_STATUS",
			"po %q has status %q and cannot be cancelled", poID, po.Status)
	}

	// Resolve every PO that must be released before mutating anything so the
	// whole cancellation stays atomic.
	isRoot := len(po.Children) > 0
	leaves := make([]*PurchaseOrder, 0, 2)
	if isRoot {
		for _, childID := range po.Children {
			child, exists := s.pos[childID]
			if !exists {
				return nil, errf("NOT_FOUND",
					"child po %q of %q does not exist", childID, poID)
			}
			if child.Status == "CANCELLED" {
				continue
			}
			if len(child.Children) > 0 || !poCancellableStatus(child.Status) {
				return nil, errf("INVALID_STATUS",
					"child po %q has status %q and cannot be cancelled", childID, child.Status)
			}
			leaves = append(leaves, child)
		}
	} else {
		leaves = append(leaves, po)
	}

	var released, refunded int64
	drafts := make([]outboxDraft, 0, len(leaves))
	for _, leaf := range leaves {
		rel, ref, rerr := s.releasePOStock(leaf)
		if rerr != nil {
			return nil, rerr
		}
		leaf.Status = "CANCELLED"
		released += rel
		refunded += ref
		drafts = append(drafts, outboxDraft{
			eventType: eventPOCancelled,
			entityID:  leaf.POID,
			storeID:   leaf.StoreID,
			dcID:      leaf.DCID,
			skuID:     singleSKUPtr(leaf.Lines),
			qty:       rel,
			amount:    ref,
		})
	}

	if isRoot {
		po.Status = "CANCELLED"
	} else if po.ParentPOID != "" {
		s.refreshSplitRoot(s.pos[po.ParentPOID])
	}
	s.emitDrafts(drafts)

	return cancelPOResult{
		POID:           poID,
		Status:         "CANCELLED",
		ReleasedEach:   released,
		RefundedCredit: refunded,
	}, nil
}

// ---------------------------------------------------------------------------
// amend_po
// ---------------------------------------------------------------------------

func (s *State) opAmendPO(r request) (any, *apiError) {
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	po, ok := s.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	if len(po.Children) > 0 {
		return nil, errf("VALIDATION_ERROR",
			"po %q is a split root and cannot be amended", poID)
	}
	if po.Status != "RESERVED" {
		return nil, errf("INVALID_STATUS",
			"po %q has status %q, expected RESERVED", poID, po.Status)
	}
	if len(po.LotAllocations) > 0 {
		return nil, errf("VALIDATION_ERROR",
			"po %q is a FEFO lot-allocated po and cannot be amended", poID)
	}

	rawLines, ok := r["lines"]
	if !ok {
		return nil, errf("MISSING_FIELD", "missing required field \"lines\"")
	}
	lineItems, ok := rawLines.([]any)
	if !ok {
		return nil, errf("INVALID_TYPE", "field \"lines\" must be an array")
	}
	if len(lineItems) == 0 {
		return nil, errf("VALIDATION_ERROR", "field \"lines\" must be a non-empty array")
	}

	amendedOrder := make([]string, 0, len(lineItems))
	amended := make(map[string]int64, len(lineItems))
	for idx, item := range lineItems {
		obj, ok := item.(map[string]any)
		if !ok {
			return nil, errf("INVALID_TYPE", "lines[%d] must be an object", idx)
		}
		lr := request(obj)
		skuID, aerr := lr.reqNonEmpty("sku_id")
		if aerr != nil {
			return nil, aerr
		}
		qty, aerr := lr.reqInt("quantity")
		if aerr != nil {
			return nil, aerr
		}
		if qty <= 0 {
			return nil, errf("VALIDATION_ERROR", "lines[%d].quantity must be > 0", idx)
		}
		unit, aerr := lr.reqString("unit")
		if aerr != nil {
			return nil, aerr
		}
		if !validUnit(unit) {
			return nil, errf("VALIDATION_ERROR", "lines[%d].unit %q is invalid", idx, unit)
		}
		sku, exists := s.skus[skuID]
		if !exists {
			return nil, errf("NOT_FOUND", "lines[%d].sku_id %q is not registered", idx, skuID)
		}
		supID, supProvided, aerr := lr.optSupplierID()
		if aerr != nil {
			return nil, aerr
		}
		unitsPerCase, casesPerPallet, aerr := s.resolvePackForSKU(sku, supID, supProvided)
		if aerr != nil {
			return nil, errf(aerr.Code, "lines[%d]: %s", idx, aerr.Message)
		}
		qtyEach, convOK := convertToEachWithPack(unitsPerCase, casesPerPallet, qty, unit)
		if !convOK {
			return nil, errf("VALIDATION_ERROR", "lines[%d] quantity conversion overflow", idx)
		}
		if _, seen := amended[skuID]; !seen {
			amendedOrder = append(amendedOrder, skuID)
			amended[skuID] = 0
		}
		combined, sumOK := addNonNeg(amended[skuID], qtyEach)
		if !sumOK {
			return nil, errf("VALIDATION_ERROR", "lines quantity overflow for sku %q", skuID)
		}
		amended[skuID] = combined
	}

	// Existing PO lines, preserving their original SKU order.
	existingOrder := make([]string, 0, len(po.Lines))
	existing := make(map[string]int64, len(po.Lines))
	for _, line := range po.Lines {
		if _, seen := existing[line.SKUID]; !seen {
			existingOrder = append(existingOrder, line.SKUID)
		}
		v, sumOK := addNonNeg(existing[line.SKUID], line.QuantityEach)
		if !sumOK {
			return nil, errf("VALIDATION_ERROR", "po line quantity overflow")
		}
		existing[line.SKUID] = v
	}

	for _, skuID := range amendedOrder {
		if _, known := existing[skuID]; !known {
			return nil, errf("VALIDATION_ERROR",
				"amendment introduces new sku %q that is not on po %q", skuID, poID)
		}
	}

	deltaBySKU := make(map[string]int64, len(existingOrder))
	var totalAmended, totalDelta int64
	for _, skuID := range existingOrder {
		oldQty := existing[skuID]
		newQty := int64(0)
		if q, present := amended[skuID]; present {
			newQty = q
		}
		if newQty > oldQty {
			return nil, errf("VALIDATION_ERROR",
				"amendment increases sku %q from %d to %d; amendments are decrease-only",
				skuID, oldQty, newQty)
		}
		if newQty > 0 {
			if mult := s.orderMultipleFor(skuID); newQty%mult != 0 {
				return nil, errf("VALIDATION_ERROR",
					"amended quantity %d for sku %q must be an exact multiple of order_multiple_each %d",
					newQty, skuID, mult)
			}
		}
		v, sumOK := addNonNeg(totalAmended, newQty)
		if !sumOK {
			return nil, errf("VALIDATION_ERROR", "amended order quantity overflow")
		}
		totalAmended = v
		delta := oldQty - newQty
		v2, sumOK := addNonNeg(totalDelta, delta)
		if !sumOK {
			return nil, errf("VALIDATION_ERROR", "amendment reduction overflow")
		}
		totalDelta = v2
		deltaBySKU[skuID] = delta
	}
	if totalAmended == 0 {
		return nil, errf("VALIDATION_ERROR",
			"amendment would leave po %q with zero total quantity", poID)
	}
	if totalDelta == 0 {
		return nil, errf("VALIDATION_ERROR",
			"amendment does not reduce the quantity on po %q", poID)
	}

	newTotalCost, costOK := mulNonNeg(totalAmended, po.UnitPrice)
	if !costOK {
		return nil, errf("VALIDATION_ERROR", "total cost overflow")
	}
	refund, refOK := mulNonNeg(totalDelta, po.UnitPrice)
	if !refOK {
		return nil, errf("VALIDATION_ERROR", "refund amount overflow")
	}

	// Attribute the credit refund to the exact (store, supplier) buckets that
	// were originally charged, reducing the PO's recorded credit entries.
	remainingDelta := make(map[string]int64, len(deltaBySKU))
	for skuID, delta := range deltaBySKU {
		if delta > 0 {
			remainingDelta[skuID] = delta
		}
	}
	refundBySupplier := make(map[string]int64)
	newCreditEntries := make([]creditEntry, 0, len(po.CreditEntries))
	for _, e := range po.CreditEntries {
		if e.QuantityEach <= 0 {
			continue
		}
		d := remainingDelta[e.SKUID]
		if d <= 0 {
			newCreditEntries = append(newCreditEntries, e)
			continue
		}
		reduce := d
		if reduce > e.QuantityEach {
			reduce = e.QuantityEach
		}
		remainingDelta[e.SKUID] -= reduce
		amt, ok := mulNonNeg(reduce, po.UnitPrice)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "refund amount overflow")
		}
		v, ok := addNonNeg(refundBySupplier[e.SupplierID], amt)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "refund amount overflow")
		}
		refundBySupplier[e.SupplierID] = v
		if left := e.QuantityEach - reduce; left > 0 {
			newCreditEntries = append(newCreditEntries, creditEntry{SKUID: e.SKUID, SupplierID: e.SupplierID, QuantityEach: left})
		}
	}
	for skuID, d := range remainingDelta {
		if d <= 0 {
			continue
		}
		amt, ok := mulNonNeg(d, po.UnitPrice)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "refund amount overflow")
		}
		sup := s.poLineSupplier(po, skuID)
		v, ok := addNonNeg(refundBySupplier[sup], amt)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "refund amount overflow")
		}
		refundBySupplier[sup] = v
	}

	// All checks passed: apply mutations atomically.
	reserved := dcReservedBucket(po.DCID)
	avail := dcAvailableBucket(po.DCID)
	newLines := make([]POLine, 0, len(existingOrder))
	for _, skuID := range existingOrder {
		delta := deltaBySKU[skuID]
		if delta > 0 {
			mid := s.genMovementID("PO-AMEND:" + po.POID)
			s.applyMovement(Movement{
				MovementID:   mid,
				FromBucket:   reserved,
				ToBucket:     avail,
				SKUID:        skuID,
				QuantityEach: delta,
			})
		}
		newQty := existing[skuID] - delta
		if newQty > 0 {
			newLines = append(newLines, POLine{SKUID: skuID, QuantityEach: newQty})
		}
	}
	for sup, amt := range refundBySupplier {
		s.refundCredit(po.StoreID, sup, amt)
	}
	po.CreditEntries = newCreditEntries
	po.Lines = newLines
	po.TotalCost = newTotalCost
	s.appendEvent(eventPOAmended, po.POID, optStrPtr(po.StoreID), optStrPtr(po.DCID), singleSKUPtr(newLines), totalDelta, refund)

	return amendPOResult{
		POID:           po.POID,
		Status:         po.Status,
		ReleasedEach:   totalDelta,
		RefundedCredit: refund,
		TotalCost:      newTotalCost,
		Lines:          newLines,
	}, nil
}

// ---------------------------------------------------------------------------
// release_allocation
// ---------------------------------------------------------------------------

func (s *State) opReleaseAllocation(r request) (any, *apiError) {
	allocationID, aerr := r.reqNonEmpty("allocation_id")
	if aerr != nil {
		return nil, aerr
	}
	al, ok := s.allocations[allocationID]
	if !ok {
		return nil, errf("NOT_FOUND", "allocation %q does not exist", allocationID)
	}
	if al.Status != "ACTIVE" {
		return nil, errf("INVALID_STATUS",
			"allocation %q has status %q and cannot be released", allocationID, al.Status)
	}
	released := s.releaseAllocationStock(al)
	al.Status = "RELEASED"
	return releaseAllocationResult{
		AllocationID: al.AllocationID,
		DCID:         al.DCID,
		SKUID:        al.SKUID,
		ReleasedEach: released,
		Status:       "RELEASED",
	}, nil
}

// ---------------------------------------------------------------------------
// Business clock
// ---------------------------------------------------------------------------

func (s *State) opSetClock(r request) (any, *apiError) {
	now, aerr := r.reqString("now")
	if aerr != nil {
		return nil, aerr
	}
	if !validISODate(now) {
		return nil, errf("VALIDATION_ERROR",
			"now %q must be a valid ISO date (YYYY-MM-DD)", now)
	}
	if s.clockSet && now < s.clockNow {
		return nil, errf("VALIDATION_ERROR",
			"cannot move the business clock backwards from %s to %s", s.clockNow, now)
	}
	s.clockNow = now
	s.clockSet = true
	return clockResult{Now: now}, nil
}

func (s *State) opGetClock(r request) (any, *apiError) {
	if !s.clockSet {
		return clockGetResult{Now: nil}, nil
	}
	now := s.clockNow
	return clockGetResult{Now: &now}, nil
}

func (s *State) opAdvanceClock(r request) (any, *apiError) {
	to, aerr := r.reqString("to")
	if aerr != nil {
		return nil, aerr
	}
	if !validISODate(to) {
		return nil, errf("VALIDATION_ERROR",
			"to %q must be a valid ISO date (YYYY-MM-DD)", to)
	}
	if !s.clockSet {
		return nil, errf("CLOCK_NOT_SET",
			"the business clock must be set before it can be advanced")
	}
	if to < s.clockNow {
		return nil, errf("VALIDATION_ERROR",
			"cannot move the business clock backwards from %s to %s", s.clockNow, to)
	}
	s.clockNow = to

	type expiryItem struct {
		expiresAt string
		id        string
		isAlloc   bool
	}
	items := make([]expiryItem, 0)
	for _, po := range s.pos {
		if po.Status == "RESERVED" && po.ExpiresAt != "" && po.ExpiresAt <= to {
			items = append(items, expiryItem{expiresAt: po.ExpiresAt, id: po.POID})
		}
	}
	for _, al := range s.allocations {
		if al.Status == "ACTIVE" && al.ExpiresAt != "" && al.ExpiresAt <= to {
			items = append(items, expiryItem{expiresAt: al.ExpiresAt, id: al.AllocationID, isAlloc: true})
		}
	}
	sort.Slice(items, func(i, j int) bool {
		if items[i].expiresAt != items[j].expiresAt {
			return items[i].expiresAt < items[j].expiresAt
		}
		if items[i].id != items[j].id {
			return items[i].id < items[j].id
		}
		return !items[i].isAlloc && items[j].isAlloc
	})

	expiredIDs := make([]string, 0, len(items))
	var released, refunded int64
	for _, it := range items {
		if it.isAlloc {
			al := s.allocations[it.id]
			released += s.releaseAllocationStock(al)
			al.Status = "EXPIRED"
		} else {
			po := s.pos[it.id]
			rel, ref, rerr := s.releasePOStock(po)
			if rerr != nil {
				continue
			}
			po.Status = "EXPIRED"
			released += rel
			refunded += ref
			if po.ParentPOID != "" {
				s.refreshSplitRoot(s.pos[po.ParentPOID])
			}
			s.appendEvent(eventPOExpired, po.POID, optStrPtr(po.StoreID), optStrPtr(po.DCID), singleSKUPtr(po.Lines), rel, ref)
		}
		expiredIDs = append(expiredIDs, it.id)
	}

	return advanceClockResult{
		Now:            to,
		ExpiredIDs:     expiredIDs,
		ReleasedEach:   released,
		RefundedCredit: refunded,
	}, nil
}
