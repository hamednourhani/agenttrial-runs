package main

// locationKey identifies one (dc, sku) projection that may drift from the
// append-only ledger and therefore be frozen.
type locationKey struct {
	dcID  string
	skuID string
}

// isFrozen reports whether a (dc, sku) location is currently frozen.
func (a *App) isFrozen(dcID, skuID string) bool {
	return a.frozen[locationKey{dcID: dcID, skuID: skuID}]
}

// replayedBalance derives a bucket/sku balance purely from the append-only
// ledger, ignoring the materialized balance cache.
func (a *App) replayedBalance(bucket, skuID string) int64 {
	var total int64
	for _, mv := range a.movements {
		if mv.SKUID != skuID {
			continue
		}
		if mv.ToBucket == bucket {
			total += mv.QuantityEach
		}
		if mv.FromBucket == bucket {
			total -= mv.QuantityEach
		}
	}
	return total
}

// opInjectBalanceDrift perturbs only the materialized balance of a
// (bucket, sku) pair, leaving the ledger untouched so reconciliation can
// detect the divergence.
func (a *App) opInjectBalanceDrift(req Request) (any, *AppError) {
	bucket, ap := req.nonEmptyStr("bucket")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	delta, ap := req.intStrict("delta_each")
	if ap != nil {
		return nil, ap
	}
	if delta == 0 {
		return nil, errf("INVALID_VALUE", "field \"delta_each\" must be non-zero")
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	key := bucketKey{bucket: bucket, skuID: skuID}
	next, ap := addSignedInt64(a.balances[key], delta)
	if ap != nil {
		return nil, ap
	}
	a.balances[key] = next
	return map[string]any{
		"bucket":            bucket,
		"sku_id":            skuID,
		"materialized_each": next,
	}, nil
}

// opReconcileSKU compares materialized DC balances against replayed ledger
// totals and freezes the (dc, sku) location on any divergence.
func (a *App) opReconcileSKU(req Request) (any, *AppError) {
	dcID, ap := req.nonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	availableBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	availableMaterialized := a.balance(availableBucket, skuID)
	availableReplayed := a.replayedBalance(availableBucket, skuID)
	reservedMaterialized := a.balance(reservedBucket, skuID)
	reservedReplayed := a.replayedBalance(reservedBucket, skuID)

	drift := availableMaterialized != availableReplayed || reservedMaterialized != reservedReplayed
	if drift {
		a.frozen[locationKey{dcID: dcID, skuID: skuID}] = true
	}
	return map[string]any{
		"dc_id":                  dcID,
		"sku_id":                 skuID,
		"drift_detected":         drift,
		"frozen":                 a.isFrozen(dcID, skuID),
		"available_materialized": availableMaterialized,
		"available_replayed":     availableReplayed,
		"reserved_materialized":  reservedMaterialized,
		"reserved_replayed":      reservedReplayed,
	}, nil
}

// opRebuildProjection restores both DC buckets of a (dc, sku) location from the
// append-only ledger and lifts any freeze on it.
func (a *App) opRebuildProjection(req Request) (any, *AppError) {
	dcID, ap := req.nonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	availableBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	availableEach := a.replayedBalance(availableBucket, skuID)
	reservedEach := a.replayedBalance(reservedBucket, skuID)
	a.balances[bucketKey{bucket: availableBucket, skuID: skuID}] = availableEach
	a.balances[bucketKey{bucket: reservedBucket, skuID: skuID}] = reservedEach
	delete(a.frozen, locationKey{dcID: dcID, skuID: skuID})
	return map[string]any{
		"dc_id":          dcID,
		"sku_id":         skuID,
		"frozen":         false,
		"available_each": availableEach,
		"reserved_each":  reservedEach,
	}, nil
}
