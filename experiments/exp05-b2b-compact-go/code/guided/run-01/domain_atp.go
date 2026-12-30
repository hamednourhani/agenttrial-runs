package main

// supplierPOInboundStatuses are the supplier PO states whose outstanding
// ordered-minus-received Each count as inbound supply.
var supplierPOInboundStatuses = map[string]bool{
	"CREATED":            true,
	"ACKNOWLEDGED":       true,
	"PARTIALLY_RECEIVED": true,
}

// inboundSupplierPOEach sums the outstanding ordered-minus-received Each of
// supplier POs that are still inbound to a (dc, sku) location.
func (a *App) inboundSupplierPOEach(dcID, skuID string) (int64, *AppError) {
	var inboundPOEach int64
	for _, spo := range a.supplierPOs {
		if spo.DCID != dcID || spo.SKUID != skuID {
			continue
		}
		if !supplierPOInboundStatuses[spo.Status] {
			continue
		}
		outstanding := spo.OrderedEach - spo.ReceivedEach
		if outstanding <= 0 {
			continue
		}
		total, ap := addInt64(inboundPOEach, outstanding)
		if ap != nil {
			return 0, ap
		}
		inboundPOEach = total
	}
	return inboundPOEach, nil
}

// inboundTransferEach sums the in-flight inter-DC transfers heading toward a
// (dc, sku) location.
func (a *App) inboundTransferEach(dcID, skuID string) (int64, *AppError) {
	var inTransitInEach int64
	for _, tr := range a.transfers {
		if tr.ToDCID != dcID || tr.SKUID != skuID || tr.Status != "IN_TRANSIT" {
			continue
		}
		total, ap := addInt64(inTransitInEach, tr.QuantityEach)
		if ap != nil {
			return 0, ap
		}
		inTransitInEach = total
	}
	return inTransitInEach, nil
}

// backorderedPOEach sums the BACKORDERED replenishment PO lines (root and
// child POs alike) for a (dc, sku) location.
func (a *App) backorderedPOEach(dcID, skuID string) (int64, *AppError) {
	var backorderedEach int64
	for _, po := range a.pos {
		if po.DCID != dcID || po.Status != "BACKORDERED" {
			continue
		}
		for _, line := range po.Lines {
			if line.SKUID != skuID {
				continue
			}
			total, ap := addInt64(backorderedEach, line.QuantityEach)
			if ap != nil {
				return 0, ap
			}
			backorderedEach = total
		}
	}
	return backorderedEach, nil
}

// expiredExposureEach sums the still-available quantity of lots whose expiry
// date has passed as of asOfDate (expiry_date <= as_of_date).
func (a *App) expiredExposureEach(dcID, skuID, asOfDate string) (int64, *AppError) {
	var expiredExposure int64
	for _, lot := range a.lotsAtLocation(dcID, skuID) {
		if lot.AvailableEach <= 0 || !dateExpired(lot.ExpiryDate, asOfDate) {
			continue
		}
		total, ap := addInt64(expiredExposure, lot.AvailableEach)
		if ap != nil {
			return 0, ap
		}
		expiredExposure = total
	}
	return expiredExposure, nil
}

// computeNetATPEach applies the shared net-ATP formula:
// available + inbound_po + in_transit_in - backordered.
func computeNetATPEach(availableEach, inboundPOEach, inTransitInEach, backorderedEach int64) (int64, *AppError) {
	net, ap := addSignedInt64(availableEach, inboundPOEach)
	if ap != nil {
		return 0, ap
	}
	net, ap = addSignedInt64(net, inTransitInEach)
	if ap != nil {
		return 0, ap
	}
	return addSignedInt64(net, -backorderedEach)
}

// opGetATP synthesizes a read-only cross-echelon available-to-promise view for
// one (dc, sku) location: ledger balances, lot expiry exposure, inbound
// supplier POs, inbound inter-DC transfers and backordered replenishment POs.
// It never mutates state.
func (a *App) opGetATP(req Request) (any, *AppError) {
	dcID, ap := req.nonEmptyStr("dc_id")
	if ap != nil {
		return nil, ap
	}
	skuID, ap := req.nonEmptyStr("sku_id")
	if ap != nil {
		return nil, ap
	}
	asOfDate, hasAsOf, ap := req.optionalISODate("as_of_date")
	if ap != nil {
		return nil, ap
	}
	if !hasAsOf && a.clockNow != "" {
		// Default to the business clock date when one is set; a fully unset
		// clock preserves the legacy behaviour (no expiry filter).
		asOfDate = a.clockNow
		hasAsOf = true
	}

	if _, ok := a.dcs[dcID]; !ok {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	if _, ok := a.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}

	// Available: materialized DC AVAILABLE balance, net of expired lot stock
	// exposure when the query is pinned to an as-of date.
	availableEach := a.balance(dcAvailableBucket(dcID), skuID)
	reservedEach := a.balance(dcReservedBucket(dcID), skuID)

	expiredExposure := int64(0)
	exposedLots := make([]*Lot, 0)
	for _, lot := range a.lotsAtLocation(dcID, skuID) {
		if lot.AvailableEach <= 0 {
			continue
		}
		if hasAsOf {
			if dateExpired(lot.ExpiryDate, asOfDate) {
				total, ap := addInt64(expiredExposure, lot.AvailableEach)
				if ap != nil {
					return nil, ap
				}
				expiredExposure = total
				continue
			}
		}
		exposedLots = append(exposedLots, lot)
	}
	if hasAsOf {
		nuanced, ap := addSignedInt64(availableEach, -expiredExposure)
		if ap != nil {
			return nil, ap
		}
		availableEach = nuanced
	}
	sortLotsByFEFO(exposedLots)
	lotViews := make([]map[string]any, 0, len(exposedLots))
	for _, lot := range exposedLots {
		lotViews = append(lotViews, map[string]any{
			"lot_id":         lot.LotID,
			"expiry_date":    lot.ExpiryDate,
			"available_each": lot.AvailableEach,
		})
	}

	// Inbound supplier POs: outstanding ordered-minus-received Each.
	inboundPOEach, ap := a.inboundSupplierPOEach(dcID, skuID)
	if ap != nil {
		return nil, ap
	}

	// Inbound inter-DC transfers still in flight toward this DC.
	inTransitInEach, ap := a.inboundTransferEach(dcID, skuID)
	if ap != nil {
		return nil, ap
	}

	// Backordered replenishment demand at this DC (root and child POs alike).
	backorderedEach, ap := a.backorderedPOEach(dcID, skuID)
	if ap != nil {
		return nil, ap
	}

	netATPEach, ap := computeNetATPEach(availableEach, inboundPOEach, inTransitInEach, backorderedEach)
	if ap != nil {
		return nil, ap
	}

	return map[string]any{
		"dc_id":              dcID,
		"sku_id":             skuID,
		"available_each":     availableEach,
		"reserved_each":      reservedEach,
		"inbound_po_each":    inboundPOEach,
		"in_transit_in_each": inTransitInEach,
		"backordered_each":   backorderedEach,
		"net_atp_each":       netATPEach,
		"lots":               lotViews,
	}, nil
}
