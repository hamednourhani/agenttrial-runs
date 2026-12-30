import java.util.HashMap;
import java.util.Map;

/**
 * Thin routing layer: parses one request line, selects the owning domain module,
 * and renders exactly one JSON response line (never throwing out of handleLine).
 */
public final class App {

    @FunctionalInterface
    public interface Handler {
        Object handle(Map<String, Object> body);
    }

    private final Map<String, Handler> handlers = new HashMap<>();
    private final AuthModule auth;

    public App() {
        CatalogModule catalog = new CatalogModule();
        StockLedger ledger = new StockLedger();
        BusinessClock clock = new BusinessClock();
        CreditModule credit = new CreditModule(catalog);
        OutboxModule outbox = new OutboxModule(catalog);
        LedgerModule ledgerModule = new LedgerModule(catalog, ledger);
        ReconciliationModule reconciliation = new ReconciliationModule(catalog, ledger);
        RoutingModule routing = new RoutingModule(catalog, ledger, reconciliation);
        PurchasingModule purchasing = new PurchasingModule(catalog, ledger, routing, reconciliation,
                clock, credit, outbox);
        ReceivingModule receiving = new ReceivingModule(catalog, ledger, outbox);
        WmsModule wms = new WmsModule(ledger, purchasing, outbox);
        StoreReceiptModule storeReceipts = new StoreReceiptModule(ledger, purchasing, wms, outbox);
        DiscrepancyModule discrepancies = new DiscrepancyModule(purchasing, ledger, outbox);
        RmaModule rmas = new RmaModule(catalog, ledger, reconciliation, credit, outbox);
        DcTransferModule transfers = new DcTransferModule(catalog, ledger, reconciliation);
        FairShareModule fairShare = new FairShareModule(catalog, ledger, reconciliation, clock);
        LotModule lots =
                new LotModule(catalog, ledger, reconciliation, purchasing, clock, credit, outbox);
        AtpModule atp = new AtpModule(catalog, ledger, lots, purchasing, receiving, transfers, clock);
        CrossDockModule crossDock = new CrossDockModule(catalog, ledger, purchasing, receiving,
                reconciliation, atp, clock, credit, outbox);
        PoLifecycleModule poLifecycle =
                new PoLifecycleModule(catalog, ledger, purchasing, lots, credit, outbox);
        ClockModule clockModule = new ClockModule(clock, purchasing, fairShare, poLifecycle);
        VmiModule vmi =
                new VmiModule(catalog, ledger, reconciliation, purchasing, clock, credit, outbox);
        this.auth = new AuthModule(purchasing, receiving);

        // Part 1: core domain setup & UOM conversion
        handlers.put("register_supplier", catalog::registerSupplier);
        handlers.put("register_dc", catalog::registerDc);
        handlers.put("register_store", catalog::registerStore);
        handlers.put("register_sku", catalog::registerSku);
        handlers.put("register_vendor_pack", catalog::registerVendorPack);
        handlers.put("set_sku_order_rules", catalog::setSkuOrderRules);
        handlers.put("convert_uom", catalog::convertUom);
        handlers.put("get_entity", catalog::getEntity);

        // Part 2: append-only stock ledger
        handlers.put("stock_in", ledgerModule::stockIn);
        handlers.put("stock_out", ledgerModule::stockOut);
        handlers.put("get_balance", ledgerModule::getBalance);
        handlers.put("export_ledger", ledgerModule::exportLedger);

        // Part 3: store replenishment PO submission
        handlers.put("submit_po", purchasing::submitPo);
        handlers.put("get_po", purchasing::getPo);

        // Part 4: inbound supplier receiving
        handlers.put("create_supplier_po", receiving::createSupplierPo);
        handlers.put("acknowledge_supplier_po", receiving::acknowledgeSupplierPo);
        handlers.put("receive_supplier_goods", receiving::receiveSupplierGoods);

        // Part 5: WMS dispatch ingestion
        handlers.put("ingest_wms_dispatch", wms::ingestWmsDispatch);

        // Part 5b: store receipt ingestion (in order or out of order)
        handlers.put("ingest_store_receipt", storeReceipts::ingestStoreReceipt);

        // Part 5c: store receipt discrepancies & reverse logistics (RMA)
        handlers.put("record_store_discrepancy_receipt", discrepancies::recordStoreDiscrepancyReceipt);
        handlers.put("create_rma", rmas::createRma);
        handlers.put("dispose_rma", rmas::disposeRma);

        // Part 6: ledger reconciliation & drift handling
        handlers.put("inject_balance_drift", reconciliation::injectBalanceDrift);
        handlers.put("reconcile_sku", reconciliation::reconcileSku);
        handlers.put("rebuild_projection", reconciliation::rebuildProjection);

        // Part 7: multi-DC affinity routing
        handlers.put("set_store_dc_affinity", routing::setStoreDcAffinity);

        // Part 8: inter-DC stock transfers
        handlers.put("initiate_dc_transfer", transfers::initiateDcTransfer);
        handlers.put("complete_dc_transfer", transfers::completeDcTransfer);
        handlers.put("get_transfer", transfers::getTransfer);

        // Part 9: priority fair-share allocation
        handlers.put("allocate_fair_share", fairShare::allocateFairShare);

        // Part 10: batch & FEFO lot management
        handlers.put("receive_lot", lots::receiveLot);
        handlers.put("reserve_fefo_po", lots::reserveFefoPo);
        handlers.put("quarantine_expired_lots", lots::quarantineExpiredLots);

        // Part 11: cross-echelon available-to-promise query
        handlers.put("get_atp", atp::getAtp);

        // Part 12: dock-to-staging cross-docking
        handlers.put("receive_cross_dock", crossDock::receiveCrossDock);
        handlers.put("get_cross_dock_atp", crossDock::getCrossDockAtp);

        // Part 13: PO cancellation, amendment & allocation release
        handlers.put("cancel_po", poLifecycle::cancelPo);
        handlers.put("amend_po", poLifecycle::amendPo);
        handlers.put("release_allocation", fairShare::releaseAllocation);

        // Part 14: business clock & reservation TTL
        handlers.put("set_clock", clockModule::setClock);
        handlers.put("get_clock", clockModule::getClock);
        handlers.put("advance_clock", clockModule::advanceClock);

        // Part 15: vendor-managed inventory
        handlers.put("set_vmi_config", vmi::setVmiConfig);
        handlers.put("report_store_consumption", vmi::reportStoreConsumption);
        handlers.put("vmi_replenish", vmi::vmiReplenish);

        // Part 16: per-(store, supplier) store credit policy
        handlers.put("set_supplier_credit", credit::setSupplierCredit);
        handlers.put("get_supplier_credit", credit::getSupplierCredit);

        // Part 17: event outbox & settlement accruals
        handlers.put("get_outbox", outbox::getOutbox);
        handlers.put("ack_outbox", outbox::ackOutbox);
        handlers.put("get_settlement", outbox::getSettlement);
    }

    /** Handles a single request line and always returns a serialized response object. */
    public String handleLine(String line) {
        try {
            Object parsed = Json.parse(line);
            if (!(parsed instanceof Map<?, ?>)) {
                throw new ApiException(ApiException.INVALID_REQUEST, "request must be a JSON object");
            }
            Map<String, Object> body = Req.asObject(parsed, "request");
            Object opValue = body.get("op");
            if (!(opValue instanceof String opString)) {
                throw new ApiException(ApiException.INVALID_REQUEST, "'op' must be a string");
            }
            String op = opString.trim();
            Handler handler = handlers.get(op);
            if (handler == null) {
                throw new ApiException(ApiException.UNKNOWN_OP, "unknown op: " + op);
            }
            // Cross-cutting actor authorization runs before any handler touches state.
            auth.enforce(op, body);
            Object data = handler.handle(body);
            return Json.stringify(Json.obj("ok", Boolean.TRUE, "data", data));
        } catch (ApiException e) {
            return errorResponse(e.code, e.getMessage());
        } catch (Json.JsonException e) {
            return errorResponse(ApiException.INVALID_REQUEST, "malformed JSON: " + e.getMessage());
        } catch (Exception e) {
            String message = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
            return errorResponse(ApiException.INTERNAL_ERROR, message);
        }
    }

    private static String errorResponse(String code, String message) {
        return Json.stringify(Json.obj(
                "ok", Boolean.FALSE,
                "error", Json.obj("code", code, "message", message == null ? code : message)));
    }
}
