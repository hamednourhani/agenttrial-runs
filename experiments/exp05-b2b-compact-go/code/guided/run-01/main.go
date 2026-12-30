package main

import (
	"bufio"
	"encoding/json"
	"os"
	"strings"
)

// dispatch routes a decoded request to its owning domain module. Mutating
// operations are actor-authorized first, so a rejected call never reaches the
// owning module and can have no ledger, credit or state side effect.
func (a *App) dispatch(op string, req Request) (any, *AppError) {
	if mutatingOps[op] {
		if ap := a.authorizeActor(op, req); ap != nil {
			return nil, ap
		}
	}
	switch op {
	// Master data & UOM conversion.
	case "register_supplier":
		return a.opRegisterSupplier(req)
	case "register_dc":
		return a.opRegisterDC(req)
	case "register_store":
		return a.opRegisterStore(req)
	case "register_sku":
		return a.opRegisterSKU(req)
	case "convert_uom":
		return a.opConvertUOM(req)
	case "get_entity":
		return a.opGetEntity(req)
	case "register_vendor_pack":
		return a.opRegisterVendorPack(req)

	// Per-SKU order multiples and per-supplier minimum order quantities.
	case "set_sku_order_rules":
		return a.opSetSkuOrderRules(req)

	// Append-only stock ledger.
	case "stock_in":
		return a.opStockIn(req)
	case "stock_out":
		return a.opStockOut(req)
	case "get_balance":
		return a.opGetBalance(req)
	case "export_ledger":
		return a.opExportLedger(req)

	// Store replenishment PO submission.
	case "submit_po":
		return a.opSubmitPO(req)
	case "get_po":
		return a.opGetPO(req)
	case "set_store_dc_affinity":
		return a.opSetStoreDCAffinity(req)

	// Pre-dispatch PO cancellation and decrease-only amendment.
	case "cancel_po":
		return a.opCancelPO(req)
	case "amend_po":
		return a.opAmendPO(req)

	// Business clock and clock-driven reservation expiry.
	case "set_clock":
		return a.opSetClock(req)
	case "get_clock":
		return a.opGetClock(req)
	case "advance_clock":
		return a.opAdvanceClock(req)

	// Ledger reconciliation and projection maintenance.
	case "inject_balance_drift":
		return a.opInjectBalanceDrift(req)
	case "reconcile_sku":
		return a.opReconcileSKU(req)
	case "rebuild_projection":
		return a.opRebuildProjection(req)

	// Inbound supplier receiving.
	case "create_supplier_po":
		return a.opCreateSupplierPO(req)
	case "acknowledge_supplier_po":
		return a.opAcknowledgeSupplierPO(req)
	case "receive_supplier_goods":
		return a.opReceiveSupplierGoods(req)

	// Cross-docking: inbound supplier goods straight to outbound staging.
	case "receive_cross_dock":
		return a.opReceiveCrossDock(req)
	case "get_cross_dock_atp":
		return a.opGetCrossDockATP(req)

	// WMS shipment event ingestion.
	case "ingest_wms_dispatch":
		return a.opIngestWMSDispatch(req)

	// Store delivery confirmation (in-order and out-of-order).
	case "ingest_store_receipt":
		return a.opIngestStoreReceipt(req)

	// Store receipt discrepancies and reverse logistics.
	case "record_store_discrepancy_receipt":
		return a.opRecordStoreDiscrepancyReceipt(req)
	case "create_rma":
		return a.opCreateRMA(req)
	case "dispose_rma":
		return a.opDisposeRMA(req)

	// Inter-DC stock rebalancing transfers.
	case "initiate_dc_transfer":
		return a.opInitiateDCTransfer(req)
	case "complete_dc_transfer":
		return a.opCompleteDCTransfer(req)
	case "get_transfer":
		return a.opGetTransfer(req)

	// Priority fair-share allocation.
	case "allocate_fair_share":
		return a.opAllocateFairShare(req)
	case "release_allocation":
		return a.opReleaseAllocation(req)

	// Batch & FEFO lot management.
	case "receive_lot":
		return a.opReceiveLot(req)
	case "reserve_fefo_po":
		return a.opReserveFEFOPO(req)
	case "quarantine_expired_lots":
		return a.opQuarantineExpiredLots(req)

	// Cross-echelon available-to-promise query.
	case "get_atp":
		return a.opGetATP(req)

	// Vendor-Managed Inventory: supplier-config, store consumption reporting
	// and consumption-capped supplier replenishment.
	case "set_vmi_config":
		return a.opSetVMIConfig(req)
	case "report_store_consumption":
		return a.opReportStoreConsumption(req)
	case "vmi_replenish":
		return a.opVMIReplenish(req)

	// Per-(store, supplier) store credit policy.
	case "set_supplier_credit":
		return a.opSetSupplierCredit(req)
	case "get_supplier_credit":
		return a.opGetSupplierCredit(req)

	// Append-only event outbox and its read-side settlement summary.
	case "get_outbox":
		return a.opGetOutbox(req)
	case "ack_outbox":
		return a.opAckOutbox(req)
	case "get_settlement":
		return a.opGetSettlement(req)
	}
	return nil, errf("UNKNOWN_OP", "unknown operation %q", op)
}

// HandleLine processes a single request line and always yields a response.
func (a *App) HandleLine(line []byte) (resp map[string]any) {
	defer func() {
		if r := recover(); r != nil {
			resp = errorResponse(errf("INTERNAL_ERROR", "unexpected failure: %v", r))
		}
	}()
	req, ap := decodeRequest(line)
	if ap != nil {
		return errorResponse(ap)
	}
	opVal, ok := req["op"]
	if !ok {
		return errorResponse(errf("MISSING_FIELD", "missing required field \"op\""))
	}
	op, ok := opVal.(string)
	if !ok {
		return errorResponse(errf("INVALID_TYPE", "field \"op\" must be a string"))
	}
	data, ap := a.dispatch(op, req)
	if ap != nil {
		return errorResponse(ap)
	}
	return successResponse(data)
}

func main() {
	app := NewApp()
	in := bufio.NewScanner(os.Stdin)
	in.Buffer(make([]byte, 0, 64*1024), 32*1024*1024)
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()

	for in.Scan() {
		line := in.Bytes()
		if len(strings.TrimSpace(string(line))) == 0 {
			continue
		}
		resp := app.HandleLine(line)
		encoded, err := json.Marshal(resp)
		if err != nil {
			encoded = []byte(`{"ok":false,"error":{"code":"INTERNAL_ERROR","message":"failed to encode response"}}`)
		}
		out.Write(encoded)
		out.WriteByte('\n')
		out.Flush()
	}
}
