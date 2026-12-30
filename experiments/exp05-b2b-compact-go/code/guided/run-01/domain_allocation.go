package main

import (
	"math"
	"sort"
)

// tierWeights maps store tier to its fair-share allocation weight.
var tierWeights = map[string]int64{
	"FLAGSHIP": 3,
	"STANDARD": 2,
	"OUTLET":   1,
}

// fairShareRequest is one validated store demand in Each.
type fairShareRequest struct {
	storeID string
	tier    string
	weight  int64
	need    int64
}

// FairShareAllocationLine is the per-store allocation outcome.
type FairShareAllocationLine struct {
	StoreID       string `json:"store_id"`
	Tier          string `json:"tier"`
	RequestedEach int64  `json:"requested_each"`
	AllocatedEach int64  `json:"allocated_each"`
}

// FairShareAllocation is a completed tier-weighted rationing record. Status and
// ExpiresAt are internal lifecycle state and are not part of the wire payload.
type FairShareAllocation struct {
	AllocationID       string                    `json:"allocation_id"`
	DCID               string                    `json:"dc_id"`
	SKUID              string                    `json:"sku_id"`
	TotalAllocatedEach int64                     `json:"total_allocated_each"`
	Allocations        []FairShareAllocationLine `json:"allocations"`
	Status             string                    `json:"-"`
	ExpiresAt          string                    `json:"-"`
}

// fairShareAllocate rations pool Each across requests. When the pool covers the
// total demand every request is granted in full; otherwise whole Each are
// granted iteratively in proportion to tier weights until no unsatisfied store
// receives a whole weighted unit, then leftover single Each are handed out in
// (-weight, store_id) order.
func fairShareAllocate(requests []fairShareRequest, pool int64) ([]int64, *AppError) {
	n := len(requests)
	alloc := make([]int64, n)
	if pool < 0 {
		pool = 0
	}
	var requestedTotal int64
	for _, r := range requests {
		total, ap := addInt64(requestedTotal, r.need)
		if ap != nil {
			return nil, ap
		}
		requestedTotal = total
	}
	if requestedTotal <= pool {
		for i, r := range requests {
			alloc[i] = r.need
		}
		return alloc, nil
	}

	remaining := pool
	for remaining > 0 {
		var activeWeight int64
		activeCount := 0
		for i, r := range requests {
			if alloc[i] < r.need {
				activeWeight += r.weight
				activeCount++
			}
		}
		if activeCount == 0 || activeWeight <= 0 {
			break
		}
		shares := make([]int64, n)
		var granted int64
		for i, r := range requests {
			if alloc[i] >= r.need {
				continue
			}
			if remaining > math.MaxInt64/r.weight {
				return nil, errf("QUANTITY_OVERFLOW", "fair-share calculation overflowed")
			}
			share := (remaining * r.weight) / activeWeight
			need := r.need - alloc[i]
			if share > need {
				share = need
			}
			shares[i] = share
			granted += share
		}
		if granted == 0 {
			break
		}
		for i, share := range shares {
			alloc[i] += share
		}
		remaining -= granted
	}

	if remaining > 0 {
		order := make([]int, 0, n)
		for i, r := range requests {
			if alloc[i] < r.need {
				order = append(order, i)
			}
		}
		sort.SliceStable(order, func(x, y int) bool {
			ix, iy := order[x], order[y]
			if requests[ix].weight != requests[iy].weight {
				return requests[ix].weight > requests[iy].weight
			}
			return requests[ix].storeID < requests[iy].storeID
		})
		for remaining > 0 && len(order) > 0 {
			progressed := false
			for _, idx := range order {
				if remaining == 0 {
					break
				}
				if alloc[idx] >= requests[idx].need {
					continue
				}
				alloc[idx]++
				remaining--
				progressed = true
			}
			if !progressed {
				break
			}
		}
	}
	return alloc, nil
}

// opAllocateFairShare validates a multi-store demand list and rations the DC's
// available stock for a SKU by tier-weighted fair share, reserving each
// granted Each for its store.
func (a *App) opAllocateFairShare(req Request) (any, *AppError) {
	allocationID, ap := req.nonEmptyStr("allocation_id")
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
	rawRequests, ap := req.array("requests")
	if ap != nil {
		return nil, ap
	}
	if len(rawRequests) == 0 {
		return nil, errf("INVALID_VALUE", "requests must be a non-empty list")
	}
	expiresAt, ap := a.resolveTTLDays(req)
	if ap != nil {
		return nil, ap
	}

	if _, exists := a.allocations[allocationID]; exists {
		return nil, errf("DUPLICATE_ID", "allocation %q already exists", allocationID)
	}
	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, ok := a.skus[skuID]
	if !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	requests := make([]fairShareRequest, 0, len(rawRequests))
	seenStores := make(map[string]bool, len(rawRequests))
	for i, raw := range rawRequests {
		m, ok := raw.(map[string]any)
		if !ok {
			return nil, errf("INVALID_TYPE", "requests[%d] must be a JSON object", i)
		}
		line := Request(m)
		storeID, ap := line.nonEmptyStr("store_id")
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
		store, ok := a.stores[storeID]
		if !ok {
			return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
		}
		if seenStores[storeID] {
			return nil, errf("DUPLICATE_ID", "store %q appears more than once in requests", storeID)
		}
		seenStores[storeID] = true
		weight, ok := tierWeights[store.Tier]
		if !ok {
			return nil, errf("INVALID_TIER", "store %q has unsupported tier %q", storeID, store.Tier)
		}
		each, ap := convertQuantityToEach(sku, quantity, unit)
		if ap != nil {
			return nil, ap
		}
		requests = append(requests, fairShareRequest{
			storeID: storeID,
			tier:    store.Tier,
			weight:  weight,
			need:    each,
		})
	}

	if a.isFrozen(dcID, skuID) {
		return nil, errf("LOCATION_FROZEN", "location (%s, %s) is frozen pending reconciliation", dcID, skuID)
	}

	availableBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)

	// Rationing happens in whole order multiples: every store's demand must be
	// an exact multiple of the SKU's order multiple, the pool is floored to
	// whole units, and anything left over below one multiple stays AVAILABLE.
	mult := a.orderMultipleFor(skuID)
	unitRequests := make([]fairShareRequest, len(requests))
	for i, r := range requests {
		if ap := a.checkOrderMultiple(skuID, r.need); ap != nil {
			return nil, ap
		}
		unitRequests[i] = fairShareRequest{
			storeID: r.storeID,
			tier:    r.tier,
			weight:  r.weight,
			need:    r.need / mult,
		}
	}
	poolUnits := floorToMultiple(a.balance(availableBucket, skuID), mult) / mult
	unitAllocs, ap := fairShareAllocate(unitRequests, poolUnits)
	if ap != nil {
		return nil, ap
	}
	allocs := make([]int64, len(requests))
	for i, units := range unitAllocs {
		allocated, ap := mulInt64(units, mult)
		if ap != nil {
			return nil, ap
		}
		allocs[i] = allocated
	}

	lines := make([]FairShareAllocationLine, 0, len(requests))
	var totalAllocated int64
	for i, r := range requests {
		lines = append(lines, FairShareAllocationLine{
			StoreID:       r.storeID,
			Tier:          r.tier,
			RequestedEach: r.need,
			AllocatedEach: allocs[i],
		})
		if allocs[i] > 0 {
			a.appendMovement(Movement{
				MovementID:   a.freshMovementID("FAIRSHARE:" + allocationID + ":" + r.storeID),
				FromBucket:   availableBucket,
				ToBucket:     reservedBucket,
				SKUID:        skuID,
				QuantityEach: allocs[i],
			})
			totalAllocated += allocs[i]
		}
	}

	rec := &FairShareAllocation{
		AllocationID:       allocationID,
		DCID:               dcID,
		SKUID:              skuID,
		TotalAllocatedEach: totalAllocated,
		Allocations:        lines,
		Status:             "ACTIVE",
		ExpiresAt:          expiresAt,
	}
	a.allocations[allocationID] = rec
	return rec, nil
}

// releaseAllocationStock moves every store's allocated Each of an allocation
// from DC RESERVED back into DC AVAILABLE and returns the release total.
func (a *App) releaseAllocationStock(rec *FairShareAllocation, verb string) (int64, *AppError) {
	availableBucket := dcAvailableBucket(rec.DCID)
	reservedBucket := dcReservedBucket(rec.DCID)
	var released int64
	for _, line := range rec.Allocations {
		if line.AllocatedEach <= 0 {
			continue
		}
		total, ap := addInt64(released, line.AllocatedEach)
		if ap != nil {
			return 0, ap
		}
		released = total
		a.appendMovement(Movement{
			MovementID:   a.freshMovementID(verb + ":" + rec.AllocationID + ":" + line.StoreID),
			FromBucket:   reservedBucket,
			ToBucket:     availableBucket,
			SKUID:        rec.SKUID,
			QuantityEach: line.AllocatedEach,
		})
	}
	return released, nil
}

// opReleaseAllocation releases an active fair-share allocation: its reserved
// stock returns to DC AVAILABLE and the allocation becomes RELEASED.
func (a *App) opReleaseAllocation(req Request) (any, *AppError) {
	allocationID, ap := req.nonEmptyStr("allocation_id")
	if ap != nil {
		return nil, ap
	}
	rec, ok := a.allocations[allocationID]
	if !ok {
		return nil, errf("NOT_FOUND", "allocation %q does not exist", allocationID)
	}
	if rec.Status != "ACTIVE" {
		return nil, errf("INVALID_STATE", "allocation %q in status %q cannot be released", allocationID, rec.Status)
	}
	// Pre-compute the total so an overflow aborts before any mutation.
	var planned int64
	for _, line := range rec.Allocations {
		if line.AllocatedEach <= 0 {
			continue
		}
		total, ap := addInt64(planned, line.AllocatedEach)
		if ap != nil {
			return nil, ap
		}
		planned = total
	}
	released, ap := a.releaseAllocationStock(rec, "RELEASE")
	if ap != nil {
		return nil, ap
	}
	rec.Status = "RELEASED"
	return map[string]any{
		"allocation_id": rec.AllocationID,
		"dc_id":         rec.DCID,
		"sku_id":        rec.SKUID,
		"released_each": released,
		"status":        "RELEASED",
	}, nil
}
