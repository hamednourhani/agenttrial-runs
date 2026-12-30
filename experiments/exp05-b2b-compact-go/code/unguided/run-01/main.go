package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"sort"
	"strconv"
	"strings"
)

// ---------------------------------------------------------------------------
// Errors and envelopes
// ---------------------------------------------------------------------------

type apiError struct {
	Code    string
	Message string
}

func (e *apiError) Error() string { return e.Code + ": " + e.Message }

func errf(code, format string, args ...any) *apiError {
	return &apiError{Code: code, Message: fmt.Sprintf(format, args...)}
}

type okEnvelope struct {
	OK   bool `json:"ok"`
	Data any  `json:"data"`
}

type errorBody struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

type failEnvelope struct {
	OK    bool      `json:"ok"`
	Error errorBody `json:"error"`
}

// rawJSON carries an already-encoded response line (used for idempotent replay).
type rawJSON []byte

func marshalJSON(v any) []byte {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return []byte(`{"ok":false,"error":{"code":"INTERNAL_ERROR","message":"encoding failure"}}`)
	}
	return bytes.TrimRight(buf.Bytes(), "\n")
}

func okBytes(data any) []byte {
	return marshalJSON(okEnvelope{OK: true, Data: data})
}

func failBytes(e *apiError) []byte {
	return marshalJSON(failEnvelope{OK: false, Error: errorBody{Code: e.Code, Message: e.Message}})
}

// ---------------------------------------------------------------------------
// Request parsing helpers (strict integer literals)
// ---------------------------------------------------------------------------

type request map[string]any

func parseRequest(line []byte) (request, *apiError) {
	dec := json.NewDecoder(bytes.NewReader(line))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return nil, errf("INVALID_JSON", "invalid JSON request: %v", err)
	}
	if _, err := dec.Token(); err != io.EOF {
		return nil, errf("INVALID_JSON", "unexpected trailing data after JSON request")
	}
	obj, ok := v.(map[string]any)
	if !ok {
		return nil, errf("INVALID_REQUEST", "request must be a JSON object")
	}
	return request(obj), nil
}

// parseStrictInt accepts only plain integer literals (no decimal point, no exponent).
func parseStrictInt(lit string) (int64, bool) {
	if lit == "" {
		return 0, false
	}
	i := 0
	if lit[0] == '-' {
		i = 1
		if len(lit) == 1 {
			return 0, false
		}
	}
	for ; i < len(lit); i++ {
		if lit[i] < '0' || lit[i] > '9' {
			return 0, false
		}
	}
	v, err := strconv.ParseInt(lit, 10, 64)
	if err != nil {
		return 0, false
	}
	return v, true
}

func (r request) reqString(key string) (string, *apiError) {
	v, ok := r[key]
	if !ok {
		return "", errf("MISSING_FIELD", "missing required field %q", key)
	}
	s, ok := v.(string)
	if !ok {
		return "", errf("INVALID_TYPE", "field %q must be a string", key)
	}
	return s, nil
}

func (r request) reqNonEmpty(key string) (string, *apiError) {
	s, aerr := r.reqString(key)
	if aerr != nil {
		return "", aerr
	}
	if strings.TrimSpace(s) == "" {
		return "", errf("VALIDATION_ERROR", "field %q must be a non-empty string", key)
	}
	return s, nil
}

func (r request) reqInt(key string) (int64, *apiError) {
	v, ok := r[key]
	if !ok {
		return 0, errf("MISSING_FIELD", "missing required field %q", key)
	}
	n, ok := v.(json.Number)
	if !ok {
		return 0, errf("INVALID_TYPE", "field %q must be a JSON integer", key)
	}
	iv, ok := parseStrictInt(n.String())
	if !ok {
		return 0, errf("INVALID_TYPE", "field %q must be a strict integer literal", key)
	}
	return iv, nil
}

// optBool accepts an optional strict JSON boolean; any other present value is rejected.
func (r request) optBool(key string, def bool) (bool, *apiError) {
	v, ok := r[key]
	if !ok {
		return def, nil
	}
	b, ok := v.(bool)
	if !ok {
		return false, errf("INVALID_TYPE", "field %q must be a boolean", key)
	}
	return b, nil
}

// ---------------------------------------------------------------------------
// Arithmetic guards
// ---------------------------------------------------------------------------

const maxInt64 = int64(^uint64(0) >> 1)

func mulNonNeg(a, b int64) (int64, bool) {
	if a < 0 || b < 0 {
		return 0, false
	}
	if a == 0 || b == 0 {
		return 0, true
	}
	if a > maxInt64/b {
		return 0, false
	}
	return a * b, true
}

const minInt64 = -maxInt64 - 1

func addSigned(a, b int64) (int64, bool) {
	if b > 0 && a > maxInt64-b {
		return 0, false
	}
	if b < 0 && a < minInt64-b {
		return 0, false
	}
	return a + b, true
}

func addNonNeg(a, b int64) (int64, bool) {
	if a < 0 || b < 0 {
		return 0, false
	}
	if a > maxInt64-b {
		return 0, false
	}
	return a + b, true
}

// ---------------------------------------------------------------------------
// Domain types
// ---------------------------------------------------------------------------

type Supplier struct {
	SupplierID string `json:"supplier_id"`
	Name       string `json:"name"`
}

type DC struct {
	DCID   string `json:"dc_id"`
	Name   string `json:"name"`
	Region string `json:"region"`
}

type Store struct {
	StoreID     string `json:"store_id"`
	Name        string `json:"name"`
	Tier        string `json:"tier"`
	CreditLimit int64  `json:"credit_limit"`
}

type SKU struct {
	SKUID          string `json:"sku_id"`
	Name           string `json:"name"`
	SupplierID     string `json:"supplier_id"`
	UnitsPerCase   int64  `json:"units_per_case"`
	CasesPerPallet int64  `json:"cases_per_pallet"`
}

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
	POID                   string          `json:"po_id"`
	StoreID                string          `json:"store_id"`
	DCID                   string          `json:"dc_id"`
	Status                 string          `json:"status"`
	TotalCost              int64           `json:"total_cost"`
	Lines                  []POLine        `json:"lines"`
	Children               []string        `json:"children,omitempty"`
	ExpiresAt              string          `json:"-"`
	StagedPOID             string          `json:"-"`
	RemainingBackorderEach *int64          `json:"-"`
	ShipmentID             string          `json:"-"`
	UnitPrice              int64           `json:"-"`
	ParentPOID             string          `json:"-"`
	LotAllocations         []lotAllocation `json:"-"`
	CreditEntries          []creditEntry   `json:"-"`
	LineSuppliers          map[string]string `json:"-"`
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

type conversionResult struct {
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
	Unit         string `json:"unit"`
}

type stockMovementResult struct {
	MovementID   string `json:"movement_id"`
	FromBucket   string `json:"from_bucket"`
	ToBucket     string `json:"to_bucket"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
}

type balanceResult struct {
	Bucket       string `json:"bucket"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
}

type ledgerExport struct {
	Movements []Movement `json:"movements"`
}

type receiveResult struct {
	GRNID             string `json:"grn_id"`
	SPOID             string `json:"spo_id"`
	DCID              string `json:"dc_id"`
	SKUID             string `json:"sku_id"`
	ReceivedEach      int64  `json:"received_each"`
	TotalReceivedEach int64  `json:"total_received_each"`
	Status            string `json:"status"`
}

type dispatchResult struct {
	EventID             string `json:"event_id"`
	IdempotencyKey      string `json:"idempotency_key"`
	POID                string `json:"po_id"`
	ShipmentID          string `json:"shipment_id"`
	DCID                string `json:"dc_id"`
	Status              string `json:"status"`
	TotalDispatchedEach int64  `json:"total_dispatched_each"`
}

type driftResult struct {
	Bucket           string `json:"bucket"`
	SKUID            string `json:"sku_id"`
	MaterializedEach int64  `json:"materialized_each"`
}

type reconcileResult struct {
	DCID                  string `json:"dc_id"`
	SKUID                 string `json:"sku_id"`
	DriftDetected         bool   `json:"drift_detected"`
	Frozen                bool   `json:"frozen"`
	AvailableMaterialized int64  `json:"available_materialized"`
	AvailableReplayed     int64  `json:"available_replayed"`
	ReservedMaterialized  int64  `json:"reserved_materialized"`
	ReservedReplayed      int64  `json:"reserved_replayed"`
}

type rebuildResult struct {
	DCID          string `json:"dc_id"`
	SKUID         string `json:"sku_id"`
	Frozen        bool   `json:"frozen"`
	AvailableEach int64  `json:"available_each"`
	ReservedEach  int64  `json:"reserved_each"`
}

type affinityResult struct {
	StoreID    string   `json:"store_id"`
	DCPriority []string `json:"dc_priority"`
}

type DCTransfer struct {
	TransferID   string `json:"transfer_id"`
	FromDCID     string `json:"from_dc_id"`
	ToDCID       string `json:"to_dc_id"`
	SKUID        string `json:"sku_id"`
	QuantityEach int64  `json:"quantity_each"`
	Status       string `json:"status"`
}

type fairShareAllocationEntry struct {
	StoreID       string `json:"store_id"`
	Tier          string `json:"tier"`
	RequestedEach int64  `json:"requested_each"`
	AllocatedEach int64  `json:"allocated_each"`
}

type fairShareAllocationResult struct {
	AllocationID       string                     `json:"allocation_id"`
	DCID               string                     `json:"dc_id"`
	SKUID              string                     `json:"sku_id"`
	TotalAllocatedEach int64                      `json:"total_allocated_each"`
	Allocations        []fairShareAllocationEntry `json:"allocations"`
}

// ---------------------------------------------------------------------------
// Buckets
// ---------------------------------------------------------------------------

const (
	bucketExternalVendor   = "EXTERNAL_VENDOR"
	bucketOutbound         = "OUTBOUND_CONSUMED"
	bucketInTransit        = "IN_TRANSIT"
	bucketInTransitInterDC = "IN_TRANSIT_INTER_DC"
)

func dcAvailableBucket(dcID string) string { return "DC:" + dcID + ":AVAILABLE" }
func dcReservedBucket(dcID string) string  { return "DC:" + dcID + ":RESERVED" }

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

type State struct {
	suppliers map[string]*Supplier
	dcs       map[string]*DC
	stores    map[string]*Store
	skus      map[string]*SKU

	creditUsed           map[string]int64
	supplierCreditLimits map[string]int64

	movements   []Movement
	balances    map[string]int64
	movementIDs map[string]bool

	pos    map[string]*PurchaseOrder
	spos   map[string]*SupplierPO
	grnIDs map[string]bool

	dispatchByEvent map[string][]byte
	dispatchByKey   map[string][]byte

	receiptByEvent map[string][]byte
	receiptByKey   map[string][]byte
	receiptIDs     map[string]bool
	rmas           map[string]*RMA

	frozen        map[string]bool
	storeAffinity map[string][]string

	transfers     map[string]*DCTransfer
	allocationIDs map[string]bool
	allocations   map[string]*fairShareAllocation

	clockNow string
	clockSet bool

	lots map[string]*Lot

	vendorPacks    map[string]*VendorPack
	orderMultiples map[string]int64
	supplierMOQs   map[string]map[string]int64

	crossDockSeq map[string]int64

	vmiConfigs       map[string]*VMIConfig
	storeConsumption map[string]int64

	outboxEvents   []outboxEvent
	outboxLastSeq  int64
	outboxAckedSeq int64
}

func newState() *State {
	return &State{
		suppliers:       map[string]*Supplier{},
		dcs:             map[string]*DC{},
		stores:          map[string]*Store{},
		skus:            map[string]*SKU{},
		creditUsed:           map[string]int64{},
		supplierCreditLimits: map[string]int64{},
		movements:       []Movement{},
		balances:        map[string]int64{},
		movementIDs:     map[string]bool{},
		pos:             map[string]*PurchaseOrder{},
		spos:            map[string]*SupplierPO{},
		grnIDs:          map[string]bool{},
		dispatchByEvent: map[string][]byte{},
		dispatchByKey:   map[string][]byte{},
		receiptByEvent:  map[string][]byte{},
		receiptByKey:    map[string][]byte{},
		receiptIDs:      map[string]bool{},
		rmas:            map[string]*RMA{},
		frozen:          map[string]bool{},
		storeAffinity:   map[string][]string{},
		transfers:       map[string]*DCTransfer{},
		allocationIDs:   map[string]bool{},
		allocations:     map[string]*fairShareAllocation{},
		lots:            map[string]*Lot{},
		vendorPacks:     map[string]*VendorPack{},
		orderMultiples:  map[string]int64{},
		supplierMOQs:    map[string]map[string]int64{},
		crossDockSeq:    map[string]int64{},

		vmiConfigs:       map[string]*VMIConfig{},
		storeConsumption: map[string]int64{},

		outboxEvents: []outboxEvent{},
	}
}

func balKey(bucket, skuID string) string { return bucket + "\x1f" + skuID }

func freezeKey(dcID, skuID string) string { return dcID + "\x1f" + skuID }

func (s *State) isFrozen(dcID, skuID string) bool { return s.frozen[freezeKey(dcID, skuID)] }

func (s *State) balance(bucket, skuID string) int64 {
	return s.balances[balKey(bucket, skuID)]
}

// replayedBalance recomputes a bucket/SKU total from the append-only ledger.
func (s *State) replayedBalance(bucket, skuID string) int64 {
	var net int64
	for _, m := range s.movements {
		if m.SKUID != skuID {
			continue
		}
		if m.ToBucket == bucket {
			net += m.QuantityEach
		}
		if m.FromBucket == bucket {
			net -= m.QuantityEach
		}
	}
	return net
}

func (s *State) applyMovement(m Movement) {
	s.movements = append(s.movements, m)
	s.movementIDs[m.MovementID] = true
	s.balances[balKey(m.FromBucket, m.SKUID)] -= m.QuantityEach
	s.balances[balKey(m.ToBucket, m.SKUID)] += m.QuantityEach
}

func (s *State) genMovementID(prefix string) string {
	base := "AUTO:" + prefix
	id := base
	for i := 1; s.movementIDs[id]; i++ {
		id = base + ":" + strconv.Itoa(i)
	}
	return id
}

func validUnit(u string) bool {
	return u == "EACH" || u == "CASE" || u == "PALLET"
}

func convertToEachWithPack(unitsPerCase, casesPerPallet, qty int64, unit string) (int64, bool) {
	switch unit {
	case "EACH":
		return qty, true
	case "CASE":
		return mulNonNeg(qty, unitsPerCase)
	case "PALLET":
		v, ok := mulNonNeg(qty, casesPerPallet)
		if !ok {
			return 0, false
		}
		return mulNonNeg(v, unitsPerCase)
	}
	return 0, false
}

func convertToEach(sku *SKU, qty int64, unit string) (int64, bool) {
	return convertToEachWithPack(sku.UnitsPerCase, sku.CasesPerPallet, qty, unit)
}

func validTier(t string) bool {
	return t == "FLAGSHIP" || t == "STANDARD" || t == "OUTLET"
}

// ---------------------------------------------------------------------------
// Line processing
// ---------------------------------------------------------------------------

func (s *State) handleLine(line []byte) []byte {
	req, aerr := parseRequest(line)
	if aerr != nil {
		return failBytes(aerr)
	}
	opv, ok := req["op"]
	if !ok {
		return failBytes(errf("MISSING_FIELD", "missing required field \"op\""))
	}
	op, ok := opv.(string)
	if !ok {
		return failBytes(errf("INVALID_TYPE", "field \"op\" must be a string"))
	}
	data, aerr := s.handleOp(op, req)
	if aerr != nil {
		return failBytes(aerr)
	}
	if raw, ok := data.(rawJSON); ok {
		return []byte(raw)
	}
	return okBytes(data)
}

func (s *State) handleOp(op string, r request) (any, *apiError) {
	if mutatingOps[op] {
		a, aerr := parseActor(r)
		if aerr != nil {
			return nil, aerr
		}
		if aerr := s.authorizeOp(op, a, r); aerr != nil {
			return nil, aerr
		}
	}
	switch op {
	case "register_supplier":
		return s.opRegisterSupplier(r)
	case "register_dc":
		return s.opRegisterDC(r)
	case "register_store":
		return s.opRegisterStore(r)
	case "register_sku":
		return s.opRegisterSKU(r)
	case "convert_uom":
		return s.opConvertUOM(r)
	case "get_entity":
		return s.opGetEntity(r)
	case "stock_in":
		return s.opStockIn(r)
	case "stock_out":
		return s.opStockOut(r)
	case "get_balance":
		return s.opGetBalance(r)
	case "export_ledger":
		return s.opExportLedger(r)
	case "submit_po":
		return s.opSubmitPO(r)
	case "get_po":
		return s.opGetPO(r)
	case "create_supplier_po":
		return s.opCreateSupplierPO(r)
	case "acknowledge_supplier_po":
		return s.opAcknowledgeSupplierPO(r)
	case "receive_supplier_goods":
		return s.opReceiveSupplierGoods(r)
	case "ingest_wms_dispatch":
		return s.opIngestWMSDispatch(r)
	case "ingest_store_receipt":
		return s.opIngestStoreReceipt(r)
	case "record_store_discrepancy_receipt":
		return s.opRecordStoreDiscrepancyReceipt(r)
	case "create_rma":
		return s.opCreateRMA(r)
	case "dispose_rma":
		return s.opDisposeRMA(r)
	case "inject_balance_drift":
		return s.opInjectBalanceDrift(r)
	case "reconcile_sku":
		return s.opReconcileSKU(r)
	case "rebuild_projection":
		return s.opRebuildProjection(r)
	case "set_store_dc_affinity":
		return s.opSetStoreDCAffinity(r)
	case "initiate_dc_transfer":
		return s.opInitiateDCTransfer(r)
	case "complete_dc_transfer":
		return s.opCompleteDCTransfer(r)
	case "get_transfer":
		return s.opGetTransfer(r)
	case "allocate_fair_share":
		return s.opAllocateFairShare(r)
	case "receive_lot":
		return s.opReceiveLot(r)
	case "reserve_fefo_po":
		return s.opReserveFEFOPO(r)
	case "quarantine_expired_lots":
		return s.opQuarantineExpiredLots(r)
	case "get_atp":
		return s.opGetATP(r)
	case "register_vendor_pack":
		return s.opRegisterVendorPack(r)
	case "set_sku_order_rules":
		return s.opSetSKUOrderRules(r)
	case "receive_cross_dock":
		return s.opReceiveCrossDock(r)
	case "get_cross_dock_atp":
		return s.opGetCrossDockATP(r)
	case "cancel_po":
		return s.opCancelPO(r)
	case "amend_po":
		return s.opAmendPO(r)
	case "release_allocation":
		return s.opReleaseAllocation(r)
	case "set_clock":
		return s.opSetClock(r)
	case "get_clock":
		return s.opGetClock(r)
	case "advance_clock":
		return s.opAdvanceClock(r)
	case "set_vmi_config":
		return s.opSetVMIConfig(r)
	case "report_store_consumption":
		return s.opReportStoreConsumption(r)
	case "vmi_replenish":
		return s.opVMIReplenish(r)
	case "set_supplier_credit":
		return s.opSetSupplierCredit(r)
	case "get_supplier_credit":
		return s.opGetSupplierCredit(r)
	case "get_outbox":
		return s.opGetOutbox(r)
	case "ack_outbox":
		return s.opAckOutbox(r)
	case "get_settlement":
		return s.opGetSettlement(r)
	default:
		return nil, errf("UNKNOWN_OPERATION", "unknown operation %q", op)
	}
}

// ---------------------------------------------------------------------------
// Part 1: master data
// ---------------------------------------------------------------------------

func (s *State) opRegisterSupplier(r request) (any, *apiError) {
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	name, aerr := r.reqNonEmpty("name")
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.suppliers[supplierID]; exists {
		return nil, errf("DUPLICATE_ID", "supplier %q is already registered", supplierID)
	}
	sup := &Supplier{SupplierID: supplierID, Name: name}
	s.suppliers[supplierID] = sup
	return sup, nil
}

func (s *State) opRegisterDC(r request) (any, *apiError) {
	dcID, aerr := r.reqNonEmpty("dc_id")
	if aerr != nil {
		return nil, aerr
	}
	name, aerr := r.reqNonEmpty("name")
	if aerr != nil {
		return nil, aerr
	}
	region, aerr := r.reqNonEmpty("region")
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.dcs[dcID]; exists {
		return nil, errf("DUPLICATE_ID", "dc %q is already registered", dcID)
	}
	dc := &DC{DCID: dcID, Name: name, Region: region}
	s.dcs[dcID] = dc
	return dc, nil
}

func (s *State) opRegisterStore(r request) (any, *apiError) {
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	name, aerr := r.reqNonEmpty("name")
	if aerr != nil {
		return nil, aerr
	}
	tier, aerr := r.reqString("tier")
	if aerr != nil {
		return nil, aerr
	}
	if !validTier(tier) {
		return nil, errf("VALIDATION_ERROR", "invalid tier %q", tier)
	}
	creditLimit, aerr := r.reqInt("credit_limit")
	if aerr != nil {
		return nil, aerr
	}
	if creditLimit < 0 {
		return nil, errf("VALIDATION_ERROR", "credit_limit must be >= 0")
	}
	if _, exists := s.stores[storeID]; exists {
		return nil, errf("DUPLICATE_ID", "store %q is already registered", storeID)
	}
	st := &Store{StoreID: storeID, Name: name, Tier: tier, CreditLimit: creditLimit}
	s.stores[storeID] = st
	return st, nil
}

func (s *State) opRegisterSKU(r request) (any, *apiError) {
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	name, aerr := r.reqNonEmpty("name")
	if aerr != nil {
		return nil, aerr
	}
	supplierID, aerr := r.reqNonEmpty("supplier_id")
	if aerr != nil {
		return nil, aerr
	}
	unitsPerCase, aerr := r.reqInt("units_per_case")
	if aerr != nil {
		return nil, aerr
	}
	if unitsPerCase <= 0 {
		return nil, errf("VALIDATION_ERROR", "units_per_case must be > 0")
	}
	casesPerPallet, aerr := r.reqInt("cases_per_pallet")
	if aerr != nil {
		return nil, aerr
	}
	if casesPerPallet <= 0 {
		return nil, errf("VALIDATION_ERROR", "cases_per_pallet must be > 0")
	}
	if _, exists := s.skus[skuID]; exists {
		return nil, errf("DUPLICATE_ID", "sku %q is already registered", skuID)
	}
	if _, exists := s.suppliers[supplierID]; !exists {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	sku := &SKU{
		SKUID:          skuID,
		Name:           name,
		SupplierID:     supplierID,
		UnitsPerCase:   unitsPerCase,
		CasesPerPallet: casesPerPallet,
	}
	s.skus[skuID] = sku
	return sku, nil
}

func (s *State) opConvertUOM(r request) (any, *apiError) {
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
	qtyEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	return conversionResult{SKUID: skuID, QuantityEach: qtyEach, Unit: "EACH"}, nil
}

func (s *State) opGetEntity(r request) (any, *apiError) {
	entityType, aerr := r.reqString("entity_type")
	if aerr != nil {
		return nil, aerr
	}
	id, aerr := r.reqNonEmpty("id")
	if aerr != nil {
		return nil, aerr
	}
	switch entityType {
	case "supplier":
		sup, ok := s.suppliers[id]
		if !ok {
			return nil, errf("NOT_FOUND", "supplier %q is not registered", id)
		}
		return sup, nil
	case "dc":
		dc, ok := s.dcs[id]
		if !ok {
			return nil, errf("NOT_FOUND", "dc %q is not registered", id)
		}
		return dc, nil
	case "store":
		st, ok := s.stores[id]
		if !ok {
			return nil, errf("NOT_FOUND", "store %q is not registered", id)
		}
		return st, nil
	case "sku":
		sku, ok := s.skus[id]
		if !ok {
			return nil, errf("NOT_FOUND", "sku %q is not registered", id)
		}
		return sku, nil
	default:
		return nil, errf("VALIDATION_ERROR", "invalid entity_type %q", entityType)
	}
}

// ---------------------------------------------------------------------------
// Part 2: stock ledger
// ---------------------------------------------------------------------------

func (s *State) validateMovementRequest(r request) (movementID, dcID, skuID string, qtyEach int64, aerr *apiError) {
	movementID, aerr = r.reqNonEmpty("movement_id")
	if aerr != nil {
		return
	}
	dcID, aerr = r.reqNonEmpty("dc_id")
	if aerr != nil {
		return
	}
	skuID, aerr = r.reqNonEmpty("sku_id")
	if aerr != nil {
		return
	}
	qty, e := r.reqInt("quantity")
	if e != nil {
		aerr = e
		return
	}
	if qty <= 0 {
		aerr = errf("VALIDATION_ERROR", "quantity must be > 0")
		return
	}
	unit, e := r.reqString("unit")
	if e != nil {
		aerr = e
		return
	}
	if !validUnit(unit) {
		aerr = errf("VALIDATION_ERROR", "invalid unit %q", unit)
		return
	}
	if _, ok := s.dcs[dcID]; !ok {
		aerr = errf("NOT_FOUND", "dc %q is not registered", dcID)
		return
	}
	sku, ok := s.skus[skuID]
	if !ok {
		aerr = errf("NOT_FOUND", "sku %q is not registered", skuID)
		return
	}
	if s.movementIDs[movementID] {
		aerr = errf("DUPLICATE_ID", "movement_id %q has already been used", movementID)
		return
	}
	v, ok := convertToEach(sku, qty, unit)
	if !ok {
		aerr = errf("VALIDATION_ERROR", "quantity conversion overflow")
		return
	}
	qtyEach = v
	return
}

func (s *State) opStockIn(r request) (any, *apiError) {
	movementID, dcID, skuID, qtyEach, aerr := s.validateMovementRequest(r)
	if aerr != nil {
		return nil, aerr
	}
	from := bucketExternalVendor
	to := dcAvailableBucket(dcID)
	s.applyMovement(Movement{
		MovementID:   movementID,
		FromBucket:   from,
		ToBucket:     to,
		SKUID:        skuID,
		QuantityEach: qtyEach,
	})
	return stockMovementResult{
		MovementID:   movementID,
		FromBucket:   from,
		ToBucket:     to,
		SKUID:        skuID,
		QuantityEach: qtyEach,
	}, nil
}

func (s *State) opStockOut(r request) (any, *apiError) {
	movementID, dcID, skuID, qtyEach, aerr := s.validateMovementRequest(r)
	if aerr != nil {
		return nil, aerr
	}
	from := dcAvailableBucket(dcID)
	if s.balance(from, skuID) < qtyEach {
		return nil, errf("INSUFFICIENT_STOCK", "insufficient available stock in %q for sku %q", from, skuID)
	}
	to := bucketOutbound
	s.applyMovement(Movement{
		MovementID:   movementID,
		FromBucket:   from,
		ToBucket:     to,
		SKUID:        skuID,
		QuantityEach: qtyEach,
	})
	return stockMovementResult{
		MovementID:   movementID,
		FromBucket:   from,
		ToBucket:     to,
		SKUID:        skuID,
		QuantityEach: qtyEach,
	}, nil
}

func (s *State) opGetBalance(r request) (any, *apiError) {
	bucket, aerr := r.reqNonEmpty("bucket")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	if _, ok := s.skus[skuID]; !ok {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	return balanceResult{
		Bucket:       bucket,
		SKUID:        skuID,
		QuantityEach: s.balance(bucket, skuID),
	}, nil
}

func (s *State) opExportLedger(r request) (any, *apiError) {
	movements := make([]Movement, len(s.movements))
	copy(movements, s.movements)
	return ledgerExport{Movements: movements}, nil
}

// ---------------------------------------------------------------------------
// Part 1 (task 02): ledger reconciliation & drift handling
// ---------------------------------------------------------------------------

func (s *State) opInjectBalanceDrift(r request) (any, *apiError) {
	bucket, aerr := r.reqNonEmpty("bucket")
	if aerr != nil {
		return nil, aerr
	}
	skuID, aerr := r.reqNonEmpty("sku_id")
	if aerr != nil {
		return nil, aerr
	}
	delta, aerr := r.reqInt("delta_each")
	if aerr != nil {
		return nil, aerr
	}
	if delta == 0 {
		return nil, errf("VALIDATION_ERROR", "delta_each must be non-zero")
	}
	if _, exists := s.skus[skuID]; !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	key := balKey(bucket, skuID)
	newBal, ok := addSigned(s.balances[key], delta)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "materialized balance overflow")
	}
	s.balances[key] = newBal
	return driftResult{Bucket: bucket, SKUID: skuID, MaterializedEach: newBal}, nil
}

func (s *State) opReconcileSKU(r request) (any, *apiError) {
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

	availBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)

	availMat := s.balance(availBucket, skuID)
	availRep := s.replayedBalance(availBucket, skuID)
	reservedMat := s.balance(reservedBucket, skuID)
	reservedRep := s.replayedBalance(reservedBucket, skuID)

	drift := availMat != availRep || reservedMat != reservedRep
	if drift {
		s.frozen[freezeKey(dcID, skuID)] = true
	}

	return reconcileResult{
		DCID:                  dcID,
		SKUID:                 skuID,
		DriftDetected:         drift,
		Frozen:                s.isFrozen(dcID, skuID),
		AvailableMaterialized: availMat,
		AvailableReplayed:     availRep,
		ReservedMaterialized:  reservedMat,
		ReservedReplayed:      reservedRep,
	}, nil
}

func (s *State) opRebuildProjection(r request) (any, *apiError) {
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

	availBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)

	avail := s.replayedBalance(availBucket, skuID)
	reserved := s.replayedBalance(reservedBucket, skuID)
	s.balances[balKey(availBucket, skuID)] = avail
	s.balances[balKey(reservedBucket, skuID)] = reserved
	delete(s.frozen, freezeKey(dcID, skuID))

	return rebuildResult{
		DCID:          dcID,
		SKUID:         skuID,
		Frozen:        false,
		AvailableEach: avail,
		ReservedEach:  reserved,
	}, nil
}

// ---------------------------------------------------------------------------
// Part 2 (task 02): store-to-DC affinity routing
// ---------------------------------------------------------------------------

func (s *State) opSetStoreDCAffinity(r request) (any, *apiError) {
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	raw, ok := r["dc_priority"]
	if !ok {
		return nil, errf("MISSING_FIELD", "missing required field \"dc_priority\"")
	}
	items, ok := raw.([]any)
	if !ok {
		return nil, errf("INVALID_TYPE", "field \"dc_priority\" must be an array")
	}
	if len(items) == 0 {
		return nil, errf("VALIDATION_ERROR", "field \"dc_priority\" must be a non-empty array")
	}
	seen := make(map[string]bool, len(items))
	list := make([]string, 0, len(items))
	for idx, item := range items {
		dcID, ok := item.(string)
		if !ok {
			return nil, errf("INVALID_TYPE", "dc_priority[%d] must be a string", idx)
		}
		if strings.TrimSpace(dcID) == "" {
			return nil, errf("VALIDATION_ERROR", "dc_priority[%d] must be a non-empty string", idx)
		}
		if seen[dcID] {
			return nil, errf("VALIDATION_ERROR", "dc_priority contains duplicate dc_id %q", dcID)
		}
		if _, exists := s.dcs[dcID]; !exists {
			return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
		}
		seen[dcID] = true
		list = append(list, dcID)
	}
	s.storeAffinity[storeID] = list
	return affinityResult{StoreID: storeID, DCPriority: list}, nil
}

// ---------------------------------------------------------------------------
// Part 3: store replenishment POs
// ---------------------------------------------------------------------------

func (s *State) opSubmitPO(r request) (any, *apiError) {
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	storeID, aerr := r.reqNonEmpty("store_id")
	if aerr != nil {
		return nil, aerr
	}
	unitPrice, aerr := r.reqInt("unit_price")
	if aerr != nil {
		return nil, aerr
	}
	if unitPrice < 0 {
		return nil, errf("VALIDATION_ERROR", "unit_price must be >= 0")
	}
	allowSplit, aerr := r.optBool("allow_split", false)
	if aerr != nil {
		return nil, aerr
	}
	expiresAt, aerr := s.parseTTLDays(r)
	if aerr != nil {
		return nil, aerr
	}

	dcID := ""
	dcProvided := false
	if v, present := r["dc_id"]; present && v != nil {
		sid, ok := v.(string)
		if !ok {
			return nil, errf("INVALID_TYPE", "field \"dc_id\" must be a string")
		}
		if strings.TrimSpace(sid) == "" {
			return nil, errf("VALIDATION_ERROR", "field \"dc_id\" must be a non-empty string")
		}
		dcID = sid
		dcProvided = true
	}

	if _, exists := s.pos[poID]; exists {
		return nil, errf("DUPLICATE_ID", "po_id %q already exists", poID)
	}
	if _, exists := s.stores[storeID]; !exists {
		return nil, errf("NOT_FOUND", "store %q is not registered", storeID)
	}
	if dcProvided {
		if _, exists := s.dcs[dcID]; !exists {
			return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
		}
	} else if _, ok := s.storeAffinity[storeID]; !ok {
		return nil, errf("AFFINITY_NOT_CONFIGURED", "store %q has no configured dc affinity", storeID)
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

	aggOrder := make([]string, 0, len(lineItems))
	agg := make(map[string]int64, len(lineItems))
	creditEntries := make([]creditEntry, 0, len(lineItems))
	creditEntryIdx := make(map[string]int, len(lineItems))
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
		qtyEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, qty, unit)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "lines[%d] quantity conversion overflow", idx)
		}
		if _, seen := agg[skuID]; !seen {
			aggOrder = append(aggOrder, skuID)
			agg[skuID] = 0
		}
		combined, ok := addNonNeg(agg[skuID], qtyEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "lines quantity overflow for sku %q", skuID)
		}
		agg[skuID] = combined

		// A line's supplier is its explicit supplier_id when provided,
		// otherwise the SKU's default registered supplier.
		lineSupplierID := sku.SupplierID
		if supProvided {
			lineSupplierID = supID
		}
		entryKey := skuID + "\x1f" + lineSupplierID
		ci, seen := creditEntryIdx[entryKey]
		if !seen {
			ci = len(creditEntries)
			creditEntryIdx[entryKey] = ci
			creditEntries = append(creditEntries, creditEntry{SKUID: skuID, SupplierID: lineSupplierID})
		}
		entryQty, ok := addNonNeg(creditEntries[ci].QuantityEach, qtyEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "lines quantity overflow for sku %q", skuID)
		}
		creditEntries[ci].QuantityEach = entryQty
	}

	var totalEach int64
	for _, skuID := range aggOrder {
		v, ok := addNonNeg(totalEach, agg[skuID])
		if !ok {
			return nil, errf("VALIDATION_ERROR", "order quantity overflow")
		}
		totalEach = v
	}

	for _, skuID := range aggOrder {
		mult := s.orderMultipleFor(skuID)
		if agg[skuID]%mult != 0 {
			return nil, errf("VALIDATION_ERROR",
				"order quantity %d for sku %q must be an exact multiple of order_multiple_each %d",
				agg[skuID], skuID, mult)
		}
	}

	totalCost, ok := mulNonNeg(totalEach, unitPrice)
	if !ok {
		return nil, errf("CREDIT_LIMIT_EXCEEDED", "total cost overflow")
	}

	requestedCostBySupplier := make(map[string]int64)
	for _, e := range creditEntries {
		amt, ok := mulNonNeg(e.QuantityEach, unitPrice)
		if !ok {
			return nil, errf("CREDIT_LIMIT_EXCEEDED", "total cost overflow")
		}
		combined, ok := addNonNeg(requestedCostBySupplier[e.SupplierID], amt)
		if !ok {
			return nil, errf("CREDIT_LIMIT_EXCEEDED", "total cost overflow")
		}
		requestedCostBySupplier[e.SupplierID] = combined
	}
	// Every touched supplier's headroom is checked before any bucket is charged.
	if aerr := s.checkCreditCharges(storeID, requestedCostBySupplier); aerr != nil {
		return nil, aerr
	}

	fullLines := make([]POLine, 0, len(aggOrder))
	for _, skuID := range aggOrder {
		fullLines = append(fullLines, POLine{SKUID: skuID, QuantityEach: agg[skuID]})
	}

	if allowSplit {
		return s.submitPOSplit(poID, storeID, dcID, dcProvided, aggOrder, agg, unitPrice, creditEntries, fullLines, expiresAt)
	}

	chosen := dcID
	if dcProvided {
		for _, skuID := range aggOrder {
			if s.isFrozen(chosen, skuID) {
				return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, chosen)
			}
		}
		availBucket := dcAvailableBucket(chosen)
		for _, skuID := range aggOrder {
			if s.balance(availBucket, skuID) < agg[skuID] {
				return nil, errf("INSUFFICIENT_STOCK", "insufficient available stock in %q for sku %q", availBucket, skuID)
			}
		}
	} else {
		found := ""
		for _, cand := range s.storeAffinity[storeID] {
			frozen := false
			for _, skuID := range aggOrder {
				if s.isFrozen(cand, skuID) {
					frozen = true
					break
				}
			}
			if frozen {
				continue
			}
			availBucket := dcAvailableBucket(cand)
			okStock := true
			for _, skuID := range aggOrder {
				if s.balance(availBucket, skuID) < agg[skuID] {
					okStock = false
					break
				}
			}
			if okStock {
				found = cand
				break
			}
		}
		if found == "" {
			return nil, errf("NO_ELIGIBLE_DC", "no eligible dc in affinity list for store %q", storeID)
		}
		chosen = found
	}

	// All checks passed: apply mutations atomically.
	s.reserveLines(poID, chosen, fullLines)
	for supplierID, cost := range requestedCostBySupplier {
		s.chargeCredit(storeID, supplierID, cost)
	}

	po := &PurchaseOrder{
		POID:          poID,
		StoreID:       storeID,
		DCID:          chosen,
		Status:        "RESERVED",
		TotalCost:     totalCost,
		Lines:         fullLines,
		UnitPrice:     unitPrice,
		ExpiresAt:     expiresAt,
		CreditEntries: creditEntries,
		LineSuppliers: lineSuppliersFromCreditEntries(creditEntries),
	}
	s.pos[poID] = po
	s.appendEvent(eventPOReserved, poID, optStrPtr(storeID), optStrPtr(chosen), singleSKUPtr(fullLines), totalEach, totalCost)
	return po, nil
}

func (s *State) reserveLines(movementPrefix, dcID string, lines []POLine) {
	availBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	for _, line := range lines {
		mid := s.genMovementID("PO:" + movementPrefix)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   availBucket,
			ToBucket:     reservedBucket,
			SKUID:        line.SKUID,
			QuantityEach: line.QuantityEach,
		})
	}
}

func (s *State) submitPOSplit(poID, storeID, dcID string, dcProvided bool, aggOrder []string, agg map[string]int64, unitPrice int64, creditEntries []creditEntry, fullLines []POLine, expiresAt string) (any, *apiError) {
	chosen := dcID
	if dcProvided {
		for _, skuID := range aggOrder {
			if s.isFrozen(chosen, skuID) {
				return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, chosen)
			}
		}
	} else {
		best := ""
		haveBest := false
		var bestImm int64
		for _, cand := range s.storeAffinity[storeID] {
			frozen := false
			for _, skuID := range aggOrder {
				if s.isFrozen(cand, skuID) {
					frozen = true
					break
				}
			}
			if frozen {
				continue
			}
			availBucket := dcAvailableBucket(cand)
			var immTotal int64
			for _, skuID := range aggOrder {
				avail := s.balance(availBucket, skuID)
				if avail < 0 {
					avail = 0
				}
				if avail > agg[skuID] {
					avail = agg[skuID]
				}
				avail = floorToMultiple(avail, s.orderMultipleFor(skuID))
				immTotal += avail
			}
			if !haveBest || immTotal > bestImm {
				haveBest = true
				bestImm = immTotal
				best = cand
			}
		}
		if !haveBest {
			return nil, errf("NO_ELIGIBLE_DC", "no eligible dc in affinity list for store %q", storeID)
		}
		chosen = best
	}

	availBucket := dcAvailableBucket(chosen)
	immLines := make([]POLine, 0, len(aggOrder))
	backLines := make([]POLine, 0, len(aggOrder))
	immBySKU := make(map[string]int64, len(aggOrder))
	var immEach, backEach int64
	for _, skuID := range aggOrder {
		req := agg[skuID]
		avail := s.balance(availBucket, skuID)
		if avail < 0 {
			avail = 0
		}
		if avail > req {
			avail = req
		}
		imm := floorToMultiple(avail, s.orderMultipleFor(skuID))
		short := req - imm
		immBySKU[skuID] = imm
		if imm > 0 {
			immLines = append(immLines, POLine{SKUID: skuID, QuantityEach: imm})
			immEach += imm
		}
		if short > 0 {
			backLines = append(backLines, POLine{SKUID: skuID, QuantityEach: short})
			backEach += short
		}
	}

	// Split the requested per-supplier quantities into the immediately
	// reserved portion (charged now) and the backordered portion.
	immCredit := make([]creditEntry, 0, len(creditEntries))
	backCredit := make([]creditEntry, 0, len(creditEntries))
	immRemaining := make(map[string]int64, len(aggOrder))
	for skuID, q := range immBySKU {
		immRemaining[skuID] = q
	}
	for _, e := range creditEntries {
		take := e.QuantityEach
		if avail := immRemaining[e.SKUID]; avail < take {
			take = avail
		}
		if take < 0 {
			take = 0
		}
		if take > 0 {
			immCredit = append(immCredit, creditEntry{SKUID: e.SKUID, SupplierID: e.SupplierID, QuantityEach: take})
			immRemaining[e.SKUID] -= take
		}
		if rest := e.QuantityEach - take; rest > 0 {
			backCredit = append(backCredit, creditEntry{SKUID: e.SKUID, SupplierID: e.SupplierID, QuantityEach: rest})
		}
	}

	// Full availability: single RESERVED PO covering everything.
	if backEach == 0 {
		fullCost, ok := mulNonNeg(immEach, unitPrice)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "cost overflow")
		}
		fullCostBySupplier := make(map[string]int64)
		for _, e := range creditEntries {
			amt, ok := mulNonNeg(e.QuantityEach, unitPrice)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "cost overflow")
			}
			combined, ok := addNonNeg(fullCostBySupplier[e.SupplierID], amt)
			if !ok {
				return nil, errf("VALIDATION_ERROR", "cost overflow")
			}
			fullCostBySupplier[e.SupplierID] = combined
		}
		s.reserveLines(poID, chosen, fullLines)
		for supplierID, amt := range fullCostBySupplier {
			s.chargeCredit(storeID, supplierID, amt)
		}
		po := &PurchaseOrder{
			POID:          poID,
			StoreID:       storeID,
			DCID:          chosen,
			Status:        "RESERVED",
			TotalCost:     fullCost,
			Lines:         fullLines,
			UnitPrice:     unitPrice,
			ExpiresAt:     expiresAt,
			CreditEntries: creditEntries,
			LineSuppliers: lineSuppliersFromCreditEntries(creditEntries),
		}
		s.pos[poID] = po
		s.appendEvent(eventPOReserved, poID, optStrPtr(storeID), optStrPtr(chosen), singleSKUPtr(fullLines), immEach, fullCost)
		return po, nil
	}

	// Zero availability: everything is backordered.
	if immEach == 0 {
		po := &PurchaseOrder{
			POID:          poID,
			StoreID:       storeID,
			DCID:          chosen,
			Status:        "BACKORDERED",
			TotalCost:     0,
			Lines:         fullLines,
			UnitPrice:     unitPrice,
			LineSuppliers: lineSuppliersFromCreditEntries(creditEntries),
		}
		s.pos[poID] = po
		s.appendEvent(eventPOReserved, poID, optStrPtr(storeID), optStrPtr(chosen), singleSKUPtr(fullLines), 0, 0)
		return po, nil
	}

	immCost, ok := mulNonNeg(immEach, unitPrice)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "immediate cost overflow")
	}
	backCost, ok := mulNonNeg(backEach, unitPrice)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "backorder cost overflow")
	}

	childA := poID + "-A"
	childB := poID + "-B"
	if _, exists := s.pos[childA]; exists {
		return nil, errf("DUPLICATE_ID", "po_id %q already exists", childA)
	}
	if _, exists := s.pos[childB]; exists {
		return nil, errf("DUPLICATE_ID", "po_id %q already exists", childB)
	}

	immCostBySupplier := make(map[string]int64)
	for _, e := range immCredit {
		amt, ok := mulNonNeg(e.QuantityEach, unitPrice)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "immediate cost overflow")
		}
		combined, ok := addNonNeg(immCostBySupplier[e.SupplierID], amt)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "immediate cost overflow")
		}
		immCostBySupplier[e.SupplierID] = combined
	}

	s.reserveLines(childA, chosen, immLines)
	for supplierID, amt := range immCostBySupplier {
		s.chargeCredit(storeID, supplierID, amt)
	}

	root := &PurchaseOrder{
		POID:          poID,
		StoreID:       storeID,
		DCID:          chosen,
		Status:        "SPLIT",
		TotalCost:     immCost,
		Lines:         fullLines,
		Children:      []string{childA, childB},
		UnitPrice:     unitPrice,
		LineSuppliers: lineSuppliersFromCreditEntries(creditEntries),
	}
	poA := &PurchaseOrder{
		POID:          childA,
		StoreID:       storeID,
		DCID:          chosen,
		Status:        "RESERVED",
		TotalCost:     immCost,
		Lines:         immLines,
		UnitPrice:     unitPrice,
		ExpiresAt:     expiresAt,
		ParentPOID:    poID,
		CreditEntries: immCredit,
		LineSuppliers: lineSuppliersFromCreditEntries(immCredit),
	}
	poB := &PurchaseOrder{
		POID:          childB,
		StoreID:       storeID,
		DCID:          chosen,
		Status:        "BACKORDERED",
		TotalCost:     backCost,
		Lines:         backLines,
		UnitPrice:     unitPrice,
		ParentPOID:    poID,
		LineSuppliers: lineSuppliersFromCreditEntries(backCredit),
	}
	s.pos[poID] = root
	s.pos[childA] = poA
	s.pos[childB] = poB
	s.appendEvent(eventPOReserved, childA, optStrPtr(storeID), optStrPtr(chosen), singleSKUPtr(immLines), immEach, immCost)
	return root, nil
}

func (s *State) opGetPO(r request) (any, *apiError) {
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	po, ok := s.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	return po, nil
}

// ---------------------------------------------------------------------------
// Part 4: inbound supplier receiving
// ---------------------------------------------------------------------------

func (s *State) opCreateSupplierPO(r request) (any, *apiError) {
	spoID, aerr := r.reqNonEmpty("spo_id")
	if aerr != nil {
		return nil, aerr
	}
	supplierID, aerr := r.reqNonEmpty("supplier_id")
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
	if _, exists := s.spos[spoID]; exists {
		return nil, errf("DUPLICATE_ID", "spo_id %q already exists", spoID)
	}
	if _, exists := s.suppliers[supplierID]; !exists {
		return nil, errf("NOT_FOUND", "supplier %q is not registered", supplierID)
	}
	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	unitsPerCase, casesPerPallet, aerr := s.resolvePackForSKU(sku, supplierID, true)
	if aerr != nil {
		return nil, aerr
	}
	orderedEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	if unitsPerCase <= 0 || orderedEach%unitsPerCase != 0 {
		return nil, errf("VALIDATION_ERROR",
			"ordered quantity %d must be an exact multiple of units_per_case %d for supplier %q",
			orderedEach, unitsPerCase, supplierID)
	}
	if moq := s.moqFor(skuID, supplierID); orderedEach < moq {
		return nil, errf("VALIDATION_ERROR",
			"ordered quantity %d is below the minimum order quantity %d for sku %q and supplier %q",
			orderedEach, moq, skuID, supplierID)
	}
	spo := &SupplierPO{
		SPOID:        spoID,
		SupplierID:   supplierID,
		DCID:         dcID,
		SKUID:        skuID,
		OrderedEach:  orderedEach,
		ReceivedEach: 0,
		Status:       "CREATED",
	}
	s.spos[spoID] = spo
	return spo, nil
}

func (s *State) opAcknowledgeSupplierPO(r request) (any, *apiError) {
	spoID, aerr := r.reqNonEmpty("spo_id")
	if aerr != nil {
		return nil, aerr
	}
	spo, ok := s.spos[spoID]
	if !ok {
		return nil, errf("NOT_FOUND", "spo %q does not exist", spoID)
	}
	if spo.Status != "CREATED" {
		return nil, errf("INVALID_STATUS", "spo %q has status %q, expected CREATED", spoID, spo.Status)
	}
	spo.Status = "ACKNOWLEDGED"
	return spo, nil
}

func (s *State) opReceiveSupplierGoods(r request) (any, *apiError) {
	grnID, aerr := r.reqNonEmpty("grn_id")
	if aerr != nil {
		return nil, aerr
	}
	spoID, aerr := r.reqNonEmpty("spo_id")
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
	if s.grnIDs[grnID] {
		return nil, errf("DUPLICATE_ID", "grn_id %q has already been used", grnID)
	}
	spo, ok := s.spos[spoID]
	if !ok {
		return nil, errf("NOT_FOUND", "spo %q does not exist", spoID)
	}
	if spo.Status != "ACKNOWLEDGED" && spo.Status != "PARTIALLY_RECEIVED" {
		return nil, errf("INVALID_STATUS", "spo %q has status %q and cannot be received against", spoID, spo.Status)
	}
	sku, exists := s.skus[spo.SKUID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", spo.SKUID)
	}
	unitsPerCase, casesPerPallet, aerr := s.resolvePackForSKU(sku, spo.SupplierID, true)
	if aerr != nil {
		return nil, aerr
	}
	qtyEach, ok := convertToEachWithPack(unitsPerCase, casesPerPallet, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	newReceived, ok := addNonNeg(spo.ReceivedEach, qtyEach)
	if !ok || newReceived > spo.OrderedEach {
		return nil, errf("OVER_RECEIPT", "receipt of %d would exceed ordered quantity %d (already received %d)",
			qtyEach, spo.OrderedEach, spo.ReceivedEach)
	}

	// Apply mutations.
	to := dcAvailableBucket(spo.DCID)
	mid := s.genMovementID("GRN:" + grnID)
	s.applyMovement(Movement{
		MovementID:   mid,
		FromBucket:   bucketExternalVendor,
		ToBucket:     to,
		SKUID:        spo.SKUID,
		QuantityEach: qtyEach,
	})
	s.grnIDs[grnID] = true
	spo.ReceivedEach = newReceived
	if spo.ReceivedEach == spo.OrderedEach {
		spo.Status = "RECEIVED"
	} else {
		spo.Status = "PARTIALLY_RECEIVED"
	}
	s.appendEvent(eventSPOReceived, spoID, nil, optStrPtr(spo.DCID), optStrPtr(spo.SKUID), qtyEach, 0)

	return receiveResult{
		GRNID:             grnID,
		SPOID:             spoID,
		DCID:              spo.DCID,
		SKUID:             spo.SKUID,
		ReceivedEach:      qtyEach,
		TotalReceivedEach: spo.ReceivedEach,
		Status:            spo.Status,
	}, nil
}

// ---------------------------------------------------------------------------
// Part 5: WMS dispatch ingestion
// ---------------------------------------------------------------------------

func (s *State) opIngestWMSDispatch(r request) (any, *apiError) {
	eventID, aerr := r.reqNonEmpty("event_id")
	if aerr != nil {
		return nil, aerr
	}
	idempotencyKey, aerr := r.reqNonEmpty("idempotency_key")
	if aerr != nil {
		return nil, aerr
	}
	poID, aerr := r.reqNonEmpty("po_id")
	if aerr != nil {
		return nil, aerr
	}
	shipmentID, aerr := r.reqNonEmpty("shipment_id")
	if aerr != nil {
		return nil, aerr
	}

	// Idempotency: replay exact original success response with no state effects.
	if raw, ok := s.dispatchByEvent[eventID]; ok {
		return rawJSON(raw), nil
	}
	if raw, ok := s.dispatchByKey[idempotencyKey]; ok {
		return rawJSON(raw), nil
	}

	po, ok := s.pos[poID]
	if !ok {
		return nil, errf("NOT_FOUND", "po %q does not exist", poID)
	}
	switch po.Status {
	case "RESERVED", "RECEIPT_PENDING_DISPATCH", "STAGED":
	default:
		return nil, errf("INVALID_STATUS",
			"po %q has status %q, expected RESERVED, RECEIPT_PENDING_DISPATCH or STAGED", poID, po.Status)
	}

	pendingReceipt := po.Status == "RECEIPT_PENDING_DISPATCH"
	staged := po.Status == "STAGED"
	if pendingReceipt && po.ShipmentID != shipmentID {
		return nil, errf("SHIPMENT_MISMATCH",
			"shipment %q does not match pending receipt shipment %q for po %q",
			shipmentID, po.ShipmentID, poID)
	}

	// Staged (cross-docked) POs ship straight out of outbound staging; every
	// other dispatchable PO ships out of the DC reserved bucket.
	reservedBucket := dcReservedBucket(po.DCID)
	bucketKind := "reserved"
	if staged {
		reservedBucket = dcOutboundStagingBucket(po.DCID)
		bucketKind = "staged"
	}
	for _, line := range po.Lines {
		if s.balance(reservedBucket, line.SKUID) < line.QuantityEach {
			return nil, errf("INSUFFICIENT_STOCK", "insufficient %s stock in %q for sku %q", bucketKind, reservedBucket, line.SKUID)
		}
	}

	var totalDispatched int64
	for _, line := range po.Lines {
		v, ok := addNonNeg(totalDispatched, line.QuantityEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "dispatch quantity overflow")
		}
		totalDispatched = v
	}

	storeBucket := storeOnHandBucket(po.StoreID)
	for _, line := range po.Lines {
		mid := s.genMovementID("WMS:" + eventID)
		s.applyMovement(Movement{
			MovementID:   mid,
			FromBucket:   reservedBucket,
			ToBucket:     bucketInTransit,
			SKUID:        line.SKUID,
			QuantityEach: line.QuantityEach,
		})
		if pendingReceipt {
			mid2 := s.genMovementID("WMS-DELIVER:" + eventID)
			s.applyMovement(Movement{
				MovementID:   mid2,
				FromBucket:   bucketInTransit,
				ToBucket:     storeBucket,
				SKUID:        line.SKUID,
				QuantityEach: line.QuantityEach,
			})
		}
	}
	po.ShipmentID = shipmentID

	status := "DISPATCHED"
	if pendingReceipt {
		po.Status = "DELIVERED"
		status = "DELIVERED"
	} else {
		po.Status = "DISPATCHED"
	}
	s.appendEvent(eventPODispatched, poID, optStrPtr(po.StoreID), optStrPtr(po.DCID), singleSKUPtr(po.Lines), totalDispatched, po.TotalCost)

	result := dispatchResult{
		EventID:             eventID,
		IdempotencyKey:      idempotencyKey,
		POID:                poID,
		ShipmentID:          shipmentID,
		DCID:                po.DCID,
		Status:              status,
		TotalDispatchedEach: totalDispatched,
	}
	raw := okBytes(result)
	s.dispatchByEvent[eventID] = raw
	s.dispatchByKey[idempotencyKey] = raw
	return rawJSON(raw), nil
}

// ---------------------------------------------------------------------------
// Task 03 / Part 1: inter-DC stock transfers
// ---------------------------------------------------------------------------

func (s *State) opInitiateDCTransfer(r request) (any, *apiError) {
	transferID, aerr := r.reqNonEmpty("transfer_id")
	if aerr != nil {
		return nil, aerr
	}
	fromDCID, aerr := r.reqNonEmpty("from_dc_id")
	if aerr != nil {
		return nil, aerr
	}
	toDCID, aerr := r.reqNonEmpty("to_dc_id")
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

	if _, exists := s.dcs[fromDCID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", fromDCID)
	}
	if _, exists := s.dcs[toDCID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", toDCID)
	}
	if fromDCID == toDCID {
		return nil, errf("VALIDATION_ERROR", "from_dc_id and to_dc_id must be distinct")
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if _, exists := s.transfers[transferID]; exists {
		return nil, errf("DUPLICATE_ID", "transfer_id %q already exists", transferID)
	}
	qtyEach, ok := convertToEach(sku, quantity, unit)
	if !ok {
		return nil, errf("VALIDATION_ERROR", "quantity conversion overflow")
	}
	if s.isFrozen(fromDCID, skuID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, fromDCID)
	}
	if s.isFrozen(toDCID, skuID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, toDCID)
	}

	fromBucket := dcAvailableBucket(fromDCID)
	if s.balance(fromBucket, skuID) < qtyEach {
		return nil, errf("INSUFFICIENT_STOCK", "insufficient available stock in %q for sku %q", fromBucket, skuID)
	}

	mid := s.genMovementID("XFER:" + transferID)
	s.applyMovement(Movement{
		MovementID:   mid,
		FromBucket:   fromBucket,
		ToBucket:     bucketInTransitInterDC,
		SKUID:        skuID,
		QuantityEach: qtyEach,
	})

	transfer := &DCTransfer{
		TransferID:   transferID,
		FromDCID:     fromDCID,
		ToDCID:       toDCID,
		SKUID:        skuID,
		QuantityEach: qtyEach,
		Status:       "IN_TRANSIT",
	}
	s.transfers[transferID] = transfer
	return transfer, nil
}

func (s *State) opCompleteDCTransfer(r request) (any, *apiError) {
	transferID, aerr := r.reqNonEmpty("transfer_id")
	if aerr != nil {
		return nil, aerr
	}
	transfer, exists := s.transfers[transferID]
	if !exists {
		return nil, errf("NOT_FOUND", "transfer %q does not exist", transferID)
	}
	if transfer.Status != "IN_TRANSIT" {
		return nil, errf("INVALID_STATUS", "transfer %q has status %q, expected IN_TRANSIT", transferID, transfer.Status)
	}
	if s.isFrozen(transfer.ToDCID, transfer.SKUID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", transfer.SKUID, transfer.ToDCID)
	}

	destBucket := dcAvailableBucket(transfer.ToDCID)
	mid := s.genMovementID("XFER-DONE:" + transferID)
	s.applyMovement(Movement{
		MovementID:   mid,
		FromBucket:   bucketInTransitInterDC,
		ToBucket:     destBucket,
		SKUID:        transfer.SKUID,
		QuantityEach: transfer.QuantityEach,
	})
	transfer.Status = "COMPLETED"
	return transfer, nil
}

func (s *State) opGetTransfer(r request) (any, *apiError) {
	transferID, aerr := r.reqNonEmpty("transfer_id")
	if aerr != nil {
		return nil, aerr
	}
	transfer, exists := s.transfers[transferID]
	if !exists {
		return nil, errf("NOT_FOUND", "transfer %q does not exist", transferID)
	}
	return transfer, nil
}

// ---------------------------------------------------------------------------
// Task 03 / Part 2: priority fair-share allocation
// ---------------------------------------------------------------------------

func tierWeight(tier string) int64 {
	switch tier {
	case "FLAGSHIP":
		return 3
	case "STANDARD":
		return 2
	case "OUTLET":
		return 1
	}
	return 0
}

// weightedShare computes floor(pool*weight/weightSum) without overflowing int64.
// weightSum must be > 0 and weight >= 0.
func weightedShare(pool, weight, weightSum int64) int64 {
	if pool <= 0 || weight <= 0 {
		return 0
	}
	return (pool/weightSum)*weight + ((pool%weightSum)*weight)/weightSum
}

type fairShareRequest struct {
	storeID   string
	tier      string
	weight    int64
	requested int64
}

func (s *State) opAllocateFairShare(r request) (any, *apiError) {
	allocationID, aerr := r.reqNonEmpty("allocation_id")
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

	if _, exists := s.dcs[dcID]; !exists {
		return nil, errf("NOT_FOUND", "dc %q is not registered", dcID)
	}
	sku, exists := s.skus[skuID]
	if !exists {
		return nil, errf("NOT_FOUND", "sku %q is not registered", skuID)
	}
	if s.allocationIDs[allocationID] {
		return nil, errf("DUPLICATE_ID", "allocation_id %q already exists", allocationID)
	}
	if s.isFrozen(dcID, skuID) {
		return nil, errf("SKU_FROZEN", "sku %q is frozen at dc %q", skuID, dcID)
	}

	expiresAt, aerr := s.parseTTLDays(r)
	if aerr != nil {
		return nil, aerr
	}

	raw, ok := r["requests"]
	if !ok {
		return nil, errf("MISSING_FIELD", "missing required field \"requests\"")
	}
	items, ok := raw.([]any)
	if !ok {
		return nil, errf("INVALID_TYPE", "field \"requests\" must be an array")
	}
	if len(items) == 0 {
		return nil, errf("VALIDATION_ERROR", "field \"requests\" must be a non-empty array")
	}

	reqs := make([]fairShareRequest, 0, len(items))
	seenStores := make(map[string]bool, len(items))
	var totalRequested int64
	for idx, item := range items {
		obj, ok := item.(map[string]any)
		if !ok {
			return nil, errf("INVALID_TYPE", "requests[%d] must be an object", idx)
		}
		rr := request(obj)
		storeID, aerr := rr.reqNonEmpty("store_id")
		if aerr != nil {
			return nil, aerr
		}
		quantity, aerr := rr.reqInt("quantity")
		if aerr != nil {
			return nil, aerr
		}
		if quantity <= 0 {
			return nil, errf("VALIDATION_ERROR", "requests[%d].quantity must be > 0", idx)
		}
		unit, aerr := rr.reqString("unit")
		if aerr != nil {
			return nil, aerr
		}
		if !validUnit(unit) {
			return nil, errf("VALIDATION_ERROR", "requests[%d].unit %q is invalid", idx, unit)
		}
		store, exists := s.stores[storeID]
		if !exists {
			return nil, errf("NOT_FOUND", "requests[%d].store_id %q is not registered", idx, storeID)
		}
		if seenStores[storeID] {
			return nil, errf("VALIDATION_ERROR", "requests contains duplicate store_id %q", storeID)
		}
		seenStores[storeID] = true
		qtyEach, ok := convertToEach(sku, quantity, unit)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "requests[%d] quantity conversion overflow", idx)
		}
		if mult := s.orderMultipleFor(skuID); qtyEach%mult != 0 {
			return nil, errf("VALIDATION_ERROR",
				"requests[%d].quantity converts to %d each for sku %q, which must be an exact multiple of order_multiple_each %d",
				idx, qtyEach, skuID, mult)
		}
		combined, ok := addNonNeg(totalRequested, qtyEach)
		if !ok {
			return nil, errf("VALIDATION_ERROR", "total requested quantity overflow")
		}
		totalRequested = combined
		reqs = append(reqs, fairShareRequest{
			storeID:   storeID,
			tier:      store.Tier,
			weight:    tierWeight(store.Tier),
			requested: qtyEach,
		})
	}

	availBucket := dcAvailableBucket(dcID)
	reservedBucket := dcReservedBucket(dcID)
	avail := s.balance(availBucket, skuID)
	if avail < 0 {
		avail = 0
	}

	n := len(reqs)
	mult := s.orderMultipleFor(skuID)
	poolUnits := avail / mult
	reqUnits := make([]int64, n)
	for i := range reqs {
		reqUnits[i] = reqs[i].requested / mult
	}
	allocUnits := make([]int64, n)
	if totalRequested <= avail {
		copy(allocUnits, reqUnits)
	} else {
		remaining := make([]int64, n)
		copy(remaining, reqUnits)
		pool := poolUnits
		grants := make([]int64, n)

		// Weighted proportional rounds until no unsatisfied store receives a
		// whole weighted unit.
		for pool > 0 {
			var activeWeight int64
			activeCount := 0
			for i := range reqs {
				if remaining[i] > 0 {
					activeWeight += reqs[i].weight
					activeCount++
				}
			}
			if activeCount == 0 {
				break
			}
			var roundTotal int64
			for i := range grants {
				grants[i] = 0
			}
			for i := range reqs {
				if remaining[i] <= 0 {
					continue
				}
				share := weightedShare(pool, reqs[i].weight, activeWeight)
				if share > remaining[i] {
					share = remaining[i]
				}
				grants[i] = share
				roundTotal += share
			}
			if roundTotal == 0 {
				break
			}
			for i := range reqs {
				if grants[i] > 0 {
					allocUnits[i] += grants[i]
					remaining[i] -= grants[i]
				}
			}
			pool -= roundTotal
		}

		// Distribute leftover whole multiples by (-tier_weight, store_id).
		if pool > 0 {
			order := make([]int, 0, n)
			for i := range reqs {
				if remaining[i] > 0 {
					order = append(order, i)
				}
			}
			sort.SliceStable(order, func(a, b int) bool {
				ia, ib := order[a], order[b]
				if reqs[ia].weight != reqs[ib].weight {
					return reqs[ia].weight > reqs[ib].weight
				}
				return reqs[ia].storeID < reqs[ib].storeID
			})
			for pool > 0 {
				progressed := false
				for _, i := range order {
					if pool == 0 {
						break
					}
					if remaining[i] > 0 {
						allocUnits[i]++
						remaining[i]--
						pool--
						progressed = true
					}
				}
				if !progressed {
					break
				}
			}
		}
	}

	allocated := make([]int64, n)
	for i := range reqs {
		allocated[i] = allocUnits[i] * mult
	}

	entries := make([]fairShareAllocationEntry, 0, n)
	var totalAllocated int64
	for i := range reqs {
		entries = append(entries, fairShareAllocationEntry{
			StoreID:       reqs[i].storeID,
			Tier:          reqs[i].tier,
			RequestedEach: reqs[i].requested,
			AllocatedEach: allocated[i],
		})
		totalAllocated += allocated[i]
		if allocated[i] > 0 {
			mid := s.genMovementID("ALLOC:" + allocationID)
			s.applyMovement(Movement{
				MovementID:   mid,
				FromBucket:   availBucket,
				ToBucket:     reservedBucket,
				SKUID:        skuID,
				QuantityEach: allocated[i],
			})
		}
	}
	s.allocationIDs[allocationID] = true
	s.allocations[allocationID] = &fairShareAllocation{
		AllocationID: allocationID,
		DCID:         dcID,
		SKUID:        skuID,
		Entries:      entries,
		Status:       "ACTIVE",
		ExpiresAt:    expiresAt,
	}

	return fairShareAllocationResult{
		AllocationID:       allocationID,
		DCID:               dcID,
		SKUID:              skuID,
		TotalAllocatedEach: totalAllocated,
		Allocations:        entries,
	}, nil
}

// ---------------------------------------------------------------------------
// Main loop
// ---------------------------------------------------------------------------

func main() {
	state := newState()
	scanner := bufio.NewScanner(os.Stdin)
	scanner.Buffer(make([]byte, 0, 64*1024), 16*1024*1024)
	writer := bufio.NewWriter(os.Stdout)
	for scanner.Scan() {
		line := scanner.Bytes()
		if len(bytes.TrimSpace(line)) == 0 {
			continue
		}
		resp := state.handleLine(line)
		if _, err := writer.Write(resp); err != nil {
			fmt.Fprintln(os.Stderr, "write error:", err)
			return
		}
		if err := writer.WriteByte('\n'); err != nil {
			fmt.Fprintln(os.Stderr, "write error:", err)
			return
		}
		if err := writer.Flush(); err != nil {
			fmt.Fprintln(os.Stderr, "flush error:", err)
			return
		}
	}
	if err := scanner.Err(); err != nil {
		fmt.Fprintln(os.Stderr, "scan error:", err)
	}
}
