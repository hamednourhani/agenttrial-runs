package main

import "strconv"

// ---------- bucket naming helpers ----------

const (
	bucketExternalVendor = "EXTERNAL_VENDOR"
	bucketOutbound       = "OUTBOUND_CONSUMED"
	bucketInTransit      = "IN_TRANSIT"
)

func dcAvailableBucket(dcID string) string { return "DC:" + dcID + ":AVAILABLE" }
func dcReservedBucket(dcID string) string  { return "DC:" + dcID + ":RESERVED" }

// ---------- entity / record types ----------

type Supplier struct {
	SupplierID string `json:"supplier_id"`
	Name       string `json:"name"`
}

type DistributionCenter struct {
	DCID   string `json:"dc_id"`
	Name   string `json:"name"`
	Region string `json:"region"`
}

type Store struct {
	StoreID     string `json:"store_id"`
	Name        string `json:"name"`
	Tier        string `json:"tier"`
	CreditLimit int64  `json:"credit_limit"`
	CreditUsed  int64  `json:"-"`
}

type SKU struct {
	SKUID          string `json:"sku_id"`
	Name           string `json:"name"`
	SupplierID     string `json:"supplier_id"`
	UnitsPerCase   int64  `json:"units_per_case"`
	CasesPerPallet int64  `json:"cases_per_pallet"`
}

// Movement is one immutable double-entry ledger record.
type Movement struct {
	MovementID   string `json:"movement_id"`
	FromBucket   string `json:"from_bucket"`
	ToBucket     string `json:"to_bucket"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
}

type POLine struct {
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
}

type PurchaseOrder struct {
	POID      string   `json:"po_id"`
	StoreID   string   `json:"store_id"`
	DCID      string   `json:"dc_id"`
	Status    string   `json:"status"`
	TotalCost int64    `json:"total_cost"`
	Lines     []POLine `json:"lines"`
}

type SupplierPO struct {
	SPOID        string `json:"spo_id"`
	SupplierID   string `json:"supplier_id"`
	DCID         string `json:"dc_id"`
	SKUID        string `json:"sku_id"`
	OrderedEach  int64  `json:"ordered_each"`
	ReceivedEach int64  `json:"received_each"`
	Status       string `json:"status"`
}

type GRNResult struct {
	GRNID             string `json:"grn_id"`
	SPOID             string `json:"spo_id"`
	DCID              string `json:"dc_id"`
	SKUID             string `json:"sku_id"`
	ReceivedEach      int64  `json:"received_each"`
	TotalReceivedEach int64  `json:"total_received_each"`
	Status            string `json:"status"`
}

type DispatchResult struct {
	EventID             string `json:"event_id"`
	IdempotencyKey      string `json:"idempotency_key"`
	POID                string `json:"po_id"`
	ShipmentID          string `json:"shipment_id"`
	DCID                string `json:"dc_id"`
	Status              string `json:"status"`
	TotalDispatchedEach int64  `json:"total_dispatched_each"`
}

// ---------- state ----------

type State struct {
	suppliers map[string]*Supplier
	dcs       map[string]*DistributionCenter
	stores    map[string]*Store
	skus      map[string]*SKU

	balances    map[string]int64
	movements   []Movement
	movementIDs map[string]bool

	pos  map[string]*PurchaseOrder
	spos map[string]*SupplierPO
	grns map[string]bool

	dispatchByEvent map[string]*DispatchResult
	dispatchByIdem  map[string]*DispatchResult
}

func newState() *State {
	return &State{
		suppliers:       map[string]*Supplier{},
		dcs:             map[string]*DistributionCenter{},
		stores:          map[string]*Store{},
		skus:            map[string]*SKU{},
		balances:        map[string]int64{},
		movements:       []Movement{},
		movementIDs:     map[string]bool{},
		pos:             map[string]*PurchaseOrder{},
		spos:            map[string]*SupplierPO{},
		grns:            map[string]bool{},
		dispatchByEvent: map[string]*DispatchResult{},
		dispatchByIdem:  map[string]*DispatchResult{},
	}
}

func balanceKey(bucket, skuID string) string {
	return bucket + "\x00" + skuID
}

// balance returns the current ledger balance for (bucket, sku).
func (s *State) balance(bucket, skuID string) int64 {
	return s.balances[balanceKey(bucket, skuID)]
}

// uniqueMovementID returns base if unused, otherwise base with a numeric suffix.
func (s *State) uniqueMovementID(base string) string {
	if !s.movementIDs[base] {
		return base
	}
	for i := 2; ; i++ {
		cand := base + "#" + strconv.Itoa(i)
		if !s.movementIDs[cand] {
			return cand
		}
	}
}

// applyMovement appends an immutable movement and updates derived balances.
func (s *State) applyMovement(mv Movement) {
	s.movements = append(s.movements, mv)
	s.movementIDs[mv.MovementID] = true
	s.balances[balanceKey(mv.FromBucket, mv.SKUID)] -= mv.QuantityEach
	s.balances[balanceKey(mv.ToBucket, mv.SKUID)] += mv.QuantityEach
}

// convertQuantity converts qty of unit into integral EACH using the SKU's UOM.
func convertQuantity(sku *SKU, qty int64, unit string) (int64, *apiErr) {
	switch unit {
	case "EACH":
		return qty, nil
	case "CASE":
		return mulInt64(qty, sku.UnitsPerCase)
	case "PALLET":
		perPallet, e := mulInt64(sku.CasesPerPallet, sku.UnitsPerCase)
		if e != nil {
			return 0, e
		}
		return mulInt64(qty, perPallet)
	default:
		return 0, errCode("INVALID_VALUE", "unit must be one of EACH, CASE, PALLET")
	}
}
