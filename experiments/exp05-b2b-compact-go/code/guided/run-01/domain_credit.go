package main

// Per-(store, supplier) store credit.
//
// Store credit is enforced independently per (store_id, supplier_id) bucket
// instead of as a single pool per store. A bucket's effective limit defaults to
// the store's registered credit_limit until set_supplier_credit installs an
// explicit override; the used amount is tracked per bucket and store-wide
// totals are derived on demand.
//
// Every reservation path (submit_po, reserve_fefo_po, receive_cross_dock,
// vmi_replenish) charges the bucket of the supplier that owns the line and
// records the exact amounts charged on the PO (PO.CreditCharges), so
// cancel_po, amend_po and clock-driven expiry refund exactly those buckets;
// dispose_rma reverses the RMA's credit against the SKU's supplier bucket. Every
// refund is floored at the bucket's used credit.

// creditKey identifies one (store, supplier) credit bucket.
type creditKey struct {
	storeID    string
	supplierID string
}

// supplierCharge is an amount charged to (or refunded from) one supplier bucket
// of a store. Ordered slices of supplierCharge keep first-seen supplier order so
// error reporting stays deterministic.
type supplierCharge struct {
	supplierID string
	amount     int64
}

// creditLimit returns the effective credit limit of a (store, supplier) bucket:
// the explicit override when one is set, otherwise the store's registered
// credit_limit.
func (a *App) creditLimit(storeID, supplierID string) int64 {
	if limit, ok := a.supplierCreditLimits[creditKey{storeID: storeID, supplierID: supplierID}]; ok {
		return limit
	}
	if store, ok := a.stores[storeID]; ok {
		return store.CreditLimit
	}
	return 0
}

// creditUsed returns the credit currently charged to a (store, supplier) bucket.
func (a *App) creditUsed(storeID, supplierID string) int64 {
	return a.supplierCreditUsed[creditKey{storeID: storeID, supplierID: supplierID}]
}

// chargeSupplierCredit adds amount to a (store, supplier) credit bucket.
// Callers must have verified headroom beforehand.
func (a *App) chargeSupplierCredit(storeID, supplierID string, amount int64) {
	if amount == 0 {
		return
	}
	a.supplierCreditUsed[creditKey{storeID: storeID, supplierID: supplierID}] += amount
}

// refundSupplierCredit reduces a (store, supplier) bucket by up to amount,
// floored at zero, and returns the amount actually refunded.
func (a *App) refundSupplierCredit(storeID, supplierID string, amount int64) int64 {
	key := creditKey{storeID: storeID, supplierID: supplierID}
	used := a.supplierCreditUsed[key]
	if amount <= 0 || used <= 0 {
		return 0
	}
	refund := amount
	if refund > used {
		refund = used
	}
	a.supplierCreditUsed[key] = used - refund
	return refund
}

// totalCreditUsed sums the used credit of every supplier bucket of a store.
func (a *App) totalCreditUsed(storeID string) int64 {
	var total int64
	for key, used := range a.supplierCreditUsed {
		if key.storeID == storeID {
			total += used
		}
	}
	return total
}

// supplierChargesForGroups sums quantity * unitPrice per supplier across the
// (sku, supplier) demand groups, preserving first-seen supplier order.
func supplierChargesForGroups(groups []poLineGroup, unitPrice int64) ([]supplierCharge, *AppError) {
	index := make(map[string]int, len(groups))
	charges := make([]supplierCharge, 0, len(groups))
	for _, group := range groups {
		cost, ap := mulInt64(group.quantityEach, unitPrice)
		if ap != nil {
			return nil, ap
		}
		if i, seen := index[group.supplierID]; seen {
			sum, ap := addInt64(charges[i].amount, cost)
			if ap != nil {
				return nil, ap
			}
			charges[i].amount = sum
			continue
		}
		index[group.supplierID] = len(charges)
		charges = append(charges, supplierCharge{supplierID: group.supplierID, amount: cost})
	}
	return charges, nil
}

// checkSupplierCharges verifies that every touched supplier bucket can absorb
// its requested charge. It is the atomic headroom gate: no bucket is charged
// unless every bucket fits.
func (a *App) checkSupplierCharges(storeID string, charges []supplierCharge) *AppError {
	for _, c := range charges {
		available := a.creditLimit(storeID, c.supplierID) - a.creditUsed(storeID, c.supplierID)
		if c.amount > available {
			return errf("CREDIT_LIMIT_EXCEEDED",
				"store %q has insufficient available credit with supplier %q", storeID, c.supplierID)
		}
	}
	return nil
}

// chargeSupplierCharges applies every charge to its own supplier bucket.
func (a *App) chargeSupplierCharges(storeID string, charges []supplierCharge) {
	for _, c := range charges {
		a.chargeSupplierCredit(storeID, c.supplierID, c.amount)
	}
}

// addCreditCharge records (or tops up) the credit a PO charged to one supplier
// bucket of its store, so a later refund can target the exact bucket.
func (po *PO) addCreditCharge(supplierID string, amount int64) {
	if amount == 0 {
		return
	}
	for i := range po.CreditCharges {
		if po.CreditCharges[i].supplierID == supplierID {
			po.CreditCharges[i].amount += amount
			return
		}
	}
	po.CreditCharges = append(po.CreditCharges, supplierCharge{supplierID: supplierID, amount: amount})
}

// recordCreditCharges stamps every charge of a reservation onto the PO.
func (po *PO) recordCreditCharges(charges []supplierCharge) {
	for _, c := range charges {
		po.addCreditCharge(c.supplierID, c.amount)
	}
}

// reduceCreditGroup shrinks the demand group of a PO by qty, dropping the group
// entirely when nothing remains (cross-dock reductions). Groups of the exact
// (sku, supplier) pair absorb the reduction first; any remainder falls back to
// the SKU's own groups so the breakdown always matches the PO lines.
func (po *PO) reduceCreditGroup(skuID, supplierID string, qty int64) {
	if qty <= 0 {
		return
	}
	remaining := qty
	exact := make([]int, 0, len(po.Groups))
	bySKU := make([]int, 0, len(po.Groups))
	for i, group := range po.Groups {
		if group.skuID != skuID {
			continue
		}
		if group.supplierID == supplierID {
			exact = append(exact, i)
		}
		bySKU = append(bySKU, i)
	}
	for _, order := range [][]int{exact, bySKU} {
		for _, i := range order {
			if remaining <= 0 {
				break
			}
			if po.Groups[i].quantityEach == 0 {
				continue
			}
			if remaining >= po.Groups[i].quantityEach {
				remaining -= po.Groups[i].quantityEach
				po.Groups[i].quantityEach = 0
				continue
			}
			po.Groups[i].quantityEach -= remaining
			remaining = 0
		}
	}
	kept := make([]poLineGroup, 0, len(po.Groups))
	for _, group := range po.Groups {
		if group.quantityEach == 0 {
			continue
		}
		kept = append(kept, group)
	}
	po.Groups = kept
}

// recordedCharge returns the credit a PO currently has charged to a supplier.
func (po *PO) recordedCharge(supplierID string) int64 {
	for _, charge := range po.CreditCharges {
		if charge.supplierID == supplierID {
			return charge.amount
		}
	}
	return 0
}

// refundPOCredit refunds a PO's outstanding charges, bucket by bucket, each
// floored at the bucket's used credit, and reports the total actually refunded.
func (a *App) refundPOCredit(po *PO) (int64, *AppError) {
	refunds := make([]int64, len(po.CreditCharges))
	var total int64
	for i, charge := range po.CreditCharges {
		refund := charge.amount
		if used := a.creditUsed(po.StoreID, charge.supplierID); refund > used {
			refund = used
		}
		if refund < 0 {
			refund = 0
		}
		sum, ap := addInt64(total, refund)
		if ap != nil {
			return 0, ap
		}
		total = sum
		refunds[i] = refund
	}
	for i := range po.CreditCharges {
		a.refundSupplierCredit(po.StoreID, po.CreditCharges[i].supplierID, refunds[i])
		po.CreditCharges[i].amount -= refunds[i]
	}
	return total, nil
}

// reducePOCredit refunds a decrease-only amendment's per-supplier reductions,
// capped by the credit the PO still holds in each bucket and floored at the
// bucket's used credit, and reports the total actually refunded.
func (a *App) reducePOCredit(po *PO, reductions []supplierCharge) (int64, *AppError) {
	refunds := make([]int64, len(reductions))
	var total int64
	for i, reduction := range reductions {
		refund := reduction.amount
		if outstanding := po.recordedCharge(reduction.supplierID); refund > outstanding {
			refund = outstanding
		}
		if used := a.creditUsed(po.StoreID, reduction.supplierID); refund > used {
			refund = used
		}
		if refund < 0 {
			refund = 0
		}
		sum, ap := addInt64(total, refund)
		if ap != nil {
			return 0, ap
		}
		total = sum
		refunds[i] = refund
	}
	for i, reduction := range reductions {
		a.refundSupplierCredit(po.StoreID, reduction.supplierID, refunds[i])
		for j := range po.CreditCharges {
			if po.CreditCharges[j].supplierID == reduction.supplierID {
				po.CreditCharges[j].amount -= refunds[i]
				break
			}
		}
	}
	return total, nil
}

// resolveCreditCounterparty validates that both sides of a credit bucket are
// registered master data.
func (a *App) resolveCreditCounterparty(req Request) (string, string, *AppError) {
	storeID, ap := req.nonEmptyStr("store_id")
	if ap != nil {
		return "", "", ap
	}
	supplierID, ap := req.nonEmptyStr("supplier_id")
	if ap != nil {
		return "", "", ap
	}
	if _, ok := a.stores[storeID]; !ok {
		return "", "", errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, ok := a.suppliers[supplierID]; !ok {
		return "", "", errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	return storeID, supplierID, nil
}

// opSetSupplierCredit installs or replaces the explicit credit limit override of
// one (store, supplier) bucket without altering any other bucket's limit or any
// bucket's already used credit.
func (a *App) opSetSupplierCredit(req Request) (any, *AppError) {
	storeID, supplierID, ap := a.resolveCreditCounterparty(req)
	if ap != nil {
		return nil, ap
	}
	creditLimit, ap := req.nonNegativeInt("credit_limit")
	if ap != nil {
		return nil, ap
	}
	a.supplierCreditLimits[creditKey{storeID: storeID, supplierID: supplierID}] = creditLimit
	return map[string]any{
		"store_id":     storeID,
		"supplier_id":  supplierID,
		"credit_limit": creditLimit,
	}, nil
}

// opGetSupplierCredit reports the effective limit, used and available credit of
// one (store, supplier) bucket.
func (a *App) opGetSupplierCredit(req Request) (any, *AppError) {
	storeID, supplierID, ap := a.resolveCreditCounterparty(req)
	if ap != nil {
		return nil, ap
	}
	limit := a.creditLimit(storeID, supplierID)
	used := a.creditUsed(storeID, supplierID)
	return map[string]any{
		"store_id":         storeID,
		"supplier_id":      supplierID,
		"credit_limit":     limit,
		"credit_used":      used,
		"available_credit": limit - used,
	}, nil
}
