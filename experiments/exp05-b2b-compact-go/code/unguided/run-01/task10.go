package main

import (
	"sort"
	"strings"
)

// ---------------------------------------------------------------------------
// Task 10: per-(store, supplier) store credit buckets
// ---------------------------------------------------------------------------

type supplierCreditSetResult struct {
	StoreID     string `json:"store_id"`
	SupplierID  string `json:"supplier_id"`
	CreditLimit int64  `json:"credit_limit"`
}

type supplierCreditStatus struct {
	StoreID         string `json:"store_id"`
	SupplierID      string `json:"supplier_id"`
	CreditLimit     int64  `json:"credit_limit"`
	CreditUsed      int64  `json:"credit_used"`
	AvailableCredit int64  `json:"available_credit"`
}

// creditEntry records the quantity of a SKU that was charged to a supplier's
// credit bucket on a PO, so refunds can restore the exact bucket(s) charged.
type creditEntry struct {
	SKUID        string
	SupplierID   string
	QuantityEach int64
}

func creditBucketKey(storeID, supplierID string) string {
	return storeID + "\x1f" + supplierID
}

// effectiveCreditLimit returns the limit for a (store, supplier) bucket: an
// explicit override when set, otherwise the store's registered default.
func (s *State) effectiveCreditLimit(storeID, supplierID string) int64 {
	if v, ok := s.supplierCreditLimits[creditBucketKey(storeID, supplierID)]; ok {
		return v
	}
	if st, ok := s.stores[storeID]; ok {
		return st.CreditLimit
	}
	return 0
}

func (s *State) creditUsedFor(storeID, supplierID string) int64 {
	return s.creditUsed[creditBucketKey(storeID, supplierID)]
}

func (s *State) chargeCredit(storeID, supplierID string, amount int64) {
	if amount <= 0 {
		return
	}
	k := creditBucketKey(storeID, supplierID)
	combined, ok := addNonNeg(s.creditUsed[k], amount)
	if !ok {
		return
	}
	s.creditUsed[k] = combined
}

// refundCredit returns credit to a single (store, supplier) bucket, flooring
// the bucket's used amount at zero. It returns the requested refund amount.
func (s *State) refundCredit(storeID, supplierID string, amount int64) int64 {
	if amount <= 0 {
		return 0
	}
	k := creditBucketKey(storeID, supplierID)
	used := s.creditUsed[k]
	if used < amount {
		used = 0
	} else {
		used -= amount
	}
	s.creditUsed[k] = used
	return amount
}

// storeCreditUsedTotal sums credit_used across every supplier bucket of a store.
func (s *State) storeCreditUsedTotal(storeID string) int64 {
	prefix := storeID + "\x1f"
	var total int64
	for k, v := range s.creditUsed {
		if strings.HasPrefix(k, prefix) {
			if combined, ok := addSigned(total, v); ok {
				total = combined
			}
		}
	}
	return total
}

// checkCreditCharges verifies headroom for every touched supplier bucket
// before any bucket is charged. Costs are checked in sorted supplier order so
// failure reporting is deterministic.
func (s *State) checkCreditCharges(storeID string, costs map[string]int64) *apiError {
	suppliers := make([]string, 0, len(costs))
	for sup := range costs {
		suppliers = append(suppliers, sup)
	}
	sort.Strings(suppliers)
	for _, supplierID := range suppliers {
		used := s.creditUsedFor(storeID, supplierID)
		newUsed, ok := addNonNeg(used, costs[supplierID])
		if !ok || newUsed > s.effectiveCreditLimit(storeID, supplierID) {
			return errf("CREDIT_LIMIT_EXCEEDED",
				"credit limit exceeded for store %q and supplier %q", storeID, supplierID)
		}
	}
	return nil
}

// lineSuppliersFromCreditEntries derives the per-SKU supplier attribution of a
// PO from its credit entries (first supplier seen for each SKU wins).
func lineSuppliersFromCreditEntries(entries []creditEntry) map[string]string {
	if len(entries) == 0 {
		return nil
	}
	m := make(map[string]string, len(entries))
	for _, e := range entries {
		if _, seen := m[e.SKUID]; !seen {
			m[e.SKUID] = e.SupplierID
		}
	}
	return m
}

// poLineSupplier resolves the supplier attribution of a PO line, falling back
// to the SKU's default registered supplier.
func (s *State) poLineSupplier(po *PurchaseOrder, skuID string) string {
	if po != nil && po.LineSuppliers != nil {
		if sup, ok := po.LineSuppliers[skuID]; ok && sup != "" {
			return sup
		}
	}
	if sku, ok := s.skus[skuID]; ok {
		return sku.SupplierID
	}
	return ""
}

// refundPOCredit returns every credit entry recorded on a PO to the exact
// (store, supplier) buckets that were charged, flooring each bucket at zero.
func (s *State) refundPOCredit(po *PurchaseOrder) int64 {
	var total int64
	if len(po.CreditEntries) == 0 {
		if po.TotalCost > 0 {
			sup := ""
			if len(po.Lines) > 0 {
				sup = s.poLineSupplier(po, po.Lines[0].SKUID)
			}
			s.refundCredit(po.StoreID, sup, po.TotalCost)
			return po.TotalCost
		}
		return 0
	}
	for _, e := range po.CreditEntries {
		if e.QuantityEach <= 0 {
			continue
		}
		amt, ok := mulNonNeg(e.QuantityEach, po.UnitPrice)
		if !ok {
			continue
		}
		s.refundCredit(po.StoreID, e.SupplierID, amt)
		if v, ok := addNonNeg(total, amt); ok {
			total = v
		}
	}
	po.CreditEntries = nil
	return total
}

// ---------------------------------------------------------------------------
// set_supplier_credit / get_supplier_credit
// ---------------------------------------------------------------------------

func (s *State) opSetSupplierCredit(r request) (any, *apiError) {
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	creditLimit, aerr := r.reqInt("credit_limit")
	if aerr != nil {
		return nil, aerr
	}
	if creditLimit < 0 {
		return nil, errf("VALIDATION_ERROR", "credit_limit must be >= 0")
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, exists := s.suppliers[supplierID]; !exists {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	s.supplierCreditLimits[creditBucketKey(storeID, supplierID)] = creditLimit
	return supplierCreditSetResult{
		StoreID:     storeID,
		SupplierID:  supplierID,
		CreditLimit: creditLimit,
	}, nil
}

func (s *State) opGetSupplierCredit(r request) (any, *apiError) {
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if _, exists := s.suppliers[supplierID]; !exists {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	limit := s.effectiveCreditLimit(storeID, supplierID)
	used := s.creditUsedFor(storeID, supplierID)
	return supplierCreditStatus{
		StoreID:         storeID,
		SupplierID:      supplierID,
		CreditLimit:     limit,
		CreditUsed:      used,
		AvailableCredit: limit - used,
	}, nil
}
