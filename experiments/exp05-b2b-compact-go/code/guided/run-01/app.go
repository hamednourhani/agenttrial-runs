package main

import (
	"fmt"
	"math"
)

// Supplier is registered master data for an upstream vendor.
type Supplier struct {
	SupplierID string `json:"supplier_id"`
	Name       string `json:"name"`
}

// DC is a registered distribution center.
type DC struct {
	DCID   string `json:"dc_id"`
	Name   string `json:"name"`
	Region string `json:"region"`
}

// Store is a registered retail store. CreditLimit is the default credit limit
// for every (store, supplier) bucket that has no explicit override.
type Store struct {
	StoreID     string `json:"store_id"`
	Name        string `json:"name"`
	Tier        string `json:"tier"`
	CreditLimit int64  `json:"credit_limit"`
}

// SKU is a registered stock keeping unit.
type SKU struct {
	SKUID          string `json:"sku_id"`
	Name           string `json:"name"`
	SupplierID     string `json:"supplier_id"`
	UnitsPerCase   int64  `json:"units_per_case"`
	CasesPerPallet int64  `json:"cases_per_pallet"`
}

// Movement is one immutable double-entry record of the stock ledger.
type Movement struct {
	MovementID   string `json:"movement_id"`
	FromBucket   string `json:"from_bucket"`
	ToBucket     string `json:"to_bucket"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
}

type bucketKey struct {
	bucket string
	skuID  string
}

// POLine is an aggregated replenishment PO line in Each. Lines aggregate per
// SKU; the per-(sku, supplier) breakdown lives on PO.Groups.
type POLine struct {
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
}

// PO is a store replenishment purchase order. Children is only populated on
// SPLIT root orders and names the immediate (-A) and backorder (-B) children.
// ShipmentID remembers the WMS shipment that moved the order, so store receipts
// can be matched against it. UnitPrice is the per-Each price captured at
// submission time; cross-docking uses it to price partial reductions and the
// staged child POs it creates.
type PO struct {
	POID       string
	StoreID    string
	DCID       string
	Status     string
	TotalCost  int64
	UnitPrice  int64
	Lines      []POLine
	Children   []string
	ShipmentID string
	// ExpiresAt is the reservation expiry date ("YYYY-MM-DD"); empty means the
	// reservation never expires.
	ExpiresAt string
	// ParentPOID names the SPLIT root this PO is a child of (empty otherwise).
	ParentPOID string
	// LotAllocs remembers the FEFO lot consumption of a reserve_fefo_po so a
	// cancellation or expiry can restore reserved_each -> available_each.
	LotAllocs []lotAllocation
	// SupplierID is the supplier that placed a VMI replenishment PO (empty for
	// store-submitted POs).
	SupplierID string
	// CreditCharges records the credit this PO actually charged to each
	// (store, supplier) bucket it touched, so cancel_po, amend_po and expiry
	// refund exactly those buckets.
	CreditCharges []supplierCharge
	// Groups is the per-(sku, supplier) breakdown of Lines. Lines stay
	// aggregated per SKU for the wire format while credit follows the supplier
	// that owns each portion of the demand.
	Groups []poLineGroup
}

// poTotalEach sums every line quantity of a PO with overflow detection.
func poTotalEach(po *PO) (int64, *AppError) {
	var total int64
	for _, line := range po.Lines {
		next, ap := addInt64(total, line.QuantityEach)
		if ap != nil {
			return 0, ap
		}
		total = next
	}
	return total, nil
}

// pendingReceipt remembers an out-of-order store receipt that arrived before
// its dispatch, keyed by po_id in App.pendingReceipts.
type pendingReceipt struct {
	shipmentID string
}

// RMA is a reverse-logistics record moving store stock into DC quarantine until
// it is restocked or returned to the vendor.
type RMA struct {
	RMAID        string `json:"rma_id"`
	StoreID      string `json:"store_id"`
	DCID         string `json:"dc_id"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
	TotalCredit  int64  `json:"total_credit"`
	Reason       string `json:"reason"`
	Status       string `json:"status"`
}

// PODetail is the wire representation of a replenishment PO.
type PODetail struct {
	POID      string   `json:"po_id"`
	StoreID   string   `json:"store_id"`
	DCID      string   `json:"dc_id"`
	Status    string   `json:"status"`
	TotalCost int64    `json:"total_cost"`
	Lines     []POLine `json:"lines"`
	Children  []string `json:"children,omitempty"`
}

func (p *PO) detail() PODetail {
	lines := make([]POLine, len(p.Lines))
	copy(lines, p.Lines)
	var children []string
	if len(p.Children) > 0 {
		children = make([]string, len(p.Children))
		copy(children, p.Children)
	}
	return PODetail{
		POID:      p.POID,
		StoreID:   p.StoreID,
		DCID:      p.DCID,
		Status:    p.Status,
		TotalCost: p.TotalCost,
		Lines:     lines,
		Children:  children,
	}
}

// SupplierPO is an upstream inbound purchase order with receiving progress.
type SupplierPO struct {
	SPOID        string `json:"spo_id"`
	SupplierID   string `json:"supplier_id"`
	DCID         string `json:"dc_id"`
	SKUID        string `json:"sku_id"`
	OrderedEach  int64  `json:"ordered_each"`
	ReceivedEach int64  `json:"received_each"`
	Status       string `json:"status"`
}

// App holds all in-memory state for the process.
type App struct {
	suppliers   map[string]*Supplier
	dcs         map[string]*DC
	stores      map[string]*Store
	skus        map[string]*SKU
	movements   []Movement
	movementIDs map[string]bool
	balances    map[bucketKey]int64
	pos         map[string]*PO
	supplierPOs map[string]*SupplierPO
	grnIDs      map[string]bool

	// transfers holds inter-DC stock rebalancing transfers by transfer_id.
	transfers map[string]*DCTransfer
	// allocations holds fair-share allocation records by allocation_id.
	allocations map[string]*FairShareAllocation

	// lots holds lot-level DC receipts by lot_id; lotOrder preserves receipt
	// order so lot listings stay deterministic before explicit sorting.
	lots     map[string]*Lot
	lotOrder []string

	// vendorPacks holds supplier-specific pack configurations keyed by
	// (sku_id, supplier_id); the SKU itself keeps its default pack.
	vendorPacks map[packKey]*VendorPack
	// orderMultiples holds per-SKU order multiples (default 1).
	orderMultiples map[string]int64
	// supplierMOQs holds per-(sku, supplier) minimum order quantities.
	supplierMOQs map[packKey]int64

	// frozen marks (dc, sku) locations whose materialized balances drifted from
	// the append-only ledger; submit_po rejects any order touching them.
	frozen map[locationKey]bool
	// affinity maps store_id -> ordered dc_id priority list for auto-routing.
	affinity map[string][]string

	dispatchByEvent map[string]map[string]any
	dispatchByIdem  map[string]map[string]any

	// receiptByEvent / receiptByIdem cache successful ingest_store_receipt
	// payloads so replays return the exact original data with no new effects.
	receiptByEvent map[string]map[string]any
	receiptByIdem  map[string]map[string]any
	// pendingReceipts holds out-of-order receipts awaiting their dispatch.
	pendingReceipts map[string]pendingReceipt

	// discrepancyReceipts tracks consumed record_store_discrepancy_receipt ids.
	discrepancyReceipts map[string]bool
	// rmas holds reverse-logistics records by rma_id.
	rmas map[string]*RMA

	// crossDockSeq counts partial cross-docks per target PO so staged child ids
	// ("<target_po_id>-CD-<n>") increment monotonically.
	crossDockSeq map[string]int64

	// clockNow is the deterministic monotonic business clock ("YYYY-MM-DD");
	// the empty string means the clock has not been set yet.
	clockNow string

	// vmiConfigs holds Vendor-Managed Inventory agreements keyed by
	// (supplier_id, store_id, sku_id).
	vmiConfigs map[vmiKey]*VMIConfig
	// consumption accumulates reported daily store consumption per
	// (store_id, sku_id, day).
	consumption map[consumptionKey]int64

	// supplierCreditLimits holds explicit credit limit overrides per
	// (store_id, supplier_id) bucket; a missing bucket uses the store default.
	supplierCreditLimits map[creditKey]int64
	// supplierCreditUsed holds the credit currently charged per
	// (store_id, supplier_id) bucket.
	supplierCreditUsed map[creditKey]int64

	// outbox is the append-only, gap-free event log; outboxSeq is the last
	// sequence number handed out and ackedSeq the consumer acknowledgement
	// watermark.
	outbox    []OutboxEvent
	outboxSeq int64
	ackedSeq  int64

	seq int64
}

// NewApp creates an empty domain state.
func NewApp() *App {
	return &App{
		suppliers:       map[string]*Supplier{},
		dcs:             map[string]*DC{},
		stores:          map[string]*Store{},
		skus:            map[string]*SKU{},
		movements:       make([]Movement, 0),
		movementIDs:     map[string]bool{},
		balances:        map[bucketKey]int64{},
		pos:             map[string]*PO{},
		supplierPOs:     map[string]*SupplierPO{},
		grnIDs:          map[string]bool{},
		transfers:       map[string]*DCTransfer{},
		allocations:     map[string]*FairShareAllocation{},
		lots:            map[string]*Lot{},
		lotOrder:        make([]string, 0),
		vendorPacks:     map[packKey]*VendorPack{},
		orderMultiples:  map[string]int64{},
		supplierMOQs:    map[packKey]int64{},
		frozen:          map[locationKey]bool{},
		affinity:        map[string][]string{},
		dispatchByEvent: map[string]map[string]any{},
		dispatchByIdem:  map[string]map[string]any{},

		receiptByEvent:      map[string]map[string]any{},
		receiptByIdem:       map[string]map[string]any{},
		pendingReceipts:     map[string]pendingReceipt{},
		discrepancyReceipts: map[string]bool{},
		rmas:                map[string]*RMA{},
		crossDockSeq:        map[string]int64{},
		vmiConfigs:          map[vmiKey]*VMIConfig{},
		consumption:         map[consumptionKey]int64{},

		supplierCreditLimits: map[creditKey]int64{},
		supplierCreditUsed:   map[creditKey]int64{},

		outbox: make([]OutboxEvent, 0),
	}
}

// balance returns the current Each balance of a (bucket, sku) pair.
func (a *App) balance(bucket, skuID string) int64 {
	return a.balances[bucketKey{bucket: bucket, skuID: skuID}]
}

// appendMovement records an immutable double-entry movement and updates running
// balances. Callers must validate before invoking it.
func (a *App) appendMovement(mv Movement) {
	a.movements = append(a.movements, mv)
	a.movementIDs[mv.MovementID] = true
	a.balances[bucketKey{bucket: mv.FromBucket, skuID: mv.SKUID}] -= mv.QuantityEach
	a.balances[bucketKey{bucket: mv.ToBucket, skuID: mv.SKUID}] += mv.QuantityEach
}

// freshMovementID derives a system movement id that cannot collide with any
// previously recorded user or system movement id.
func (a *App) freshMovementID(base string) string {
	id := base
	for a.movementIDs[id] {
		a.seq++
		id = fmt.Sprintf("%s#%d", base, a.seq)
	}
	return id
}

// Bucket naming helpers.
const (
	bucketExternalVendor   = "EXTERNAL_VENDOR"
	bucketOutboundConsumed = "OUTBOUND_CONSUMED"
	bucketInTransit        = "IN_TRANSIT"
	bucketInTransitInterDC = "IN_TRANSIT_INTER_DC"
	bucketLossUnsellable   = "LOSS:UNSELLABLE"
)

func dcAvailableBucket(dcID string) string  { return "DC:" + dcID + ":AVAILABLE" }
func dcReservedBucket(dcID string) string   { return "DC:" + dcID + ":RESERVED" }
func dcQuarantineBucket(dcID string) string { return "DC:" + dcID + ":QUARANTINE" }

// Cross-docking stages inbound supplier stock for a specific store PO without
// ever passing through DC:<dc>:AVAILABLE.
func dcInboundDockBucket(dcID string) string      { return "DC:" + dcID + ":INBOUND_DOCK" }
func dcOutboundStagingBucket(dcID string) string { return "DC:" + dcID + ":OUTBOUND_STAGING" }

func storeOnHandBucket(storeID string) string { return "STORE:" + storeID + ":ON_HAND" }

func vendorCreditBucket(supplierID string) string { return "VENDOR_CREDIT:" + supplierID }

// mulInt64 multiplies two non-negative quantities with overflow detection.
func mulInt64(a, b int64) (int64, *AppError) {
	if a == 0 || b == 0 {
		return 0, nil
	}
	if a > 0 && b > 0 && a > math.MaxInt64/b {
		return 0, errf("QUANTITY_OVERFLOW", "quantity calculation overflowed")
	}
	if a < 0 || b < 0 {
		return a * b, nil
	}
	return a * b, nil
}

// addInt64 adds two non-negative quantities with overflow detection.
func addInt64(a, b int64) (int64, *AppError) {
	if a > 0 && b > 0 && a > math.MaxInt64-b {
		return 0, errf("QUANTITY_OVERFLOW", "quantity accumulation overflowed")
	}
	return a + b, nil
}

// addSignedInt64 adds two signed quantities (drift deltas may be negative) with
// overflow detection in both directions.
func addSignedInt64(a, b int64) (int64, *AppError) {
	if b > 0 && a > math.MaxInt64-b {
		return 0, errf("QUANTITY_OVERFLOW", "quantity accumulation overflowed")
	}
	if b < 0 && a < math.MinInt64-b {
		return 0, errf("QUANTITY_OVERFLOW", "quantity accumulation overflowed")
	}
	return a + b, nil
}
