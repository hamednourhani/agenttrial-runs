package main

import "strings"

// opSetStoreDCAffinity replaces a store's ordered DC routing priority list.
func (a *App) opSetStoreDCAffinity(req Request) (any, *AppError) {
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return nil, ap
	}
	if _, ok := a.stores[storeID]; !ok {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	rawList, ap := req.array("dc_priority")
	if ap != nil {
		return nil, ap
	}
	if len(rawList) == 0 {
		return nil, errf("INVALID_VALUE", "field \"dc_priority\" must be a non-empty list")
	}
	seen := make(map[string]bool, len(rawList))
	priority := make([]string, 0, len(rawList))
	for i, raw := range rawList {
		s, ok := raw.(string)
		if !ok {
			return nil, errf("INVALID_TYPE", "dc_priority[%d] must be a string", i)
		}
		dcID := strings.TrimSpace(s)
		if dcID == "" {
			return nil, errf("INVALID_VALUE", "dc_priority[%d] must be a non-empty string", i)
		}
		if seen[dcID] {
			return nil, errf("INVALID_VALUE", "dc_priority contains duplicate dc %q", dcID)
		}
		if _, ok := a.dcs[dcID]; !ok {
			return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
		}
		seen[dcID] = true
		priority = append(priority, dcID)
	}
	a.affinity[storeID] = priority
	copied := make([]string, len(priority))
	copy(copied, priority)
	return map[string]any{
		"store_id":    storeID,
		"dc_priority": copied,
	}, nil
}

// dcPriorityFor returns the configured affinity list for a store.
func (a *App) dcPriorityFor(storeID string) ([]string, bool) {
	priority, ok := a.affinity[storeID]
	if !ok || len(priority) == 0 {
		return nil, false
	}
	return priority, true
}

// firstFrozenSKU returns the first aggregated SKU frozen at dcID, if any.
func (a *App) firstFrozenSKU(dcID string, order []string) (string, bool) {
	for _, skuID := range order {
		if a.isFrozen(dcID, skuID) {
			return skuID, true
		}
	}
	return "", false
}

// immediatelyFulfillableEach is the total Each a DC can reserve right now for
// the aggregated order (never negative). Each SKU's contribution is floored to
// a whole order multiple, matching the split reservation rule.
func (a *App) immediatelyFulfillableEach(dcID string, order []string, aggregated map[string]int64) int64 {
	availableBucket := dcAvailableBucket(dcID)
	var total int64
	for _, skuID := range order {
		available := a.balance(availableBucket, skuID)
		if available <= 0 {
			continue
		}
		requested := aggregated[skuID]
		if available > requested {
			available = requested
		}
		total += floorToMultiple(available, a.orderMultipleFor(skuID))
	}
	return total
}

// selectFullFulfillmentDC picks the first DC in priority order that has no
// frozen order SKU and can fulfill every aggregated line in full.
func (a *App) selectFullFulfillmentDC(priority []string, order []string, aggregated map[string]int64) (string, *AppError) {
	for _, dcID := range priority {
		if _, ok := a.dcs[dcID]; !ok {
			continue
		}
		if _, frozen := a.firstFrozenSKU(dcID, order); frozen {
			continue
		}
		availableBucket := dcAvailableBucket(dcID)
		fulfillable := true
		for _, skuID := range order {
			if a.balance(availableBucket, skuID) < aggregated[skuID] {
				fulfillable = false
				break
			}
		}
		if fulfillable {
			return dcID, nil
		}
	}
	return "", errf("NO_ELIGIBLE_DC", "no dc in store affinity can fulfill the order in full")
}

// selectBestSplitDC picks the non-frozen DC in priority order that can
// immediately fulfill the largest total Each, breaking ties by priority order.
func (a *App) selectBestSplitDC(priority []string, order []string, aggregated map[string]int64) (string, *AppError) {
	best := ""
	bestTotal := int64(-1)
	for _, dcID := range priority {
		if _, ok := a.dcs[dcID]; !ok {
			continue
		}
		if _, frozen := a.firstFrozenSKU(dcID, order); frozen {
			continue
		}
		total := a.immediatelyFulfillableEach(dcID, order, aggregated)
		if total > bestTotal {
			bestTotal = total
			best = dcID
		}
	}
	if best == "" {
		return "", errf("NO_ELIGIBLE_DC", "no dc in store affinity is eligible for the order")
	}
	return best, nil
}
