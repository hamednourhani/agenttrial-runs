import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.time.DateTimeException;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Single-process, in-memory B2B retail command line server speaking JSON lines.
 */
public class Main {

    private static final BigInteger ZERO = BigInteger.ZERO;
    private static final BigInteger ONE = BigInteger.ONE;

    private static final String EXTERNAL_VENDOR = "EXTERNAL_VENDOR";
    private static final String OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED";
    private static final String IN_TRANSIT = "IN_TRANSIT";
    private static final String IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC";
    private static final String LOSS_EXPIRED = "LOSS:EXPIRED";
    private static final String LOSS_UNSELLABLE = "LOSS:UNSELLABLE";

    // ---------- domain records ----------

    private record Supplier(String id, String name) {}

    private record Dc(String id, String name, String region) {}

    private record Sku(String id, String name, String supplierId, BigInteger unitsPerCase, BigInteger casesPerPallet) {}

    private record VendorPack(String skuId, String supplierId, BigInteger unitsPerCase, BigInteger casesPerPallet) {}

    private record PackConfig(BigInteger unitsPerCase, BigInteger casesPerPallet) {}

    private record Movement(String movementId, String fromBucket, String toBucket, String skuId, BigInteger quantityEach) {}

    private static final class Store {
        final String id;
        final String name;
        final String tier;
        final BigInteger creditLimit; // registered default limit
        final Map<String, BigInteger> supplierCreditLimits = new HashMap<>();
        final Map<String, BigInteger> supplierCreditUsed = new LinkedHashMap<>();

        Store(String id, String name, String tier, BigInteger creditLimit) {
            this.id = id;
            this.name = name;
            this.tier = tier;
            this.creditLimit = creditLimit;
        }
    }

    private record PoLine(String skuId, BigInteger quantityEach) {}

    private record LotAlloc(String lotId, BigInteger quantityEach) {}

    private static final class PurchaseOrder {
        final String poId;
        final String storeId;
        final String dcId;
        final BigInteger unitPrice;
        BigInteger totalCost;
        final List<PoLine> lines;
        String status;
        final List<String> children;
        String shipmentId;
        String pendingShipmentId;
        // Task 07 cross-docking state
        String stagedPoId;
        BigInteger remainingBackorderEach;
        int crossDockSeq;
        // Task 08 state
        String expiresAt;
        String parentPoId;
        final List<LotAlloc> lotAllocs = new ArrayList<>();
        // Task 10 per-supplier credit tracking
        final LinkedHashMap<String, BigInteger> chargedBySupplier = new LinkedHashMap<>();
        final LinkedHashMap<String, LinkedHashMap<String, BigInteger>> supplierQuantities = new LinkedHashMap<>();

        PurchaseOrder(String poId, String storeId, String dcId, BigInteger totalCost, BigInteger unitPrice,
                      List<PoLine> lines, String status) {
            this(poId, storeId, dcId, totalCost, unitPrice, lines, status, null);
        }

        PurchaseOrder(String poId, String storeId, String dcId, BigInteger totalCost, BigInteger unitPrice,
                      List<PoLine> lines, String status, List<String> children) {
            this.poId = poId;
            this.storeId = storeId;
            this.dcId = dcId;
            this.totalCost = totalCost;
            this.unitPrice = unitPrice;
            this.lines = lines;
            this.status = status;
            this.children = children;
        }
    }

    private static final class SupplierPo {
        final String spoId;
        final String supplierId;
        final String dcId;
        final String skuId;
        final BigInteger orderedEach;
        BigInteger receivedEach = ZERO;
        String status;

        SupplierPo(String spoId, String supplierId, String dcId, String skuId, BigInteger orderedEach, String status) {
            this.spoId = spoId;
            this.supplierId = supplierId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.orderedEach = orderedEach;
            this.status = status;
        }
    }

    private static final class DcTransfer {
        final String transferId;
        final String fromDcId;
        final String toDcId;
        final String skuId;
        final BigInteger quantityEach;
        String status;

        DcTransfer(String transferId, String fromDcId, String toDcId, String skuId, BigInteger quantityEach, String status) {
            this.transferId = transferId;
            this.fromDcId = fromDcId;
            this.toDcId = toDcId;
            this.skuId = skuId;
            this.quantityEach = quantityEach;
            this.status = status;
        }
    }

    private static final class Lot {
        final String lotId;
        final String dcId;
        final String skuId;
        final String expiryDate;
        BigInteger availableEach;
        BigInteger reservedEach = ZERO;
        BigInteger expiredEach = ZERO;

        Lot(String lotId, String dcId, String skuId, String expiryDate, BigInteger availableEach) {
            this.lotId = lotId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.expiryDate = expiryDate;
            this.availableEach = availableEach;
        }
    }

    private static final class Rma {
        final String rmaId;
        final String storeId;
        final String dcId;
        final String skuId;
        final BigInteger quantityEach;
        final BigInteger totalCredit;
        final String reason;
        String status;

        Rma(String rmaId, String storeId, String dcId, String skuId, BigInteger quantityEach,
            BigInteger totalCredit, String reason, String status) {
            this.rmaId = rmaId;
            this.storeId = storeId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.quantityEach = quantityEach;
            this.totalCredit = totalCredit;
            this.reason = reason;
            this.status = status;
        }
    }

    private static final class Allocation {
        final String allocationId;
        final String dcId;
        final String skuId;
        final LinkedHashMap<String, BigInteger> allocatedByStore;
        final BigInteger totalAllocatedEach;
        String status;
        String expiresAt;

        Allocation(String allocationId, String dcId, String skuId,
                   LinkedHashMap<String, BigInteger> allocatedByStore, BigInteger totalAllocatedEach, String status) {
            this.allocationId = allocationId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.allocatedByStore = allocatedByStore;
            this.totalAllocatedEach = totalAllocatedEach;
            this.status = status;
        }
    }

    private static final class Expiry {
        final String expiresAt;
        final String id;
        final PurchaseOrder po;
        final Allocation allocation;

        Expiry(String expiresAt, String id, PurchaseOrder po, Allocation allocation) {
            this.expiresAt = expiresAt;
            this.id = id;
            this.po = po;
            this.allocation = allocation;
        }
    }

    private static final class ReleaseTotals {
        BigInteger releasedEach = BigInteger.ZERO;
        BigInteger refundedCredit = BigInteger.ZERO;
    }

    private static final class ApiError extends RuntimeException {
        final String code;

        ApiError(String code, String message) {
            super(message);
            this.code = code;
        }
    }

    // ---------- state ----------

    private final Map<String, Supplier> suppliers = new LinkedHashMap<>();
    private final Map<String, Dc> dcs = new LinkedHashMap<>();
    private final Map<String, Store> stores = new LinkedHashMap<>();
    private final Map<String, Sku> skus = new LinkedHashMap<>();

    // Task 06 state
    private final Map<String, VendorPack> vendorPacks = new HashMap<>();
    private final Map<String, BigInteger> skuOrderMultiples = new HashMap<>();
    private final Map<String, Map<String, BigInteger>> supplierMoqs = new HashMap<>();

    private final Map<String, BigInteger> balances = new HashMap<>();
    private final List<Movement> movements = new ArrayList<>();
    private final Set<String> movementIds = new HashSet<>();

    private final Map<String, PurchaseOrder> pos = new LinkedHashMap<>();
    private final Map<String, SupplierPo> supplierPos = new LinkedHashMap<>();
    private final Set<String> grnIds = new HashSet<>();
    private final Map<String, Json> dispatchCache = new HashMap<>();

    // Task 02 state
    private final Map<String, List<String>> storeDcAffinity = new HashMap<>();
    private final Set<String> frozenLocations = new HashSet<>();

    // Task 03 state
    private final Map<String, DcTransfer> dcTransfers = new LinkedHashMap<>();
    private final Set<String> allocationIds = new HashSet<>();

    // Task 04 state
    private final Map<String, Lot> lots = new LinkedHashMap<>();

    // Task 05 state
    private final Map<String, Json> storeReceiptCache = new HashMap<>();
    private final Set<String> discrepancyReceiptIds = new HashSet<>();
    private final Map<String, Rma> rmas = new LinkedHashMap<>();

    // Task 08 state
    private final Map<String, Allocation> allocations = new LinkedHashMap<>();
    private String clockNow = null;

    // Task 09 state
    private final Map<String, VmiConfig> vmiConfigs = new HashMap<>();
    private final Map<String, Map<String, BigInteger>> storeConsumption = new HashMap<>();

    private record VmiConfig(String supplierId, String storeId, String skuId, String dcId,
                             BigInteger coverDays, BigInteger unitPrice) {}

    // Task 11 state: append-only, gap-free event outbox
    private record OutboxEvent(long seq, String eventType, String entityId, String storeId, String dcId,
                               String skuId, BigInteger quantityEach, BigInteger amount) {}

    private final List<OutboxEvent> outbox = new ArrayList<>();
    private long outboxLastSeq = 0;
    private long outboxAckedSeq = 0;

    private record Actor(String type, String id) {}

    private static final Set<String> ACTOR_TYPES = Set.of("STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM");

    private static final Set<String> STORE_OPS = Set.of(
            "submit_po", "reserve_fefo_po", "cancel_po", "amend_po",
            "ingest_store_receipt", "create_rma", "report_store_consumption");

    private static final Set<String> SUPPLIER_OPS = Set.of(
            "create_supplier_po", "acknowledge_supplier_po", "receive_supplier_goods",
            "receive_cross_dock", "vmi_replenish");

    private static final Set<String> WMS_OPS = Set.of(
            "ingest_wms_dispatch", "ingest_store_receipt", "stock_in", "stock_out",
            "receive_lot", "quarantine_expired_lots", "initiate_dc_transfer", "complete_dc_transfer");

    private static final Set<String> MUTATING_OPS = Set.of(
            "register_supplier", "register_dc", "register_store", "register_sku",
            "register_vendor_pack", "set_sku_order_rules",
            "stock_in", "stock_out",
            "submit_po", "create_supplier_po", "acknowledge_supplier_po", "receive_supplier_goods",
            "ingest_wms_dispatch", "ingest_store_receipt", "record_store_discrepancy_receipt",
            "create_rma", "dispose_rma",
            "inject_balance_drift", "reconcile_sku", "rebuild_projection", "set_store_dc_affinity",
            "initiate_dc_transfer", "complete_dc_transfer", "allocate_fair_share",
            "receive_lot", "reserve_fefo_po", "quarantine_expired_lots", "receive_cross_dock",
            "cancel_po", "amend_po", "release_allocation",
            "set_clock", "advance_clock",
            "set_vmi_config", "report_store_consumption", "vmi_replenish",
            "set_supplier_credit", "ack_outbox");

    // ---------- entry point ----------

    public static void main(String[] args) throws IOException {
        new Main().run();
    }

    private void run() throws IOException {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintStream out = new PrintStream(System.out, false, StandardCharsets.UTF_8);
        String line;
        while ((line = in.readLine()) != null) {
            if (line.trim().isEmpty()) continue;
            Json response = handleLine(line);
            out.print(response.toJson());
            out.print('\n');
            out.flush();
        }
        out.flush();
    }

    private Json handleLine(String line) {
        Json req;
        try {
            req = JsonParser.parse(line);
        } catch (RuntimeException e) {
            return error("MALFORMED_JSON", "invalid JSON: " + e.getMessage());
        }
        if (req.kind != Json.Kind.OBJECT) {
            return error("INVALID_REQUEST", "request must be a JSON object");
        }
        Json opValue = req.get("op");
        if (opValue == null || opValue.kind != Json.Kind.STRING || opValue.asString().isEmpty()) {
            return error("INVALID_REQUEST", "missing or invalid 'op'");
        }
        try {
            Json data = dispatch(opValue.asString(), req);
            return Json.object().put("ok", Json.of(true)).put("data", data);
        } catch (ApiError e) {
            return error(e.code, e.getMessage());
        } catch (RuntimeException e) {
            return error("INTERNAL_ERROR", String.valueOf(e.getMessage()));
        }
    }

    private static Json error(String code, String message) {
        return Json.object()
                .put("ok", Json.of(false))
                .put("error", Json.object().put("code", code).put("message", message == null ? "" : message));
    }

    private Json dispatch(String op, Json req) {
        if (MUTATING_OPS.contains(op)) {
            Actor actor = parseActor(req);
            authorize(actor, op, req);
        }
        switch (op) {
            case "register_supplier":
                return registerSupplier(req);
            case "register_dc":
                return registerDc(req);
            case "register_store":
                return registerStore(req);
            case "register_sku":
                return registerSku(req);
            case "register_vendor_pack":
                return registerVendorPack(req);
            case "set_sku_order_rules":
                return setSkuOrderRules(req);
            case "convert_uom":
                return convertUom(req);
            case "get_entity":
                return getEntity(req);
            case "stock_in":
                return stockMovement(req, true);
            case "stock_out":
                return stockMovement(req, false);
            case "get_balance":
                return getBalance(req);
            case "export_ledger":
                return exportLedger(req);
            case "submit_po":
                return submitPo(req);
            case "get_po":
                return getPo(req);
            case "create_supplier_po":
                return createSupplierPo(req);
            case "acknowledge_supplier_po":
                return acknowledgeSupplierPo(req);
            case "receive_supplier_goods":
                return receiveSupplierGoods(req);
            case "ingest_wms_dispatch":
                return ingestWmsDispatch(req);
            case "ingest_store_receipt":
                return ingestStoreReceipt(req);
            case "record_store_discrepancy_receipt":
                return recordStoreDiscrepancyReceipt(req);
            case "create_rma":
                return createRma(req);
            case "dispose_rma":
                return disposeRma(req);
            case "inject_balance_drift":
                return injectBalanceDrift(req);
            case "reconcile_sku":
                return reconcileSku(req);
            case "rebuild_projection":
                return rebuildProjection(req);
            case "set_store_dc_affinity":
                return setStoreDcAffinity(req);
            case "initiate_dc_transfer":
                return initiateDcTransfer(req);
            case "complete_dc_transfer":
                return completeDcTransfer(req);
            case "get_transfer":
                return getTransfer(req);
            case "allocate_fair_share":
                return allocateFairShare(req);
            case "receive_lot":
                return receiveLot(req);
            case "reserve_fefo_po":
                return reserveFefoPo(req);
            case "quarantine_expired_lots":
                return quarantineExpiredLots(req);
            case "get_atp":
                return getAtp(req);
            case "receive_cross_dock":
                return receiveCrossDock(req);
            case "get_cross_dock_atp":
                return getCrossDockAtp(req);
            case "cancel_po":
                return cancelPo(req);
            case "amend_po":
                return amendPo(req);
            case "release_allocation":
                return releaseAllocation(req);
            case "set_clock":
                return setClock(req);
            case "get_clock":
                return getClock(req);
            case "advance_clock":
                return advanceClock(req);
            case "set_vmi_config":
                return setVmiConfig(req);
            case "report_store_consumption":
                return reportStoreConsumption(req);
            case "vmi_replenish":
                return vmiReplenish(req);
            case "set_supplier_credit":
                return setSupplierCredit(req);
            case "get_supplier_credit":
                return getSupplierCredit(req);
            case "get_outbox":
                return getOutbox(req);
            case "ack_outbox":
                return ackOutbox(req);
            case "get_settlement":
                return getSettlement(req);
            default:
                throw new ApiError("UNKNOWN_OP", "unknown op: " + op);
        }
    }

    // ---------- Part 1: master data & UOM ----------

    private Json registerSupplier(Json req) {
        String supplierId = requireString(req, "supplier_id");
        String name = requireString(req, "name");
        if (suppliers.containsKey(supplierId)) {
            throw new ApiError("DUPLICATE_SUPPLIER", "supplier already registered: " + supplierId);
        }
        Supplier s = new Supplier(supplierId, name);
        suppliers.put(supplierId, s);
        return supplierJson(s);
    }

    private Json registerDc(Json req) {
        String dcId = requireString(req, "dc_id");
        String name = requireString(req, "name");
        String region = requireString(req, "region");
        if (dcs.containsKey(dcId)) {
            throw new ApiError("DUPLICATE_DC", "dc already registered: " + dcId);
        }
        Dc d = new Dc(dcId, name, region);
        dcs.put(dcId, d);
        return dcJson(d);
    }

    private Json registerStore(Json req) {
        String storeId = requireString(req, "store_id");
        String name = requireString(req, "name");
        String tier = requireString(req, "tier");
        if (!tier.equals("FLAGSHIP") && !tier.equals("STANDARD") && !tier.equals("OUTLET")) {
            throw new ApiError("VALIDATION_ERROR", "tier must be one of FLAGSHIP, STANDARD, OUTLET");
        }
        BigInteger creditLimit = requireInt(req, "credit_limit");
        if (creditLimit.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "credit_limit must be >= 0");
        }
        if (stores.containsKey(storeId)) {
            throw new ApiError("DUPLICATE_STORE", "store already registered: " + storeId);
        }
        Store st = new Store(storeId, name, tier, creditLimit);
        stores.put(storeId, st);
        return storeJson(st);
    }

    private Json registerSku(Json req) {
        String skuId = requireString(req, "sku_id");
        String name = requireString(req, "name");
        String supplierId = requireString(req, "supplier_id");
        if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        BigInteger unitsPerCase = requireInt(req, "units_per_case");
        if (unitsPerCase.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "units_per_case must be > 0");
        }
        BigInteger casesPerPallet = requireInt(req, "cases_per_pallet");
        if (casesPerPallet.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "cases_per_pallet must be > 0");
        }
        if (skus.containsKey(skuId)) {
            throw new ApiError("DUPLICATE_SKU", "sku already registered: " + skuId);
        }
        Sku sku = new Sku(skuId, name, supplierId, unitsPerCase, casesPerPallet);
        skus.put(skuId, sku);
        return skuJson(sku);
    }

    private Json registerVendorPack(Json req) {
        String skuId = requireString(req, "sku_id");
        String supplierId = requireString(req, "supplier_id");
        BigInteger unitsPerCase = requireInt(req, "units_per_case");
        if (unitsPerCase.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "units_per_case must be > 0");
        }
        BigInteger casesPerPallet = requireInt(req, "cases_per_pallet");
        if (casesPerPallet.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "cases_per_pallet must be > 0");
        }
        Sku sku = requireSku(skuId);
        if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        if (sku.supplierId().equals(supplierId) || vendorPacks.containsKey(packKey(skuId, supplierId))) {
            throw new ApiError("DUPLICATE_VENDOR_PACK",
                    "pack configuration already exists for sku " + skuId + " and supplier " + supplierId);
        }
        VendorPack vp = new VendorPack(skuId, supplierId, unitsPerCase, casesPerPallet);
        vendorPacks.put(packKey(skuId, supplierId), vp);
        return Json.object()
                .put("sku_id", vp.skuId())
                .put("supplier_id", vp.supplierId())
                .put("units_per_case", vp.unitsPerCase())
                .put("cases_per_pallet", vp.casesPerPallet());
    }

    private Json setSkuOrderRules(Json req) {
        String skuId = requireString(req, "sku_id");
        Sku sku = requireSku(skuId);

        boolean orderMultipleProvided = req.has("order_multiple_each");
        BigInteger orderMultiple = null;
        if (orderMultipleProvided) {
            orderMultiple = requireInt(req, "order_multiple_each");
            if (orderMultiple.signum() <= 0) {
                throw new ApiError("VALIDATION_ERROR", "order_multiple_each must be >= 1");
            }
        }

        boolean moqProvided = req.has("moq_each");
        BigInteger moq = null;
        if (moqProvided) {
            moq = requireInt(req, "moq_each");
            if (moq.signum() <= 0) {
                throw new ApiError("VALIDATION_ERROR", "moq_each must be >= 1");
            }
        }

        Json supplierValue = req.get("supplier_id");
        boolean supplierProvided = supplierValue != null && supplierValue.kind != Json.Kind.NULL;
        String supplierId = null;
        if (supplierProvided) {
            supplierId = requireString(req, "supplier_id");
        }

        if (supplierProvided != moqProvided) {
            throw new ApiError("VALIDATION_ERROR", "supplier_id and moq_each must be provided together");
        }
        if (!orderMultipleProvided && !moqProvided) {
            throw new ApiError("VALIDATION_ERROR",
                    "must provide order_multiple_each or both supplier_id and moq_each");
        }
        if (moqProvided) {
            requirePackForSupplier(sku, supplierId);
        }

        // commit (all checks passed)
        if (orderMultipleProvided) {
            skuOrderMultiples.put(skuId, orderMultiple);
        }
        if (moqProvided) {
            supplierMoqs.computeIfAbsent(skuId, k -> new LinkedHashMap<>()).put(supplierId, moq);
        }

        return Json.object()
                .put("sku_id", skuId)
                .put("order_multiple_each", orderMultipleOf(skuId))
                .put("supplier_moqs", supplierMoqsJson(skuId));
    }

    private Json convertUom(Json req) {
        String skuId = requireString(req, "sku_id");
        Sku sku = requireSku(skuId);
        String unit = requireUnit(req);
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        PackConfig pack = resolveRequestPack(sku, req);
        BigInteger each = convertToEach(pack, quantity, unit);
        return Json.object()
                .put("sku_id", skuId)
                .put("quantity_each", each)
                .put("unit", "EACH");
    }

    private Json getEntity(Json req) {
        String entityType = requireString(req, "entity_type");
        String id = requireString(req, "id");
        switch (entityType) {
            case "supplier": {
                Supplier s = suppliers.get(id);
                if (s == null) throw new ApiError("NOT_FOUND", "supplier not found: " + id);
                return supplierJson(s);
            }
            case "dc": {
                Dc d = dcs.get(id);
                if (d == null) throw new ApiError("NOT_FOUND", "dc not found: " + id);
                return dcJson(d);
            }
            case "store": {
                Store st = stores.get(id);
                if (st == null) throw new ApiError("NOT_FOUND", "store not found: " + id);
                return storeJson(st);
            }
            case "sku": {
                Sku sku = skus.get(id);
                if (sku == null) throw new ApiError("NOT_FOUND", "sku not found: " + id);
                return skuJson(sku);
            }
            default:
                throw new ApiError("VALIDATION_ERROR", "entity_type must be one of supplier, dc, store, sku");
        }
    }

    private static Json supplierJson(Supplier s) {
        return Json.object().put("supplier_id", s.id()).put("name", s.name());
    }

    private static Json dcJson(Dc d) {
        return Json.object().put("dc_id", d.id()).put("name", d.name()).put("region", d.region());
    }

    private static Json storeJson(Store s) {
        return Json.object()
                .put("store_id", s.id)
                .put("name", s.name)
                .put("tier", s.tier)
                .put("credit_limit", s.creditLimit);
    }

    private static Json skuJson(Sku s) {
        return Json.object()
                .put("sku_id", s.id())
                .put("name", s.name())
                .put("supplier_id", s.supplierId())
                .put("units_per_case", s.unitsPerCase())
                .put("cases_per_pallet", s.casesPerPallet());
    }

    // ---------- Task 10: per-supplier store credit ----------

    private Json setSupplierCredit(Json req) {
        String storeId = requireString(req, "store_id");
        String supplierId = requireString(req, "supplier_id");
        BigInteger creditLimit = requireInt(req, "credit_limit");
        if (creditLimit.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "credit_limit must be >= 0");
        }
        Store store = requireStore(storeId);
        if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        store.supplierCreditLimits.put(supplierId, creditLimit);
        return Json.object()
                .put("store_id", storeId)
                .put("supplier_id", supplierId)
                .put("credit_limit", creditLimit);
    }

    private Json getSupplierCredit(Json req) {
        String storeId = requireString(req, "store_id");
        String supplierId = requireString(req, "supplier_id");
        Store store = requireStore(storeId);
        if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        BigInteger limit = creditLimitFor(store, supplierId);
        BigInteger used = creditUsedFor(store, supplierId);
        return Json.object()
                .put("store_id", storeId)
                .put("supplier_id", supplierId)
                .put("credit_limit", limit)
                .put("credit_used", used)
                .put("available_credit", limit.subtract(used));
    }

    private static BigInteger creditLimitFor(Store store, String supplierId) {
        BigInteger override = store.supplierCreditLimits.get(supplierId);
        return override == null ? store.creditLimit : override;
    }

    private static BigInteger creditUsedFor(Store store, String supplierId) {
        BigInteger v = store.supplierCreditUsed.get(supplierId);
        return v == null ? ZERO : v;
    }

    private static BigInteger totalCreditUsed(Store store) {
        BigInteger total = ZERO;
        for (BigInteger v : store.supplierCreditUsed.values()) {
            total = total.add(v);
        }
        return total;
    }

    private static void chargeSupplierCredit(Store store, String supplierId, BigInteger amount) {
        if (amount == null || amount.signum() <= 0) return;
        store.supplierCreditUsed.merge(supplierId, amount, BigInteger::add);
    }

    /** Refunds up to amount from a supplier bucket, floored at zero; returns the amount actually refunded. */
    private static BigInteger refundSupplierCredit(Store store, String supplierId, BigInteger amount) {
        if (amount == null || amount.signum() <= 0) return ZERO;
        BigInteger used = creditUsedFor(store, supplierId);
        BigInteger newUsed = used.subtract(amount);
        if (newUsed.signum() < 0) newUsed = ZERO;
        BigInteger refunded = used.subtract(newUsed);
        if (newUsed.signum() == 0) {
            store.supplierCreditUsed.remove(supplierId);
        } else {
            store.supplierCreditUsed.put(supplierId, newUsed);
        }
        return refunded;
    }

    private static void requireCreditHeadroom(Store store, String supplierId, BigInteger additional, String context) {
        if (additional == null || additional.signum() <= 0) return;
        BigInteger used = creditUsedFor(store, supplierId);
        BigInteger limit = creditLimitFor(store, supplierId);
        if (used.add(additional).compareTo(limit) > 0) {
            throw new ApiError("INSUFFICIENT_CREDIT",
                    context + " exceeds credit limit for store " + store.id + " and supplier " + supplierId);
        }
    }

    // ---------- Part 2: append-only stock ledger ----------

    private Json stockMovement(Json req, boolean inbound) {
        String movementId = requireString(req, "movement_id");
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        if (movementIds.contains(movementId)) {
            throw new ApiError("DUPLICATE_MOVEMENT", "movement_id already used: " + movementId);
        }
        Dc dc = requireDc(dcId);
        Sku sku = requireSku(skuId);
        BigInteger quantityEach = convertToEach(sku, quantity, unit);

        String dcBucket = availableBucket(dc.id());
        String fromBucket = inbound ? EXTERNAL_VENDOR : dcBucket;
        String toBucket = inbound ? dcBucket : OUTBOUND_CONSUMED;

        if (!inbound && balanceOf(dcBucket, skuId).compareTo(quantityEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK", "insufficient stock in " + dcBucket + " for sku " + skuId);
        }

        appendMovement(movementId, fromBucket, toBucket, skuId, quantityEach);
        return Json.object()
                .put("movement_id", movementId)
                .put("from_bucket", fromBucket)
                .put("to_bucket", toBucket)
                .put("sku_id", skuId)
                .put("quantity_each", quantityEach);
    }

    private Json getBalance(Json req) {
        String bucket = requireString(req, "bucket");
        String skuId = requireString(req, "sku_id");
        requireSku(skuId);
        return Json.object()
                .put("bucket", bucket)
                .put("sku_id", skuId)
                .put("quantity_each", balanceOf(bucket, skuId));
    }

    private Json exportLedger(Json req) {
        Json arr = Json.array();
        for (Movement m : movements) {
            arr.add(Json.object()
                    .put("movement_id", m.movementId())
                    .put("from_bucket", m.fromBucket())
                    .put("to_bucket", m.toBucket())
                    .put("sku_id", m.skuId())
                    .put("quantity_each", m.quantityEach()));
        }
        return Json.object().put("movements", arr);
    }

    private static String balanceKey(String bucket, String skuId) {
        return bucket + "\u0000" + skuId;
    }

    private BigInteger balanceOf(String bucket, String skuId) {
        BigInteger v = balances.get(balanceKey(bucket, skuId));
        return v == null ? ZERO : v;
    }

    private void appendMovement(String movementId, String fromBucket, String toBucket, String skuId, BigInteger qtyEach) {
        balances.merge(balanceKey(fromBucket, skuId), qtyEach.negate(), BigInteger::add);
        balances.merge(balanceKey(toBucket, skuId), qtyEach, BigInteger::add);
        movements.add(new Movement(movementId, fromBucket, toBucket, skuId, qtyEach));
        movementIds.add(movementId);
    }

    private String uniqueMovementId(String base) {
        String id = base;
        int n = 1;
        while (movementIds.contains(id)) {
            id = base + "#" + n;
            n++;
        }
        return id;
    }

    // ---------- Part 3: store replenishment PO submission ----------

    private Json submitPo(Json req) {
        String poId = requireString(req, "po_id");
        String storeId = requireString(req, "store_id");

        String explicitDcId = null;
        Json dcValue = req.get("dc_id");
        if (dcValue != null && dcValue.kind != Json.Kind.NULL) {
            if (dcValue.kind != Json.Kind.STRING || dcValue.asString().trim().isEmpty()) {
                throw new ApiError("VALIDATION_ERROR", "dc_id must be a non-empty string");
            }
            explicitDcId = dcValue.asString();
        }

        boolean allowSplit = false;
        Json splitValue = req.get("allow_split");
        if (splitValue != null) {
            if (splitValue.kind != Json.Kind.BOOL) {
                throw new ApiError("VALIDATION_ERROR", "allow_split must be a boolean");
            }
            allowSplit = splitValue.asBoolean();
        }

        BigInteger unitPrice = requireInt(req, "unit_price");
        if (unitPrice.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "unit_price must be >= 0");
        }
        Json linesValue = req.get("lines");
        if (linesValue == null || linesValue.kind != Json.Kind.ARRAY) {
            throw new ApiError("VALIDATION_ERROR", "lines must be a non-empty array");
        }
        List<Json> rawLines = linesValue.items();
        if (rawLines.isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "lines must be a non-empty array");
        }
        if (pos.containsKey(poId)) {
            throw new ApiError("DUPLICATE_PO", "po_id already used: " + poId);
        }
        Store store = requireStore(storeId);
        Dc explicitDc = explicitDcId == null ? null : requireDc(explicitDcId);

        LinkedHashMap<String, LinkedHashMap<String, BigInteger>> bySkuSupplier = new LinkedHashMap<>();
        for (Json line : rawLines) {
            if (line == null || line.kind != Json.Kind.OBJECT) {
                throw new ApiError("VALIDATION_ERROR", "each line must be a JSON object");
            }
            String skuId = requireString(line, "sku_id");
            BigInteger quantity = requireInt(line, "quantity");
            if (quantity.signum() <= 0) {
                throw new ApiError("VALIDATION_ERROR", "line quantity must be > 0");
            }
            String unit = requireUnit(line);
            Sku sku = requireSku(skuId);
            PackConfig pack = resolveRequestPack(sku, line);
            BigInteger qtyEach = convertToEach(pack, quantity, unit);
            String lineSupplier = optionalSupplierId(line);
            if (lineSupplier == null) lineSupplier = sku.supplierId();
            bySkuSupplier.computeIfAbsent(skuId, k -> new LinkedHashMap<>())
                    .merge(lineSupplier, qtyEach, BigInteger::add);
        }
        LinkedHashMap<String, BigInteger> aggregated = skuTotals(bySkuSupplier);

        for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
            BigInteger mult = orderMultipleOf(e.getKey());
            if (e.getValue().mod(mult).signum() != 0) {
                throw new ApiError("ORDER_MULTIPLE_VIOLATION",
                        "quantity_each " + e.getValue() + " for sku " + e.getKey()
                                + " must be an exact multiple of order_multiple_each " + mult);
            }
        }

        String expiresAt = resolveExpiresAt(req);

        if (!allowSplit) {
            return submitPoAllOrNothing(poId, storeId, store, explicitDc, unitPrice, aggregated,
                    bySkuSupplier, expiresAt);
        }
        return submitPoWithSplit(poId, storeId, store, explicitDc, unitPrice, aggregated,
                bySkuSupplier, expiresAt);
    }

    private static LinkedHashMap<String, BigInteger> skuTotals(
            LinkedHashMap<String, LinkedHashMap<String, BigInteger>> bySkuSupplier) {
        LinkedHashMap<String, BigInteger> totals = new LinkedHashMap<>();
        for (Map.Entry<String, LinkedHashMap<String, BigInteger>> e : bySkuSupplier.entrySet()) {
            BigInteger sum = ZERO;
            for (BigInteger q : e.getValue().values()) {
                sum = sum.add(q);
            }
            totals.put(e.getKey(), sum);
        }
        return totals;
    }

    private static LinkedHashMap<String, BigInteger> costBySupplier(
            LinkedHashMap<String, LinkedHashMap<String, BigInteger>> bySkuSupplier, BigInteger unitPrice) {
        LinkedHashMap<String, BigInteger> costs = new LinkedHashMap<>();
        for (LinkedHashMap<String, BigInteger> inner : bySkuSupplier.values()) {
            for (Map.Entry<String, BigInteger> e : inner.entrySet()) {
                costs.merge(e.getKey(), e.getValue().multiply(unitPrice), BigInteger::add);
            }
        }
        return costs;
    }

    private static LinkedHashMap<String, LinkedHashMap<String, BigInteger>> copyBySkuSupplier(
            LinkedHashMap<String, LinkedHashMap<String, BigInteger>> src) {
        LinkedHashMap<String, LinkedHashMap<String, BigInteger>> copy = new LinkedHashMap<>();
        for (Map.Entry<String, LinkedHashMap<String, BigInteger>> e : src.entrySet()) {
            copy.put(e.getKey(), new LinkedHashMap<>(e.getValue()));
        }
        return copy;
    }

    private Json submitPoAllOrNothing(String poId, String storeId, Store store, Dc explicitDc,
                                      BigInteger unitPrice, LinkedHashMap<String, BigInteger> aggregated,
                                      LinkedHashMap<String, LinkedHashMap<String, BigInteger>> bySkuSupplier,
                                      String expiresAt) {
        String chosenDcId;
        if (explicitDc != null) {
            chosenDcId = explicitDc.id();
        } else {
            List<String> priority = storeDcAffinity.get(storeId);
            if (priority == null || priority.isEmpty()) {
                throw new ApiError("NO_AFFINITY_CONFIGURED", "store " + storeId + " has no dc affinity configured");
            }
            chosenDcId = null;
            for (String candidate : priority) {
                if (anyFrozen(candidate, aggregated.keySet())) continue;
                if (canFullyFulfill(candidate, aggregated)) {
                    chosenDcId = candidate;
                    break;
                }
            }
            if (chosenDcId == null) {
                throw new ApiError("NO_ELIGIBLE_DC", "no eligible dc can fulfill order for store " + storeId);
            }
        }

        for (String skuId : aggregated.keySet()) {
            if (isFrozen(chosenDcId, skuId)) {
                throw new ApiError("SKU_FROZEN", "location " + chosenDcId + "/" + skuId + " is frozen");
            }
        }

        BigInteger totalEach = ZERO;
        for (BigInteger q : aggregated.values()) {
            totalEach = totalEach.add(q);
        }
        BigInteger totalCost = totalEach.multiply(unitPrice);

        LinkedHashMap<String, BigInteger> supplierCosts = costBySupplier(bySkuSupplier, unitPrice);
        for (Map.Entry<String, BigInteger> e : supplierCosts.entrySet()) {
            requireCreditHeadroom(store, e.getKey(), e.getValue(), "order");
        }

        String availBucket = availableBucket(chosenDcId);
        String resBucket = reservedBucket(chosenDcId);
        for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
            if (balanceOf(availBucket, e.getKey()).compareTo(e.getValue()) < 0) {
                throw new ApiError("INSUFFICIENT_STOCK",
                        "insufficient available stock for sku " + e.getKey() + " in " + availBucket);
            }
        }

        // commit (all checks passed)
        List<PoLine> poLines = new ArrayList<>();
        for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
            poLines.add(new PoLine(e.getKey(), e.getValue()));
            String mid = uniqueMovementId("PO:" + poId + ":" + e.getKey());
            appendMovement(mid, availBucket, resBucket, e.getKey(), e.getValue());
        }
        for (Map.Entry<String, BigInteger> e : supplierCosts.entrySet()) {
            chargeSupplierCredit(store, e.getKey(), e.getValue());
        }
        PurchaseOrder po = new PurchaseOrder(poId, storeId, chosenDcId, totalCost, unitPrice, poLines, "RESERVED");
        po.expiresAt = expiresAt;
        po.chargedBySupplier.putAll(supplierCosts);
        po.supplierQuantities.putAll(copyBySkuSupplier(bySkuSupplier));
        pos.put(poId, po);
        appendOutboxEvent("PO_RESERVED", poId, storeId, chosenDcId, singleSkuOf(po), totalEach, totalCost);
        return poJson(po);
    }

    private Json submitPoWithSplit(String poId, String storeId, Store store, Dc explicitDc,
                                   BigInteger unitPrice, LinkedHashMap<String, BigInteger> aggregated,
                                   LinkedHashMap<String, LinkedHashMap<String, BigInteger>> bySkuSupplier,
                                   String expiresAt) {
        String chosenDcId;
        if (explicitDc != null) {
            chosenDcId = explicitDc.id();
        } else {
            List<String> priority = storeDcAffinity.get(storeId);
            if (priority == null || priority.isEmpty()) {
                throw new ApiError("NO_AFFINITY_CONFIGURED", "store " + storeId + " has no dc affinity configured");
            }
            chosenDcId = null;
            BigInteger bestFulfillment = null;
            for (String candidate : priority) {
                if (anyFrozen(candidate, aggregated.keySet())) continue;
                String availBucket = availableBucket(candidate);
                BigInteger fulfillment = ZERO;
                for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
                    BigInteger avail = balanceOf(availBucket, e.getKey());
                    if (avail.signum() < 0) avail = ZERO;
                    BigInteger raw = avail.min(e.getValue());
                    BigInteger mult = orderMultipleOf(e.getKey());
                    fulfillment = fulfillment.add(raw.divide(mult).multiply(mult));
                }
                if (bestFulfillment == null || fulfillment.compareTo(bestFulfillment) > 0) {
                    bestFulfillment = fulfillment;
                    chosenDcId = candidate;
                }
            }
            if (chosenDcId == null) {
                throw new ApiError("NO_ELIGIBLE_DC", "no eligible dc for order of store " + storeId);
            }
        }

        for (String skuId : aggregated.keySet()) {
            if (isFrozen(chosenDcId, skuId)) {
                throw new ApiError("SKU_FROZEN", "location " + chosenDcId + "/" + skuId + " is frozen");
            }
        }

        BigInteger totalRequested = ZERO;
        for (BigInteger q : aggregated.values()) {
            totalRequested = totalRequested.add(q);
        }
        BigInteger fullCost = totalRequested.multiply(unitPrice);
        LinkedHashMap<String, BigInteger> fullCostBySupplier = costBySupplier(bySkuSupplier, unitPrice);
        for (Map.Entry<String, BigInteger> e : fullCostBySupplier.entrySet()) {
            requireCreditHeadroom(store, e.getKey(), e.getValue(), "order");
        }

        String availBucket = availableBucket(chosenDcId);
        String resBucket = reservedBucket(chosenDcId);

        LinkedHashMap<String, BigInteger> immediate = new LinkedHashMap<>();
        LinkedHashMap<String, BigInteger> backordered = new LinkedHashMap<>();
        BigInteger immediateEach = ZERO;
        BigInteger backorderEach = ZERO;
        for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
            String skuId = e.getKey();
            BigInteger requested = e.getValue();
            BigInteger avail = balanceOf(availBucket, skuId);
            if (avail.signum() < 0) avail = ZERO;
            BigInteger mult = orderMultipleOf(skuId);
            BigInteger rawTake = avail.min(requested);
            BigInteger take = rawTake.divide(mult).multiply(mult);
            BigInteger shortfall = requested.subtract(take);
            if (take.signum() > 0) {
                immediate.put(skuId, take);
                immediateEach = immediateEach.add(take);
            }
            if (shortfall.signum() > 0) {
                backordered.put(skuId, shortfall);
                backorderEach = backorderEach.add(shortfall);
            }
        }

        BigInteger immediateCost = immediateEach.multiply(unitPrice);
        BigInteger backorderCost = backorderEach.multiply(unitPrice);

        LinkedHashMap<String, LinkedHashMap<String, BigInteger>> immediateBySkuSupplier = new LinkedHashMap<>();
        LinkedHashMap<String, LinkedHashMap<String, BigInteger>> backorderBySkuSupplier = new LinkedHashMap<>();
        LinkedHashMap<String, BigInteger> immediateCostBySupplier = new LinkedHashMap<>();
        for (Map.Entry<String, LinkedHashMap<String, BigInteger>> se : bySkuSupplier.entrySet()) {
            String skuId = se.getKey();
            BigInteger takeRemaining = immediate.getOrDefault(skuId, ZERO);
            for (Map.Entry<String, BigInteger> se2 : se.getValue().entrySet()) {
                String supplierId = se2.getKey();
                BigInteger requestedQty = se2.getValue();
                BigInteger imm = takeRemaining.min(requestedQty);
                takeRemaining = takeRemaining.subtract(imm);
                BigInteger back = requestedQty.subtract(imm);
                if (imm.signum() > 0) {
                    immediateBySkuSupplier.computeIfAbsent(skuId, k -> new LinkedHashMap<>())
                            .merge(supplierId, imm, BigInteger::add);
                    BigInteger cost = imm.multiply(unitPrice);
                    if (cost.signum() > 0) {
                        immediateCostBySupplier.merge(supplierId, cost, BigInteger::add);
                    }
                }
                if (back.signum() > 0) {
                    backorderBySkuSupplier.computeIfAbsent(skuId, k -> new LinkedHashMap<>())
                            .merge(supplierId, back, BigInteger::add);
                }
            }
        }

        // Full availability (no backorder): single RESERVED PO.
        if (backorderEach.signum() == 0) {
            List<PoLine> poLines = new ArrayList<>();
            for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
                poLines.add(new PoLine(e.getKey(), e.getValue()));
                String mid = uniqueMovementId("PO:" + poId + ":" + e.getKey());
                appendMovement(mid, availBucket, resBucket, e.getKey(), e.getValue());
            }
            for (Map.Entry<String, BigInteger> e : fullCostBySupplier.entrySet()) {
                chargeSupplierCredit(store, e.getKey(), e.getValue());
            }
            PurchaseOrder po = new PurchaseOrder(poId, storeId, chosenDcId, fullCost, unitPrice, poLines, "RESERVED");
            po.expiresAt = expiresAt;
            po.chargedBySupplier.putAll(fullCostBySupplier);
            po.supplierQuantities.putAll(copyBySkuSupplier(bySkuSupplier));
            pos.put(poId, po);
            appendOutboxEvent("PO_RESERVED", poId, storeId, chosenDcId, singleSkuOf(po),
                    totalRequested, fullCost);
            return poJson(po);
        }

        List<PoLine> requestedLines = new ArrayList<>();
        for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
            requestedLines.add(new PoLine(e.getKey(), e.getValue()));
        }

        // Zero availability (all backordered): single BACKORDERED PO, no ledger/credit effects.
        if (immediateEach.signum() == 0) {
            PurchaseOrder po = new PurchaseOrder(poId, storeId, chosenDcId, ZERO, unitPrice, requestedLines, "BACKORDERED");
            po.supplierQuantities.putAll(copyBySkuSupplier(bySkuSupplier));
            pos.put(poId, po);
            return poJson(po);
        }

        // Partial availability: split into child A (RESERVED) and child B (BACKORDERED).
        String childAId = poId + "-A";
        String childBId = poId + "-B";
        if (pos.containsKey(childAId) || pos.containsKey(childBId)) {
            throw new ApiError("DUPLICATE_PO", "child po_id already used for split of " + poId);
        }

        for (Map.Entry<String, BigInteger> e : immediate.entrySet()) {
            String mid = uniqueMovementId("PO:" + childAId + ":" + e.getKey());
            appendMovement(mid, availBucket, resBucket, e.getKey(), e.getValue());
        }
        for (Map.Entry<String, BigInteger> e : immediateCostBySupplier.entrySet()) {
            chargeSupplierCredit(store, e.getKey(), e.getValue());
        }

        List<PoLine> childALines = new ArrayList<>();
        for (Map.Entry<String, BigInteger> e : immediate.entrySet()) {
            childALines.add(new PoLine(e.getKey(), e.getValue()));
        }
        List<PoLine> childBLines = new ArrayList<>();
        for (Map.Entry<String, BigInteger> e : backordered.entrySet()) {
            childBLines.add(new PoLine(e.getKey(), e.getValue()));
        }

        PurchaseOrder childA = new PurchaseOrder(childAId, storeId, chosenDcId, immediateCost, unitPrice, childALines, "RESERVED");
        childA.expiresAt = expiresAt;
        childA.parentPoId = poId;
        childA.chargedBySupplier.putAll(immediateCostBySupplier);
        childA.supplierQuantities.putAll(copyBySkuSupplier(immediateBySkuSupplier));
        PurchaseOrder childB = new PurchaseOrder(childBId, storeId, chosenDcId, backorderCost, unitPrice, childBLines, "BACKORDERED");
        childB.parentPoId = poId;
        childB.supplierQuantities.putAll(copyBySkuSupplier(backorderBySkuSupplier));
        List<String> children = new ArrayList<>();
        children.add(childAId);
        children.add(childBId);
        PurchaseOrder root = new PurchaseOrder(poId, storeId, chosenDcId, immediateCost, unitPrice, requestedLines, "SPLIT", children);
        root.chargedBySupplier.putAll(immediateCostBySupplier);
        root.supplierQuantities.putAll(copyBySkuSupplier(bySkuSupplier));
        pos.put(childAId, childA);
        pos.put(childBId, childB);
        pos.put(poId, root);
        appendOutboxEvent("PO_RESERVED", childAId, storeId, chosenDcId, singleSkuOf(childA),
                immediateEach, immediateCost);
        return poJson(root);
    }

    private boolean canFullyFulfill(String dcId, LinkedHashMap<String, BigInteger> aggregated) {
        String availBucket = availableBucket(dcId);
        for (Map.Entry<String, BigInteger> e : aggregated.entrySet()) {
            if (balanceOf(availBucket, e.getKey()).compareTo(e.getValue()) < 0) return false;
        }
        return true;
    }

    private boolean anyFrozen(String dcId, Set<String> skuIds) {
        for (String skuId : skuIds) {
            if (isFrozen(dcId, skuId)) return true;
        }
        return false;
    }

    private Json getPo(Json req) {
        String poId = requireString(req, "po_id");
        PurchaseOrder po = pos.get(poId);
        if (po == null) throw new ApiError("NOT_FOUND", "po not found: " + poId);
        return poJson(po);
    }

    private static Json poJson(PurchaseOrder po) {
        Json lines = Json.array();
        for (PoLine l : po.lines) {
            lines.add(Json.object().put("sku_id", l.skuId()).put("quantity_each", l.quantityEach()));
        }
        Json obj = Json.object()
                .put("po_id", po.poId)
                .put("store_id", po.storeId)
                .put("dc_id", po.dcId)
                .put("status", po.status)
                .put("total_cost", po.totalCost)
                .put("lines", lines);
        if (po.children != null) {
            Json childArr = Json.array();
            for (String c : po.children) {
                childArr.add(Json.of(c));
            }
            obj.put("children", childArr);
        }
        if (po.stagedPoId != null) {
            obj.put("staged_po_id", po.stagedPoId);
        }
        if (po.remainingBackorderEach != null) {
            obj.put("remaining_backorder_each", po.remainingBackorderEach);
        }
        return obj;
    }

    // ---------- Part 4: inbound supplier receiving ----------

    private Json createSupplierPo(Json req) {
        String spoId = requireString(req, "spo_id");
        String supplierId = requireString(req, "supplier_id");
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        if (supplierPos.containsKey(spoId)) {
            throw new ApiError("DUPLICATE_SPO", "spo_id already used: " + spoId);
        }
        if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        Dc dc = requireDc(dcId);
        Sku sku = requireSku(skuId);
        PackConfig pack = requirePackForSupplier(sku, supplierId);
        BigInteger orderedEach = convertToEach(pack, quantity, unit);
        BigInteger moq = supplierMoqOf(skuId, supplierId);
        if (orderedEach.compareTo(moq) < 0) {
            throw new ApiError("MOQ_NOT_MET",
                    "ordered_each " + orderedEach + " is below moq_each " + moq
                            + " for sku " + skuId + " and supplier " + supplierId);
        }
        if (orderedEach.mod(pack.unitsPerCase()).signum() != 0) {
            throw new ApiError("CASE_MULTIPLE_VIOLATION",
                    "ordered_each " + orderedEach + " must be an exact multiple of units_per_case "
                            + pack.unitsPerCase() + " for sku " + skuId + " and supplier " + supplierId);
        }
        SupplierPo spo = new SupplierPo(spoId, supplierId, dc.id(), skuId, orderedEach, "CREATED");
        supplierPos.put(spoId, spo);
        return spoJson(spo);
    }

    private Json acknowledgeSupplierPo(Json req) {
        String spoId = requireString(req, "spo_id");
        SupplierPo spo = supplierPos.get(spoId);
        if (spo == null) throw new ApiError("NOT_FOUND", "supplier po not found: " + spoId);
        if (!"CREATED".equals(spo.status)) {
            throw new ApiError("INVALID_STATE", "supplier po " + spoId + " cannot be acknowledged from status " + spo.status);
        }
        spo.status = "ACKNOWLEDGED";
        return spoJson(spo);
    }

    private Json receiveSupplierGoods(Json req) {
        String grnId = requireString(req, "grn_id");
        String spoId = requireString(req, "spo_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        SupplierPo spo = supplierPos.get(spoId);
        if (spo == null) throw new ApiError("NOT_FOUND", "supplier po not found: " + spoId);
        if (grnIds.contains(grnId)) {
            throw new ApiError("DUPLICATE_GRN", "grn_id already used: " + grnId);
        }
        if (!"ACKNOWLEDGED".equals(spo.status) && !"PARTIALLY_RECEIVED".equals(spo.status)) {
            throw new ApiError("INVALID_STATE", "supplier po " + spoId + " is not receivable in status " + spo.status);
        }
        Sku sku = requireSku(spo.skuId);
        PackConfig pack = requirePackForSupplier(sku, spo.supplierId);
        BigInteger qtyEach = convertToEach(pack, quantity, unit);
        BigInteger newReceived = spo.receivedEach.add(qtyEach);
        if (newReceived.compareTo(spo.orderedEach) > 0) {
            throw new ApiError("OVER_RECEIPT", "receipt exceeds ordered quantity for supplier po " + spoId);
        }

        // commit (all checks passed)
        String mid = uniqueMovementId("GRN:" + grnId);
        appendMovement(mid, EXTERNAL_VENDOR, availableBucket(spo.dcId), spo.skuId, qtyEach);
        spo.receivedEach = newReceived;
        spo.status = newReceived.compareTo(spo.orderedEach) == 0 ? "RECEIVED" : "PARTIALLY_RECEIVED";
        grnIds.add(grnId);
        appendOutboxEvent("SPO_RECEIVED", spoId, null, spo.dcId, spo.skuId, qtyEach, ZERO);

        return Json.object()
                .put("grn_id", grnId)
                .put("spo_id", spoId)
                .put("dc_id", spo.dcId)
                .put("sku_id", spo.skuId)
                .put("received_each", qtyEach)
                .put("total_received_each", newReceived)
                .put("status", spo.status);
    }

    private static Json spoJson(SupplierPo spo) {
        return Json.object()
                .put("spo_id", spo.spoId)
                .put("supplier_id", spo.supplierId)
                .put("dc_id", spo.dcId)
                .put("sku_id", spo.skuId)
                .put("ordered_each", spo.orderedEach)
                .put("received_each", spo.receivedEach)
                .put("status", spo.status);
    }

    // ---------- Part 5: WMS dispatch ingestion & idempotency ----------

    private Json ingestWmsDispatch(Json req) {
        String eventId = requireString(req, "event_id");
        String idempotencyKey = requireString(req, "idempotency_key");
        String poId = requireString(req, "po_id");
        String shipmentId = requireString(req, "shipment_id");

        Json cached = dispatchCache.get("E:" + eventId);
        if (cached == null) cached = dispatchCache.get("I:" + idempotencyKey);
        if (cached != null) return cached;

        PurchaseOrder po = pos.get(poId);
        if (po == null) throw new ApiError("NOT_FOUND", "po not found: " + poId);

        if ("CANCELLED".equals(po.status)) {
            throw new ApiError("INVALID_STATE", "po " + poId + " is CANCELLED and cannot be dispatched");
        }
        if ("EXPIRED".equals(po.status)) {
            throw new ApiError("INVALID_STATE", "po " + poId + " is EXPIRED and cannot be dispatched");
        }

        // Out-of-order: a store receipt arrived before this dispatch.
        if ("RECEIPT_PENDING_DISPATCH".equals(po.status)) {
            if (po.pendingShipmentId == null || !po.pendingShipmentId.equals(shipmentId)) {
                throw new ApiError("SHIPMENT_MISMATCH",
                        "shipment_id " + shipmentId + " does not match pending receipt shipment for po " + poId);
            }
            String resBucket = reservedBucket(po.dcId);
            String storeBucket = storeOnHandBucket(po.storeId);
            BigInteger totalDispatched = ZERO;
            for (PoLine line : po.lines) {
                if (balanceOf(resBucket, line.skuId()).compareTo(line.quantityEach()) < 0) {
                    throw new ApiError("INSUFFICIENT_RESERVED",
                            "insufficient reserved stock for sku " + line.skuId() + " in " + resBucket);
                }
                totalDispatched = totalDispatched.add(line.quantityEach());
            }

            // commit (all checks passed): both legs, reserved -> in transit -> store on hand
            for (PoLine line : po.lines) {
                String mid1 = uniqueMovementId("DSP:" + eventId + ":" + line.skuId());
                appendMovement(mid1, resBucket, IN_TRANSIT, line.skuId(), line.quantityEach());
                String mid2 = uniqueMovementId("DSPRCV:" + eventId + ":" + line.skuId());
                appendMovement(mid2, IN_TRANSIT, storeBucket, line.skuId(), line.quantityEach());
            }
            po.shipmentId = shipmentId;
            po.status = "DELIVERED";

            Json data = Json.object()
                    .put("event_id", eventId)
                    .put("idempotency_key", idempotencyKey)
                    .put("po_id", poId)
                    .put("shipment_id", shipmentId)
                    .put("dc_id", po.dcId)
                    .put("status", "DELIVERED")
                    .put("total_dispatched_each", totalDispatched);
            appendOutboxEvent("PO_DISPATCHED", poId, po.storeId, po.dcId, singleSkuOf(po),
                    totalDispatched, po.totalCost);
            dispatchCache.put("E:" + eventId, data);
            dispatchCache.put("I:" + idempotencyKey, data);
            return data;
        }

        if ("STAGED".equals(po.status)) {
            // Cross-docked PO: staged stock ships straight to transit, never touching DC:<dc>:AVAILABLE.
            String stagingBucket = outboundStagingBucket(po.dcId);
            LinkedHashMap<String, BigInteger> needed = new LinkedHashMap<>();
            for (PoLine line : po.lines) {
                needed.merge(line.skuId(), line.quantityEach(), BigInteger::add);
            }
            BigInteger totalDispatched = ZERO;
            for (Map.Entry<String, BigInteger> e : needed.entrySet()) {
                if (balanceOf(stagingBucket, e.getKey()).compareTo(e.getValue()) < 0) {
                    throw new ApiError("INSUFFICIENT_STAGED",
                            "insufficient staged stock for sku " + e.getKey() + " in " + stagingBucket);
                }
                totalDispatched = totalDispatched.add(e.getValue());
            }

            // commit (all checks passed)
            for (PoLine line : po.lines) {
                String mid = uniqueMovementId("DSP:" + eventId + ":" + line.skuId());
                appendMovement(mid, stagingBucket, IN_TRANSIT, line.skuId(), line.quantityEach());
            }
            po.shipmentId = shipmentId;
            po.status = "DISPATCHED";

            Json data = Json.object()
                    .put("event_id", eventId)
                    .put("idempotency_key", idempotencyKey)
                    .put("po_id", poId)
                    .put("shipment_id", shipmentId)
                    .put("dc_id", po.dcId)
                    .put("status", "DISPATCHED")
                    .put("total_dispatched_each", totalDispatched);
            appendOutboxEvent("PO_DISPATCHED", poId, po.storeId, po.dcId, singleSkuOf(po),
                    totalDispatched, po.totalCost);
            dispatchCache.put("E:" + eventId, data);
            dispatchCache.put("I:" + idempotencyKey, data);
            return data;
        }

        if (!"RESERVED".equals(po.status)) {
            throw new ApiError("INVALID_STATE", "po " + poId + " is not RESERVED (status=" + po.status + ")");
        }

        String resBucket = reservedBucket(po.dcId);
        BigInteger totalDispatched = ZERO;
        for (PoLine line : po.lines) {
            if (balanceOf(resBucket, line.skuId()).compareTo(line.quantityEach()) < 0) {
                throw new ApiError("INSUFFICIENT_RESERVED",
                        "insufficient reserved stock for sku " + line.skuId() + " in " + resBucket);
            }
            totalDispatched = totalDispatched.add(line.quantityEach());
        }

        // commit (all checks passed)
        for (PoLine line : po.lines) {
            String mid = uniqueMovementId("DSP:" + eventId + ":" + line.skuId());
            appendMovement(mid, resBucket, IN_TRANSIT, line.skuId(), line.quantityEach());
        }
        po.shipmentId = shipmentId;
        po.status = "DISPATCHED";

        Json data = Json.object()
                .put("event_id", eventId)
                .put("idempotency_key", idempotencyKey)
                .put("po_id", poId)
                .put("shipment_id", shipmentId)
                .put("dc_id", po.dcId)
                .put("status", "DISPATCHED")
                .put("total_dispatched_each", totalDispatched);
        appendOutboxEvent("PO_DISPATCHED", poId, po.storeId, po.dcId, singleSkuOf(po),
                totalDispatched, po.totalCost);
        dispatchCache.put("E:" + eventId, data);
        dispatchCache.put("I:" + idempotencyKey, data);
        return data;
    }

    // ---------- Task 05 Part 1: store receipt ingestion (order independent) ----------

    private Json ingestStoreReceipt(Json req) {
        String eventId = requireString(req, "event_id");
        String idempotencyKey = requireString(req, "idempotency_key");
        String poId = requireString(req, "po_id");
        String shipmentId = requireString(req, "shipment_id");

        Json cached = storeReceiptCache.get("E:" + eventId);
        if (cached == null) cached = storeReceiptCache.get("I:" + idempotencyKey);
        if (cached != null) return cached;

        PurchaseOrder po = pos.get(poId);
        if (po == null) throw new ApiError("NOT_FOUND", "po not found: " + poId);

        BigInteger totalReceived = ZERO;
        for (PoLine line : po.lines) {
            totalReceived = totalReceived.add(line.quantityEach());
        }

        if ("DISPATCHED".equals(po.status)) {
            if (po.shipmentId == null || !po.shipmentId.equals(shipmentId)) {
                throw new ApiError("SHIPMENT_MISMATCH",
                        "shipment_id " + shipmentId + " does not match dispatched shipment for po " + poId);
            }
            LinkedHashMap<String, BigInteger> needed = new LinkedHashMap<>();
            for (PoLine line : po.lines) {
                needed.merge(line.skuId(), line.quantityEach(), BigInteger::add);
            }
            for (Map.Entry<String, BigInteger> e : needed.entrySet()) {
                if (balanceOf(IN_TRANSIT, e.getKey()).compareTo(e.getValue()) < 0) {
                    throw new ApiError("INSUFFICIENT_STOCK",
                            "insufficient " + IN_TRANSIT + " stock for sku " + e.getKey());
                }
            }

            // commit (all checks passed)
            String storeBucket = storeOnHandBucket(po.storeId);
            for (PoLine line : po.lines) {
                String mid = uniqueMovementId("RCV:" + eventId + ":" + line.skuId());
                appendMovement(mid, IN_TRANSIT, storeBucket, line.skuId(), line.quantityEach());
            }
            po.status = "DELIVERED";

            Json data = Json.object()
                    .put("event_id", eventId)
                    .put("idempotency_key", idempotencyKey)
                    .put("po_id", poId)
                    .put("shipment_id", shipmentId)
                    .put("store_id", po.storeId)
                    .put("status", "DELIVERED")
                    .put("total_received_each", totalReceived)
                    .put("anomaly", Json.nullValue());
            appendOutboxEvent("GOODS_RECEIVED", poId, po.storeId, po.dcId, singleSkuOf(po),
                    totalReceived, po.totalCost);
            storeReceiptCache.put("E:" + eventId, data);
            storeReceiptCache.put("I:" + idempotencyKey, data);
            return data;
        }

        if ("RESERVED".equals(po.status)) {
            // Defer the ledger legs until the matching dispatch arrives.
            po.pendingShipmentId = shipmentId;
            po.status = "RECEIPT_PENDING_DISPATCH";

            Json data = Json.object()
                    .put("event_id", eventId)
                    .put("idempotency_key", idempotencyKey)
                    .put("po_id", poId)
                    .put("shipment_id", shipmentId)
                    .put("store_id", po.storeId)
                    .put("status", "RECEIPT_PENDING_DISPATCH")
                    .put("total_received_each", totalReceived)
                    .put("anomaly", "OUT_OF_ORDER_RECEIPT");
            storeReceiptCache.put("E:" + eventId, data);
            storeReceiptCache.put("I:" + idempotencyKey, data);
            return data;
        }

        throw new ApiError("INVALID_STATE",
                "po " + poId + " cannot accept store receipt in status " + po.status);
    }

    // ---------- Task 05 Part 2: receipt discrepancies & RMA reverse logistics ----------

    private Json recordStoreDiscrepancyReceipt(Json req) {
        String receiptId = requireString(req, "receipt_id");
        String poId = requireString(req, "po_id");
        String skuId = requireString(req, "sku_id");
        BigInteger goodEach = requireInt(req, "good_each");
        if (goodEach.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "good_each must be >= 0");
        }
        BigInteger damagedEach = requireInt(req, "damaged_each");
        if (damagedEach.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "damaged_each must be >= 0");
        }
        if (discrepancyReceiptIds.contains(receiptId)) {
            throw new ApiError("DUPLICATE_RECEIPT", "receipt_id already used: " + receiptId);
        }
        requireSku(skuId);
        PurchaseOrder po = pos.get(poId);
        if (po == null) throw new ApiError("NOT_FOUND", "po not found: " + poId);
        if (!"DISPATCHED".equals(po.status)) {
            throw new ApiError("INVALID_STATE",
                    "po " + poId + " is not DISPATCHED (status=" + po.status + ")");
        }

        BigInteger shippedEach = null;
        for (PoLine line : po.lines) {
            if (!line.skuId().equals(skuId)) continue;
            shippedEach = shippedEach == null ? line.quantityEach() : shippedEach.add(line.quantityEach());
        }
        if (shippedEach == null) {
            throw new ApiError("SKU_NOT_IN_PO", "po " + poId + " has no line for sku " + skuId);
        }

        BigInteger received = goodEach.add(damagedEach);
        if (received.compareTo(shippedEach) > 0) {
            throw new ApiError("VALIDATION_ERROR",
                    "good_each + damaged_each exceeds shipped quantity for sku " + skuId);
        }
        BigInteger shortEach = shippedEach.subtract(received);
        BigInteger lossEach = damagedEach.add(shortEach);

        if (balanceOf(IN_TRANSIT, skuId).compareTo(shippedEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK",
                    "insufficient " + IN_TRANSIT + " stock for sku " + skuId);
        }

        // commit (all checks passed)
        String storeBucket = storeOnHandBucket(po.storeId);
        if (goodEach.signum() > 0) {
            String mid = uniqueMovementId("DISC:" + receiptId + ":GOOD");
            appendMovement(mid, IN_TRANSIT, storeBucket, skuId, goodEach);
        }
        if (lossEach.signum() > 0) {
            String mid = uniqueMovementId("DISC:" + receiptId + ":LOSS");
            appendMovement(mid, IN_TRANSIT, LOSS_UNSELLABLE, skuId, lossEach);
        }
        String status = lossEach.signum() > 0 ? "DELIVERED_WITH_DISCREPANCY" : "DELIVERED";
        po.status = status;
        discrepancyReceiptIds.add(receiptId);
        appendOutboxEvent("DISCREPANCY_RECORDED", poId, po.storeId, po.dcId, skuId,
                lossEach, lossEach.multiply(po.unitPrice));

        return Json.object()
                .put("receipt_id", receiptId)
                .put("po_id", poId)
                .put("store_id", po.storeId)
                .put("sku_id", skuId)
                .put("shipped_each", shippedEach)
                .put("good_each", goodEach)
                .put("damaged_each", damagedEach)
                .put("short_each", shortEach)
                .put("status", status);
    }

    private static Json rmaJson(Rma r) {
        return Json.object()
                .put("rma_id", r.rmaId)
                .put("store_id", r.storeId)
                .put("dc_id", r.dcId)
                .put("sku_id", r.skuId)
                .put("quantity_each", r.quantityEach)
                .put("total_credit", r.totalCredit)
                .put("reason", r.reason)
                .put("status", r.status);
    }

    private Json createRma(Json req) {
        String rmaId = requireString(req, "rma_id");
        String storeId = requireString(req, "store_id");
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        BigInteger unitCredit = requireInt(req, "unit_credit");
        if (unitCredit.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "unit_credit must be >= 0");
        }
        String reason = requireString(req, "reason");

        if (rmas.containsKey(rmaId)) {
            throw new ApiError("DUPLICATE_RMA", "rma_id already used: " + rmaId);
        }
        Store store = requireStore(storeId);
        Dc dc = requireDc(dcId);
        Sku sku = requireSku(skuId);
        BigInteger quantityEach = convertToEach(sku, quantity, unit);

        String storeBucket = storeOnHandBucket(store.id);
        if (balanceOf(storeBucket, skuId).compareTo(quantityEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK",
                    "insufficient stock in " + storeBucket + " for sku " + skuId);
        }

        // commit (all checks passed)
        String mid = uniqueMovementId("RMA:" + rmaId + ":CREATE");
        appendMovement(mid, storeBucket, dcQuarantineBucket(dc.id()), skuId, quantityEach);
        Rma rma = new Rma(rmaId, storeId, dcId, skuId, quantityEach, quantityEach.multiply(unitCredit),
                reason, "IN_QUARANTINE");
        rmas.put(rmaId, rma);
        appendOutboxEvent("RMA_CREATED", rmaId, storeId, dcId, skuId, quantityEach, rma.totalCredit);
        return rmaJson(rma);
    }

    private Json disposeRma(Json req) {
        String rmaId = requireString(req, "rma_id");
        String disposition = requireString(req, "disposition");
        if (!"RESTOCK".equals(disposition) && !"RETURN_TO_VENDOR".equals(disposition)) {
            throw new ApiError("VALIDATION_ERROR", "disposition must be one of RESTOCK, RETURN_TO_VENDOR");
        }
        Rma rma = rmas.get(rmaId);
        if (rma == null) {
            throw new ApiError("NOT_FOUND", "rma not found: " + rmaId);
        }
        if (!"IN_QUARANTINE".equals(rma.status)) {
            throw new ApiError("INVALID_STATE", "rma " + rmaId + " cannot be disposed from status " + rma.status);
        }
        String quarantineBucket = dcQuarantineBucket(rma.dcId);
        if ("RESTOCK".equals(disposition) && isFrozen(rma.dcId, rma.skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + rma.dcId + "/" + rma.skuId + " is frozen");
        }
        if (balanceOf(quarantineBucket, rma.skuId).compareTo(rma.quantityEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK",
                    "insufficient stock in " + quarantineBucket + " for sku " + rma.skuId);
        }

        // commit (all checks passed)
        if ("RESTOCK".equals(disposition)) {
            String mid = uniqueMovementId("RMA:" + rmaId + ":RESTOCK");
            appendMovement(mid, quarantineBucket, availableBucket(rma.dcId), rma.skuId, rma.quantityEach);
            rma.status = "RESTOCKED";
        } else {
            Sku sku = requireSku(rma.skuId);
            String mid = uniqueMovementId("RMA:" + rmaId + ":RETURN_TO_VENDOR");
            appendMovement(mid, quarantineBucket, vendorCreditBucket(sku.supplierId()), rma.skuId, rma.quantityEach);
            rma.status = "RETURNED_TO_VENDOR";
        }

        Store store = requireStore(rma.storeId);
        String supplierId = requireSku(rma.skuId).supplierId();
        refundSupplierCredit(store, supplierId, rma.totalCredit);
        BigInteger remaining = totalCreditUsed(store);
        appendOutboxEvent("RMA_DISPOSED", rmaId, rma.storeId, rma.dcId, rma.skuId,
                rma.quantityEach, rma.totalCredit);

        return rmaJson(rma).put("store_credit_used", remaining);
    }

    // ---------- Task 02 Part 1: drift, reconciliation, projection rebuild ----------

    private Json injectBalanceDrift(Json req) {
        String bucket = requireString(req, "bucket");
        String skuId = requireString(req, "sku_id");
        requireSku(skuId);
        BigInteger delta = requireInt(req, "delta_each");
        if (delta.signum() == 0) {
            throw new ApiError("VALIDATION_ERROR", "delta_each must be a non-zero integer");
        }
        balances.merge(balanceKey(bucket, skuId), delta, BigInteger::add);
        return Json.object()
                .put("bucket", bucket)
                .put("sku_id", skuId)
                .put("materialized_each", balanceOf(bucket, skuId));
    }

    private Json reconcileSku(Json req) {
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        requireDc(dcId);
        requireSku(skuId);

        String availBucket = availableBucket(dcId);
        String resBucket = reservedBucket(dcId);
        BigInteger availMaterialized = balanceOf(availBucket, skuId);
        BigInteger resMaterialized = balanceOf(resBucket, skuId);
        BigInteger availReplayed = replayBalance(availBucket, skuId);
        BigInteger resReplayed = replayBalance(resBucket, skuId);

        boolean drift = !availMaterialized.equals(availReplayed) || !resMaterialized.equals(resReplayed);
        if (drift) {
            frozenLocations.add(locationKey(dcId, skuId));
        }

        return Json.object()
                .put("dc_id", dcId)
                .put("sku_id", skuId)
                .put("drift_detected", Json.of(drift))
                .put("frozen", Json.of(isFrozen(dcId, skuId)))
                .put("available_materialized", availMaterialized)
                .put("available_replayed", availReplayed)
                .put("reserved_materialized", resMaterialized)
                .put("reserved_replayed", resReplayed);
    }

    private Json rebuildProjection(Json req) {
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        requireDc(dcId);
        requireSku(skuId);

        String availBucket = availableBucket(dcId);
        String resBucket = reservedBucket(dcId);
        BigInteger availReplayed = replayBalance(availBucket, skuId);
        BigInteger resReplayed = replayBalance(resBucket, skuId);

        balances.put(balanceKey(availBucket, skuId), availReplayed);
        balances.put(balanceKey(resBucket, skuId), resReplayed);
        frozenLocations.remove(locationKey(dcId, skuId));

        return Json.object()
                .put("dc_id", dcId)
                .put("sku_id", skuId)
                .put("frozen", Json.of(false))
                .put("available_each", availReplayed)
                .put("reserved_each", resReplayed);
    }

    private BigInteger replayBalance(String bucket, String skuId) {
        BigInteger total = ZERO;
        for (Movement m : movements) {
            if (!m.skuId().equals(skuId)) continue;
            if (m.toBucket().equals(bucket)) total = total.add(m.quantityEach());
            if (m.fromBucket().equals(bucket)) total = total.subtract(m.quantityEach());
        }
        return total;
    }

    private static String locationKey(String dcId, String skuId) {
        return dcId + "\u0000" + skuId;
    }

    private boolean isFrozen(String dcId, String skuId) {
        return frozenLocations.contains(locationKey(dcId, skuId));
    }

    // ---------- Task 02 Part 2: store to DC affinity ----------

    private Json setStoreDcAffinity(Json req) {
        String storeId = requireString(req, "store_id");
        requireStore(storeId);

        Json priorityValue = req.get("dc_priority");
        if (priorityValue == null || priorityValue.kind != Json.Kind.ARRAY) {
            throw new ApiError("VALIDATION_ERROR", "dc_priority must be a non-empty array of dc_id strings");
        }
        List<Json> items = priorityValue.items();
        if (items.isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "dc_priority must be a non-empty array of dc_id strings");
        }
        List<String> priority = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (Json item : items) {
            if (item == null || item.kind != Json.Kind.STRING || item.asString().trim().isEmpty()) {
                throw new ApiError("VALIDATION_ERROR", "dc_priority entries must be non-empty strings");
            }
            String candidate = item.asString();
            if (!seen.add(candidate)) {
                throw new ApiError("VALIDATION_ERROR", "dc_priority must contain unique dc_ids");
            }
            if (!dcs.containsKey(candidate)) {
                throw new ApiError("NOT_FOUND", "dc not found: " + candidate);
            }
            priority.add(candidate);
        }
        storeDcAffinity.put(storeId, priority);

        Json arr = Json.array();
        for (String d : priority) {
            arr.add(Json.of(d));
        }
        return Json.object().put("store_id", storeId).put("dc_priority", arr);
    }

    // ---------- Task 03 Part 1: inter-DC stock transfers ----------

    private static Json transferJson(DcTransfer t) {
        return Json.object()
                .put("transfer_id", t.transferId)
                .put("from_dc_id", t.fromDcId)
                .put("to_dc_id", t.toDcId)
                .put("sku_id", t.skuId)
                .put("quantity_each", t.quantityEach)
                .put("status", t.status);
    }

    private Json initiateDcTransfer(Json req) {
        String transferId = requireString(req, "transfer_id");
        String fromDcId = requireString(req, "from_dc_id");
        String toDcId = requireString(req, "to_dc_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        if (dcTransfers.containsKey(transferId)) {
            throw new ApiError("DUPLICATE_TRANSFER", "transfer_id already used: " + transferId);
        }
        Dc from = requireDc(fromDcId);
        Dc to = requireDc(toDcId);
        if (from.id().equals(to.id())) {
            throw new ApiError("VALIDATION_ERROR", "from_dc_id and to_dc_id must be distinct");
        }
        Sku sku = requireSku(skuId);
        BigInteger quantityEach = convertToEach(sku, quantity, unit);
        if (isFrozen(fromDcId, skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + fromDcId + "/" + skuId + " is frozen");
        }
        if (isFrozen(toDcId, skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + toDcId + "/" + skuId + " is frozen");
        }
        String fromBucket = availableBucket(fromDcId);
        if (balanceOf(fromBucket, skuId).compareTo(quantityEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK",
                    "insufficient stock in " + fromBucket + " for sku " + skuId);
        }

        // commit (all checks passed)
        String mid = uniqueMovementId("TRANSFER:" + transferId + ":INITIATE");
        appendMovement(mid, fromBucket, IN_TRANSIT_INTER_DC, skuId, quantityEach);
        DcTransfer t = new DcTransfer(transferId, fromDcId, toDcId, skuId, quantityEach, "IN_TRANSIT");
        dcTransfers.put(transferId, t);
        return transferJson(t);
    }

    private Json completeDcTransfer(Json req) {
        String transferId = requireString(req, "transfer_id");
        DcTransfer t = dcTransfers.get(transferId);
        if (t == null) {
            throw new ApiError("NOT_FOUND", "transfer not found: " + transferId);
        }
        if (!"IN_TRANSIT".equals(t.status)) {
            throw new ApiError("INVALID_STATE", "transfer " + transferId + " cannot be completed from status " + t.status);
        }
        if (isFrozen(t.toDcId, t.skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + t.toDcId + "/" + t.skuId + " is frozen");
        }
        if (balanceOf(IN_TRANSIT_INTER_DC, t.skuId).compareTo(t.quantityEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK",
                    "insufficient stock in " + IN_TRANSIT_INTER_DC + " for sku " + t.skuId);
        }

        // commit (all checks passed)
        String mid = uniqueMovementId("TRANSFER:" + transferId + ":COMPLETE");
        appendMovement(mid, IN_TRANSIT_INTER_DC, availableBucket(t.toDcId), t.skuId, t.quantityEach);
        t.status = "COMPLETED";
        return transferJson(t);
    }

    private Json getTransfer(Json req) {
        String transferId = requireString(req, "transfer_id");
        DcTransfer t = dcTransfers.get(transferId);
        if (t == null) {
            throw new ApiError("NOT_FOUND", "transfer not found: " + transferId);
        }
        return transferJson(t);
    }

    // ---------- Task 03 Part 2: priority fair-share allocation ----------

    private static int tierWeight(String tier) {
        switch (tier) {
            case "FLAGSHIP":
                return 3;
            case "STANDARD":
                return 2;
            case "OUTLET":
                return 1;
            default:
                throw new ApiError("VALIDATION_ERROR", "unknown store tier: " + tier);
        }
    }

    private Json allocateFairShare(Json req) {
        String allocationId = requireString(req, "allocation_id");
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        Json requestsValue = req.get("requests");
        if (requestsValue == null || requestsValue.kind != Json.Kind.ARRAY) {
            throw new ApiError("VALIDATION_ERROR", "requests must be a non-empty array");
        }
        List<Json> rawRequests = requestsValue.items();
        if (rawRequests.isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "requests must be a non-empty array");
        }
        if (allocationIds.contains(allocationId)) {
            throw new ApiError("DUPLICATE_ALLOCATION", "allocation_id already used: " + allocationId);
        }
        String expiresAt = resolveExpiresAt(req);
        Dc dc = requireDc(dcId);
        Sku sku = requireSku(skuId);
        if (isFrozen(dc.id(), skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + dc.id() + "/" + skuId + " is frozen");
        }

        int n = rawRequests.size();
        String[] storeIds = new String[n];
        String[] tiers = new String[n];
        BigInteger[] requested = new BigInteger[n];
        Set<String> seenStores = new HashSet<>();
        for (int i = 0; i < n; i++) {
            Json r = rawRequests.get(i);
            if (r == null || r.kind != Json.Kind.OBJECT) {
                throw new ApiError("VALIDATION_ERROR", "each request must be a JSON object");
            }
            String storeId = requireString(r, "store_id");
            BigInteger quantity = requireInt(r, "quantity");
            if (quantity.signum() <= 0) {
                throw new ApiError("VALIDATION_ERROR", "request quantity must be > 0");
            }
            String unit = requireUnit(r);
            Store store = requireStore(storeId);
            if (!seenStores.add(storeId)) {
                throw new ApiError("VALIDATION_ERROR", "duplicate store_id in requests: " + storeId);
            }
            storeIds[i] = storeId;
            tiers[i] = store.tier;
            requested[i] = convertToEach(sku, quantity, unit);
        }

        BigInteger mult = orderMultipleOf(skuId);
        BigInteger[] requestedUnits = new BigInteger[n];
        BigInteger totalRequestedUnits = ZERO;
        for (int i = 0; i < n; i++) {
            if (requested[i].mod(mult).signum() != 0) {
                throw new ApiError("ORDER_MULTIPLE_VIOLATION",
                        "requested_each " + requested[i] + " for store " + storeIds[i]
                                + " must be an exact multiple of order_multiple_each " + mult
                                + " for sku " + skuId);
            }
            requestedUnits[i] = requested[i].divide(mult);
            totalRequestedUnits = totalRequestedUnits.add(requestedUnits[i]);
        }

        String availBucket = availableBucket(dc.id());
        String resBucket = reservedBucket(dc.id());
        BigInteger available = balanceOf(availBucket, skuId);
        if (available.signum() < 0) available = ZERO;
        BigInteger poolUnits = available.divide(mult);

        BigInteger[] allocatedUnits = new BigInteger[n];
        for (int i = 0; i < n; i++) allocatedUnits[i] = ZERO;

        if (totalRequestedUnits.compareTo(poolUnits) <= 0) {
            for (int i = 0; i < n; i++) allocatedUnits[i] = requestedUnits[i];
        } else {
            BigInteger[] need = new BigInteger[n];
            for (int i = 0; i < n; i++) need[i] = requestedUnits[i];
            BigInteger pool = poolUnits;

            // Iterative weighted floor allocation over the currently unsatisfied stores (whole multiples).
            while (pool.signum() > 0) {
                int activeWeightSum = 0;
                for (int i = 0; i < n; i++) {
                    if (need[i].signum() > 0) activeWeightSum += tierWeight(tiers[i]);
                }
                if (activeWeightSum == 0) break;
                BigInteger snapshot = pool;
                boolean progressed = false;
                for (int i = 0; i < n; i++) {
                    if (need[i].signum() <= 0) continue;
                    BigInteger share = snapshot
                            .multiply(BigInteger.valueOf(tierWeight(tiers[i])))
                            .divide(BigInteger.valueOf(activeWeightSum));
                    BigInteger give = share.min(need[i]).min(pool);
                    if (give.signum() > 0) {
                        allocatedUnits[i] = allocatedUnits[i].add(give);
                        need[i] = need[i].subtract(give);
                        pool = pool.subtract(give);
                        progressed = true;
                    }
                }
                if (!progressed) break;
            }

            // Hand out any leftover multiple by (-tier_weight, store_id).
            while (pool.signum() > 0) {
                int best = -1;
                for (int i = 0; i < n; i++) {
                    if (need[i].signum() <= 0) continue;
                    if (best < 0) {
                        best = i;
                        continue;
                    }
                    int wi = tierWeight(tiers[i]);
                    int wb = tierWeight(tiers[best]);
                    if (wi > wb || (wi == wb && storeIds[i].compareTo(storeIds[best]) < 0)) {
                        best = i;
                    }
                }
                if (best < 0) break;
                allocatedUnits[best] = allocatedUnits[best].add(ONE);
                need[best] = need[best].subtract(ONE);
                pool = pool.subtract(ONE);
            }
        }

        BigInteger[] allocated = new BigInteger[n];
        for (int i = 0; i < n; i++) allocated[i] = allocatedUnits[i].multiply(mult);

        // commit (all checks passed)
        BigInteger totalAllocated = ZERO;
        Json allocationArray = Json.array();
        LinkedHashMap<String, BigInteger> allocatedByStore = new LinkedHashMap<>();
        for (int i = 0; i < n; i++) {
            if (allocated[i].signum() > 0) {
                String mid = uniqueMovementId("ALLOC:" + allocationId + ":" + storeIds[i]);
                appendMovement(mid, availBucket, resBucket, skuId, allocated[i]);
                totalAllocated = totalAllocated.add(allocated[i]);
                allocatedByStore.put(storeIds[i], allocated[i]);
            }
            allocationArray.add(Json.object()
                    .put("store_id", storeIds[i])
                    .put("tier", tiers[i])
                    .put("requested_each", requested[i])
                    .put("allocated_each", allocated[i]));
        }
        allocationIds.add(allocationId);
        Allocation allocation = new Allocation(allocationId, dc.id(), skuId, allocatedByStore,
                totalAllocated, "ACTIVE");
        allocation.expiresAt = expiresAt;
        allocations.put(allocationId, allocation);

        return Json.object()
                .put("allocation_id", allocationId)
                .put("dc_id", dc.id())
                .put("sku_id", skuId)
                .put("total_allocated_each", totalAllocated)
                .put("allocations", allocationArray);
    }

    // ---------- Task 04 Part 1: batch & FEFO lot management ----------

    private Json receiveLot(Json req) {
        String lotId = requireString(req, "lot_id");
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        String expiryDate = requireIsoDate(req, "expiry_date");
        if (lots.containsKey(lotId)) {
            throw new ApiError("DUPLICATE_LOT", "lot_id already used: " + lotId);
        }
        Dc dc = requireDc(dcId);
        Sku sku = requireSku(skuId);
        PackConfig pack = resolveRequestPack(sku, req);
        if (isFrozen(dc.id(), skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + dc.id() + "/" + skuId + " is frozen");
        }
        BigInteger qtyEach = convertToEach(pack, quantity, unit);

        // commit (all checks passed)
        String mid = uniqueMovementId("LOT:" + lotId);
        appendMovement(mid, EXTERNAL_VENDOR, availableBucket(dc.id()), skuId, qtyEach);
        Lot lot = new Lot(lotId, dc.id(), skuId, expiryDate, qtyEach);
        lots.put(lotId, lot);

        return Json.object()
                .put("lot_id", lot.lotId)
                .put("dc_id", lot.dcId)
                .put("sku_id", lot.skuId)
                .put("expiry_date", lot.expiryDate)
                .put("available_each", lot.availableEach)
                .put("reserved_each", ZERO)
                .put("expired_each", ZERO);
    }

    private Json reserveFefoPo(Json req) {
        String poId = requireString(req, "po_id");
        String storeId = requireString(req, "store_id");
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        BigInteger unitPrice = requireInt(req, "unit_price");
        if (unitPrice.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "unit_price must be >= 0");
        }
        String asOfDate = resolveAsOfDateOptional(req, true);
        String expiresAt = resolveExpiresAt(req);

        if (pos.containsKey(poId)) {
            throw new ApiError("DUPLICATE_PO", "po_id already used: " + poId);
        }
        Store store = requireStore(storeId);
        Dc dc = requireDc(dcId);
        Sku sku = requireSku(skuId);
        if (isFrozen(dc.id(), skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + dc.id() + "/" + skuId + " is frozen");
        }
        String supplierId = optionalSupplierId(req);
        if (supplierId == null) {
            supplierId = sku.supplierId();
        } else if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        BigInteger qtyEach = convertToEach(sku, quantity, unit);
        BigInteger mult = orderMultipleOf(skuId);
        if (qtyEach.mod(mult).signum() != 0) {
            throw new ApiError("ORDER_MULTIPLE_VIOLATION",
                    "quantity_each " + qtyEach + " for sku " + skuId
                            + " must be an exact multiple of order_multiple_each " + mult);
        }
        BigInteger totalCost = qtyEach.multiply(unitPrice);
        requireCreditHeadroom(store, supplierId, totalCost, "order");

        List<Lot> eligible = new ArrayList<>();
        for (Lot lot : lots.values()) {
            if (!lot.dcId.equals(dc.id()) || !lot.skuId.equals(skuId)) continue;
            if (lot.availableEach.signum() <= 0) continue;
            if (lot.expiryDate.compareTo(asOfDate) <= 0) continue;
            eligible.add(lot);
        }
        eligible.sort(Comparator.comparing((Lot l) -> l.expiryDate).thenComparing((Lot l) -> l.lotId));

        BigInteger totalEligible = ZERO;
        for (Lot lot : eligible) {
            totalEligible = totalEligible.add(lot.availableEach);
        }
        if (totalEligible.compareTo(qtyEach) < 0) {
            throw new ApiError("INSUFFICIENT_LOT_STOCK",
                    "insufficient non-expired lot stock for sku " + skuId + " at dc " + dc.id());
        }

        // Plan allocations before mutating anything.
        List<Lot> consumed = new ArrayList<>();
        List<BigInteger> takes = new ArrayList<>();
        BigInteger remaining = qtyEach;
        for (Lot lot : eligible) {
            if (remaining.signum() == 0) break;
            BigInteger take = lot.availableEach.min(remaining);
            if (take.signum() <= 0) continue;
            consumed.add(lot);
            takes.add(take);
            remaining = remaining.subtract(take);
        }

        // commit (all checks passed)
        String availBucket = availableBucket(dc.id());
        String resBucket = reservedBucket(dc.id());
        Json allocations = Json.array();
        for (int i = 0; i < consumed.size(); i++) {
            Lot lot = consumed.get(i);
            BigInteger take = takes.get(i);
            lot.availableEach = lot.availableEach.subtract(take);
            lot.reservedEach = lot.reservedEach.add(take);
            String mid = uniqueMovementId("FEFO:" + poId + ":" + lot.lotId);
            appendMovement(mid, availBucket, resBucket, skuId, take);
            allocations.add(Json.object()
                    .put("lot_id", lot.lotId)
                    .put("expiry_date", lot.expiryDate)
                    .put("quantity_each", take));
        }
        chargeSupplierCredit(store, supplierId, totalCost);
        List<PoLine> lines = new ArrayList<>();
        lines.add(new PoLine(skuId, qtyEach));
        PurchaseOrder po = new PurchaseOrder(poId, storeId, dc.id(), totalCost, unitPrice, lines, "RESERVED");
        po.expiresAt = expiresAt;
        po.chargedBySupplier.put(supplierId, totalCost);
        po.supplierQuantities.computeIfAbsent(skuId, k -> new LinkedHashMap<>()).put(supplierId, qtyEach);
        for (int i = 0; i < consumed.size(); i++) {
            po.lotAllocs.add(new LotAlloc(consumed.get(i).lotId, takes.get(i)));
        }
        pos.put(poId, po);
        appendOutboxEvent("PO_RESERVED", poId, storeId, dc.id(), skuId, qtyEach, totalCost);

        return Json.object()
                .put("po_id", poId)
                .put("store_id", storeId)
                .put("dc_id", dc.id())
                .put("sku_id", skuId)
                .put("status", "RESERVED")
                .put("total_cost", totalCost)
                .put("quantity_each", qtyEach)
                .put("lot_allocations", allocations);
    }

    private Json quarantineExpiredLots(Json req) {
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        String asOfDate = resolveAsOfDateOptional(req, true);
        Dc dc = requireDc(dcId);
        requireSku(skuId);

        List<Lot> expired = new ArrayList<>();
        for (Lot lot : lots.values()) {
            if (!lot.dcId.equals(dc.id()) || !lot.skuId.equals(skuId)) continue;
            if (lot.availableEach.signum() <= 0) continue;
            if (lot.expiryDate.compareTo(asOfDate) > 0) continue;
            expired.add(lot);
        }
        expired.sort(Comparator.comparing((Lot l) -> l.lotId));

        String availBucket = availableBucket(dc.id());
        BigInteger total = ZERO;
        Json quarantinedLots = Json.array();
        for (Lot lot : expired) {
            BigInteger moved = lot.availableEach;
            String mid = uniqueMovementId("QUAR:" + lot.lotId);
            appendMovement(mid, availBucket, LOSS_EXPIRED, skuId, moved);
            lot.availableEach = ZERO;
            lot.expiredEach = lot.expiredEach.add(moved);
            total = total.add(moved);
            quarantinedLots.add(Json.object()
                    .put("lot_id", lot.lotId)
                    .put("quarantined_each", moved));
        }

        return Json.object()
                .put("dc_id", dc.id())
                .put("sku_id", skuId)
                .put("as_of_date", asOfDate)
                .put("quarantined_each", total)
                .put("lots", quarantinedLots);
    }

    // ---------- Task 04 Part 2: cross-echelon ATP query ----------

    private Json getAtp(Json req) {
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        String asOfDate = resolveAsOfDateOptional(req, false);
        Dc dc = requireDc(dcId);
        requireSku(skuId);

        BigInteger available = nonExpiredAvailableEach(dc.id(), skuId, asOfDate);
        BigInteger reserved = balanceOf(reservedBucket(dc.id()), skuId);

        BigInteger inbound = inboundPoEach(dc.id(), skuId);
        BigInteger inTransitIn = inTransitInEach(dc.id(), skuId);
        BigInteger backordered = backorderedEach(dc.id(), skuId);

        BigInteger netAtp = available.add(inbound).add(inTransitIn).subtract(backordered);

        List<Lot> visible = new ArrayList<>();
        for (Lot lot : lots.values()) {
            if (!lot.dcId.equals(dc.id()) || !lot.skuId.equals(skuId)) continue;
            if (lot.availableEach.signum() <= 0) continue;
            if (asOfDate != null && lot.expiryDate.compareTo(asOfDate) <= 0) continue;
            visible.add(lot);
        }
        visible.sort(Comparator.comparing((Lot l) -> l.expiryDate).thenComparing((Lot l) -> l.lotId));
        Json lotArr = Json.array();
        for (Lot lot : visible) {
            lotArr.add(Json.object()
                    .put("lot_id", lot.lotId)
                    .put("expiry_date", lot.expiryDate)
                    .put("available_each", lot.availableEach));
        }

        return Json.object()
                .put("dc_id", dc.id())
                .put("sku_id", skuId)
                .put("available_each", available)
                .put("reserved_each", reserved)
                .put("inbound_po_each", inbound)
                .put("in_transit_in_each", inTransitIn)
                .put("backordered_each", backordered)
                .put("net_atp_each", netAtp)
                .put("lots", lotArr);
    }

    // ---------- Task 07: cross-docking ----------

    private BigInteger nonExpiredAvailableEach(String dcId, String skuId, String asOfDate) {
        BigInteger available = balanceOf(availableBucket(dcId), skuId);
        if (asOfDate != null) {
            for (Lot lot : lots.values()) {
                if (!lot.dcId.equals(dcId) || !lot.skuId.equals(skuId)) continue;
                if (lot.availableEach.signum() <= 0) continue;
                if (lot.expiryDate.compareTo(asOfDate) <= 0) {
                    available = available.subtract(lot.availableEach);
                }
            }
        }
        return available;
    }

    private BigInteger inboundPoEach(String dcId, String skuId) {
        BigInteger inbound = ZERO;
        for (SupplierPo spo : supplierPos.values()) {
            if (!spo.dcId.equals(dcId) || !spo.skuId.equals(skuId)) continue;
            if (!"CREATED".equals(spo.status)
                    && !"ACKNOWLEDGED".equals(spo.status)
                    && !"PARTIALLY_RECEIVED".equals(spo.status)) {
                continue;
            }
            inbound = inbound.add(spo.orderedEach.subtract(spo.receivedEach));
        }
        return inbound;
    }

    private BigInteger inTransitInEach(String dcId, String skuId) {
        BigInteger inTransitIn = ZERO;
        for (DcTransfer t : dcTransfers.values()) {
            if (!t.toDcId.equals(dcId) || !t.skuId.equals(skuId)) continue;
            if (!"IN_TRANSIT".equals(t.status)) continue;
            inTransitIn = inTransitIn.add(t.quantityEach);
        }
        return inTransitIn;
    }

    private BigInteger backorderedEach(String dcId, String skuId) {
        BigInteger backordered = ZERO;
        for (PurchaseOrder po : pos.values()) {
            if (!po.dcId.equals(dcId)) continue;
            if (!"BACKORDERED".equals(po.status)) continue;
            for (PoLine line : po.lines) {
                if (!line.skuId().equals(skuId)) continue;
                backordered = backordered.add(line.quantityEach());
            }
        }
        return backordered;
    }

    private Json receiveCrossDock(Json req) {
        String grnId = requireString(req, "grn_id");
        String spoId = requireString(req, "spo_id");
        String targetPoId = requireString(req, "target_po_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);

        SupplierPo spo = supplierPos.get(spoId);
        if (spo == null) throw new ApiError("NOT_FOUND", "supplier po not found: " + spoId);
        if (grnIds.contains(grnId)) {
            throw new ApiError("DUPLICATE_GRN", "grn_id already used: " + grnId);
        }
        if (!"ACKNOWLEDGED".equals(spo.status) && !"PARTIALLY_RECEIVED".equals(spo.status)) {
            throw new ApiError("INVALID_STATE",
                    "supplier po " + spoId + " is not receivable in status " + spo.status);
        }

        PurchaseOrder target = pos.get(targetPoId);
        if (target == null) throw new ApiError("NOT_FOUND", "po not found: " + targetPoId);
        if (!"BACKORDERED".equals(target.status)) {
            throw new ApiError("INVALID_STATE",
                    "po " + targetPoId + " is not BACKORDERED (status=" + target.status + ")");
        }
        if (!target.dcId.equals(spo.dcId)) {
            throw new ApiError("PO_LINE_MISMATCH",
                    "po " + targetPoId + " is not for dc " + spo.dcId);
        }
        PoLine match = null;
        int matchIndex = -1;
        int matchCount = 0;
        for (int i = 0; i < target.lines.size(); i++) {
            PoLine l = target.lines.get(i);
            if (!l.skuId().equals(spo.skuId)) continue;
            matchCount++;
            if (match == null) {
                match = l;
                matchIndex = i;
            }
        }
        if (matchCount == 0) {
            throw new ApiError("SKU_NOT_IN_PO", "po " + targetPoId + " has no line for sku " + spo.skuId);
        }
        if (matchCount > 1) {
            throw new ApiError("PO_LINE_MISMATCH",
                    "po " + targetPoId + " has multiple lines for sku " + spo.skuId);
        }
        if (isFrozen(spo.dcId, spo.skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + spo.dcId + "/" + spo.skuId + " is frozen");
        }

        Sku sku = requireSku(spo.skuId);
        PackConfig pack = requirePackForSupplier(sku, spo.supplierId);
        BigInteger qtyEach = convertToEach(pack, quantity, unit);

        BigInteger newReceived = spo.receivedEach.add(qtyEach);
        if (newReceived.compareTo(spo.orderedEach) > 0) {
            throw new ApiError("OVER_RECEIPT", "receipt exceeds ordered quantity for supplier po " + spoId);
        }
        BigInteger lineEach = match.quantityEach();
        if (qtyEach.compareTo(lineEach) > 0) {
            throw new ApiError("EXCEEDS_BACKORDER",
                    "quantity_each " + qtyEach + " exceeds backordered quantity " + lineEach
                            + " for po " + targetPoId);
        }

        Store store = requireStore(target.storeId);
        BigInteger unitPrice = target.unitPrice;
        String supplierId = spo.supplierId;
        BigInteger credit = qtyEach.multiply(unitPrice);
        requireCreditHeadroom(store, supplierId, credit, "cross-dock");

        boolean full = qtyEach.compareTo(lineEach) == 0;
        String childId = null;
        if (!full) {
            childId = targetPoId + "-CD-" + (target.crossDockSeq + 1);
            if (pos.containsKey(childId)) {
                throw new ApiError("DUPLICATE_PO", "cross-dock child po_id already used: " + childId);
            }
        }

        // commit (all checks passed): dock -> inbound dock -> outbound staging (never AVAILABLE)
        String mid1 = uniqueMovementId("XDOCK:" + grnId + ":INBOUND_DOCK");
        appendMovement(mid1, EXTERNAL_VENDOR, inboundDockBucket(spo.dcId), spo.skuId, qtyEach);
        String mid2 = uniqueMovementId("XDOCK:" + grnId + ":OUTBOUND_STAGING");
        appendMovement(mid2, inboundDockBucket(spo.dcId), outboundStagingBucket(spo.dcId), spo.skuId, qtyEach);
        grnIds.add(grnId);

        spo.receivedEach = newReceived;
        spo.status = newReceived.compareTo(spo.orderedEach) == 0 ? "RECEIVED" : "PARTIALLY_RECEIVED";
        chargeSupplierCredit(store, supplierId, credit);

        String stagedPoId;
        BigInteger remaining;
        if (full) {
            target.status = "STAGED";
            target.stagedPoId = targetPoId;
            target.remainingBackorderEach = ZERO;
            target.chargedBySupplier.merge(supplierId, credit, BigInteger::add);
            stagedPoId = targetPoId;
            remaining = ZERO;
        } else {
            remaining = lineEach.subtract(qtyEach);
            target.lines.set(matchIndex, new PoLine(spo.skuId, remaining));
            target.totalCost = target.totalCost.signum() > 0 ? remaining.multiply(unitPrice) : ZERO;
            target.stagedPoId = childId;
            target.remainingBackorderEach = remaining;
            target.crossDockSeq++;
            List<PoLine> childLines = new ArrayList<>();
            childLines.add(new PoLine(spo.skuId, qtyEach));
            PurchaseOrder child = new PurchaseOrder(childId, target.storeId, target.dcId, credit, unitPrice,
                    childLines, "STAGED");
            child.chargedBySupplier.merge(supplierId, credit, BigInteger::add);
            child.supplierQuantities.computeIfAbsent(spo.skuId, k -> new LinkedHashMap<>())
                    .merge(supplierId, qtyEach, BigInteger::add);
            pos.put(childId, child);
            stagedPoId = childId;
        }
        appendOutboxEvent("PO_STAGED", stagedPoId, target.storeId, spo.dcId, spo.skuId, qtyEach, credit);

        return Json.object()
                .put("grn_id", grnId)
                .put("spo_id", spoId)
                .put("dc_id", spo.dcId)
                .put("sku_id", spo.skuId)
                .put("target_po_id", targetPoId)
                .put("staged_po_id", stagedPoId)
                .put("staged_each", qtyEach)
                .put("remaining_backorder_each", remaining)
                .put("spo_status", spo.status);
    }

    private Json getCrossDockAtp(Json req) {
        String dcId = requireString(req, "dc_id");
        String skuId = requireString(req, "sku_id");
        String asOfDate = resolveAsOfDateOptional(req, true);
        Dc dc = requireDc(dcId);
        requireSku(skuId);

        BigInteger available = nonExpiredAvailableEach(dc.id(), skuId, asOfDate);
        BigInteger staged = balanceOf(outboundStagingBucket(dc.id()), skuId);
        BigInteger inboundDock = balanceOf(inboundDockBucket(dc.id()), skuId);
        BigInteger netAtp = available
                .add(inboundPoEach(dc.id(), skuId))
                .add(inTransitInEach(dc.id(), skuId))
                .subtract(backorderedEach(dc.id(), skuId));

        return Json.object()
                .put("dc_id", dc.id())
                .put("sku_id", skuId)
                .put("as_of_date", asOfDate)
                .put("available_each", available)
                .put("staged_each", staged)
                .put("inbound_dock_each", inboundDock)
                .put("net_atp_each", netAtp);
    }

    // ---------- Task 08 Part 1: PO cancellation, amendment & allocation release ----------

    private static boolean isCancellableLeafStatus(String status) {
        return "RESERVED".equals(status) || "STAGED".equals(status) || "BACKORDERED".equals(status);
    }

    private static boolean isCancellableStatus(String status) {
        return isCancellableLeafStatus(status)
                || "SPLIT".equals(status) || "PARTIALLY_CANCELLED".equals(status);
    }

    private Json cancelPo(Json req) {
        String poId = requireString(req, "po_id");
        requireString(req, "reason");
        PurchaseOrder po = pos.get(poId);
        if (po == null) throw new ApiError("NOT_FOUND", "po not found: " + poId);
        if ("CANCELLED".equals(po.status)) {
            throw new ApiError("ALREADY_CANCELLED", "po " + poId + " is already CANCELLED");
        }
        if (!isCancellableStatus(po.status)) {
            throw new ApiError("INVALID_STATE",
                    "po " + poId + " cannot be cancelled in status " + po.status);
        }

        ReleaseTotals totals = new ReleaseTotals();
        boolean hasChildren = po.children != null && !po.children.isEmpty();
        if (hasChildren) {
            // Validate every non-cancelled child before mutating anything (atomic cascade).
            List<PurchaseOrder> toCancel = new ArrayList<>();
            for (String childId : po.children) {
                PurchaseOrder child = pos.get(childId);
                if (child == null) continue;
                if ("CANCELLED".equals(child.status)) continue;
                boolean childHasChildren = child.children != null && !child.children.isEmpty();
                if (childHasChildren || !isCancellableLeafStatus(child.status)) {
                    throw new ApiError("INVALID_STATE",
                            "child po " + childId + " cannot be cancelled in status " + child.status);
                }
                toCancel.add(child);
            }
            for (PurchaseOrder child : toCancel) {
                ReleaseTotals childTotals = new ReleaseTotals();
                releaseLeafPo(child, childTotals);
                child.status = "CANCELLED";
                totals.releasedEach = totals.releasedEach.add(childTotals.releasedEach);
                totals.refundedCredit = totals.refundedCredit.add(childTotals.refundedCredit);
                appendOutboxEvent("PO_CANCELLED", child.poId, child.storeId, child.dcId,
                        singleSkuOf(child), childTotals.releasedEach, childTotals.refundedCredit);
            }
            po.status = "CANCELLED";
        } else {
            ReleaseTotals poTotals = new ReleaseTotals();
            releaseLeafPo(po, poTotals);
            po.status = "CANCELLED";
            totals.releasedEach = poTotals.releasedEach;
            totals.refundedCredit = poTotals.refundedCredit;
            appendOutboxEvent("PO_CANCELLED", po.poId, po.storeId, po.dcId,
                    singleSkuOf(po), poTotals.releasedEach, poTotals.refundedCredit);
            updateAncestorAfterCancel(po);
        }

        return Json.object()
                .put("po_id", poId)
                .put("status", "CANCELLED")
                .put("released_each", totals.releasedEach)
                .put("refunded_credit", totals.refundedCredit);
    }

    /** Applies full release semantics for a leaf PO (RESERVED / STAGED / BACKORDERED). */
    private void releaseLeafPo(PurchaseOrder po, ReleaseTotals totals) {
        switch (po.status) {
            case "RESERVED" -> {
                releaseReservedStock(po, totals);
                refundPoCredit(po, totals);
            }
            case "STAGED" -> {
                String staging = outboundStagingBucket(po.dcId);
                String avail = availableBucket(po.dcId);
                for (PoLine line : po.lines) {
                    if (line.quantityEach().signum() <= 0) continue;
                    String mid = uniqueMovementId("REL:" + po.poId + ":" + line.skuId());
                    appendMovement(mid, staging, avail, line.skuId(), line.quantityEach());
                    totals.releasedEach = totals.releasedEach.add(line.quantityEach());
                }
                refundPoCredit(po, totals);
            }
            case "BACKORDERED" -> {
                // no stock movement and no credit refund
            }
            default -> throw new ApiError("INVALID_STATE",
                    "po " + po.poId + " cannot be released from status " + po.status);
        }
    }

    /** Moves reserved stock back to available and restores any FEFO lot allocations. */
    private void releaseReservedStock(PurchaseOrder po, ReleaseTotals totals) {
        String res = reservedBucket(po.dcId);
        String avail = availableBucket(po.dcId);
        for (PoLine line : po.lines) {
            if (line.quantityEach().signum() <= 0) continue;
            String mid = uniqueMovementId("REL:" + po.poId + ":" + line.skuId());
            appendMovement(mid, res, avail, line.skuId(), line.quantityEach());
            totals.releasedEach = totals.releasedEach.add(line.quantityEach());
        }
        for (LotAlloc a : po.lotAllocs) {
            Lot lot = lots.get(a.lotId());
            if (lot == null) continue;
            BigInteger reserved = lot.reservedEach.subtract(a.quantityEach());
            if (reserved.signum() < 0) reserved = ZERO;
            lot.reservedEach = reserved;
            lot.availableEach = lot.availableEach.add(a.quantityEach());
        }
        po.lotAllocs.clear();
    }

    /** Refunds every supplier bucket that this PO was originally charged against. */
    private void refundPoCredit(PurchaseOrder po, ReleaseTotals totals) {
        Store store = stores.get(po.storeId);
        for (Map.Entry<String, BigInteger> e : po.chargedBySupplier.entrySet()) {
            BigInteger amount = e.getValue();
            if (amount == null || amount.signum() <= 0) continue;
            BigInteger refunded = store == null ? ZERO : refundSupplierCredit(store, e.getKey(), amount);
            totals.refundedCredit = totals.refundedCredit.add(refunded);
        }
        po.chargedBySupplier.clear();
    }

    /** Root of a SPLIT / PARTIALLY_CANCELLED tree follows its children. */
    private void updateAncestorAfterCancel(PurchaseOrder po) {
        if (po.parentPoId == null) return;
        PurchaseOrder root = pos.get(po.parentPoId);
        if (root == null) return;
        if (!"SPLIT".equals(root.status) && !"PARTIALLY_CANCELLED".equals(root.status)) return;
        boolean allCancelled = true;
        for (String childId : root.children) {
            PurchaseOrder child = pos.get(childId);
            if (child == null) continue;
            if (!"CANCELLED".equals(child.status)) {
                allCancelled = false;
                break;
            }
        }
        root.status = allCancelled ? "CANCELLED" : "PARTIALLY_CANCELLED";
    }

    /** Root of a SPLIT / PARTIALLY_CANCELLED tree after one of its children expires. */
    private void updateRootAfterExpiry(PurchaseOrder po) {
        if (po.parentPoId == null) return;
        PurchaseOrder root = pos.get(po.parentPoId);
        if (root == null) return;
        if (!"SPLIT".equals(root.status) && !"PARTIALLY_CANCELLED".equals(root.status)) return;
        boolean allExpired = true;
        boolean allCancelled = true;
        for (String childId : root.children) {
            PurchaseOrder child = pos.get(childId);
            if (child == null) continue;
            if (!"EXPIRED".equals(child.status)) allExpired = false;
            if (!"CANCELLED".equals(child.status)) allCancelled = false;
        }
        if (allExpired) {
            root.status = "EXPIRED";
        } else if (allCancelled) {
            root.status = "CANCELLED";
        } else {
            root.status = "PARTIALLY_CANCELLED";
        }
    }

    private Json amendPo(Json req) {
        String poId = requireString(req, "po_id");
        PurchaseOrder po = pos.get(poId);
        if (po == null) throw new ApiError("NOT_FOUND", "po not found: " + poId);
        boolean hasChildren = po.children != null && !po.children.isEmpty();
        if (hasChildren) {
            throw new ApiError("INVALID_STATE", "po " + poId + " is a split root and cannot be amended");
        }
        if (!"RESERVED".equals(po.status)) {
            throw new ApiError("INVALID_STATE",
                    "po " + poId + " cannot be amended in status " + po.status);
        }
        if (!po.lotAllocs.isEmpty()) {
            throw new ApiError("INVALID_STATE",
                    "po " + poId + " is a FEFO lot-allocated po and cannot be amended");
        }

        Json linesValue = req.get("lines");
        if (linesValue == null || linesValue.kind != Json.Kind.ARRAY) {
            throw new ApiError("VALIDATION_ERROR", "lines must be a non-empty array");
        }
        List<Json> rawLines = linesValue.items();
        if (rawLines.isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "lines must be a non-empty array");
        }

        LinkedHashMap<String, BigInteger> amended = new LinkedHashMap<>();
        for (Json line : rawLines) {
            if (line == null || line.kind != Json.Kind.OBJECT) {
                throw new ApiError("VALIDATION_ERROR", "each line must be a JSON object");
            }
            String skuId = requireString(line, "sku_id");
            BigInteger quantity = requireInt(line, "quantity");
            if (quantity.signum() <= 0) {
                throw new ApiError("VALIDATION_ERROR", "line quantity must be > 0");
            }
            String unit = requireUnit(line);
            Sku sku = requireSku(skuId);
            PackConfig pack = resolveRequestPack(sku, line);
            BigInteger qtyEach = convertToEach(pack, quantity, unit);
            amended.merge(skuId, qtyEach, BigInteger::add);
        }

        LinkedHashMap<String, BigInteger> existing = new LinkedHashMap<>();
        for (PoLine l : po.lines) {
            existing.merge(l.skuId(), l.quantityEach(), BigInteger::add);
        }
        for (String skuId : amended.keySet()) {
            if (!existing.containsKey(skuId)) {
                throw new ApiError("VALIDATION_ERROR",
                        "amendment cannot introduce new sku " + skuId + " to po " + poId);
            }
        }

        LinkedHashMap<String, BigInteger> resulting = new LinkedHashMap<>();
        for (Map.Entry<String, BigInteger> e : existing.entrySet()) {
            String skuId = e.getKey();
            BigInteger oldQty = e.getValue();
            BigInteger newQty = amended.containsKey(skuId) ? amended.get(skuId) : ZERO;
            if (newQty.compareTo(oldQty) > 0) {
                throw new ApiError("VALIDATION_ERROR",
                        "amendment cannot increase quantity for sku " + skuId
                                + " from " + oldQty + " to " + newQty);
            }
            resulting.put(skuId, newQty);
        }

        BigInteger totalNew = ZERO;
        BigInteger totalOld = ZERO;
        for (Map.Entry<String, BigInteger> e : resulting.entrySet()) {
            BigInteger qty = e.getValue();
            totalNew = totalNew.add(qty);
            totalOld = totalOld.add(existing.get(e.getKey()));
            if (qty.signum() > 0) {
                BigInteger mult = orderMultipleOf(e.getKey());
                if (qty.mod(mult).signum() != 0) {
                    throw new ApiError("ORDER_MULTIPLE_VIOLATION",
                            "quantity_each " + qty + " for sku " + e.getKey()
                                    + " must be an exact multiple of order_multiple_each " + mult);
                }
            }
        }
        if (totalNew.signum() == 0) {
            throw new ApiError("VALIDATION_ERROR", "amended po must keep at least one line with quantity > 0");
        }
        if (totalNew.compareTo(totalOld) >= 0) {
            throw new ApiError("VALIDATION_ERROR", "amendment must reduce at least one line");
        }

        // commit (all checks passed)
        String res = reservedBucket(po.dcId);
        String avail = availableBucket(po.dcId);
        BigInteger released = ZERO;
        for (Map.Entry<String, BigInteger> e : resulting.entrySet()) {
            String skuId = e.getKey();
            BigInteger oldQty = existing.get(skuId);
            BigInteger newQty = e.getValue();
            BigInteger delta = oldQty.subtract(newQty);
            if (delta.signum() > 0) {
                String mid = uniqueMovementId("AMEND:" + poId + ":" + skuId);
                appendMovement(mid, res, avail, skuId, delta);
                released = released.add(delta);
            }
        }

        ReleaseTotals totals = new ReleaseTotals();
        Store store = stores.get(po.storeId);
        LinkedHashMap<String, LinkedHashMap<String, BigInteger>> newSupplierQuantities = new LinkedHashMap<>();
        LinkedHashMap<String, BigInteger> releaseBySupplier = new LinkedHashMap<>();
        for (Map.Entry<String, BigInteger> e : resulting.entrySet()) {
            String skuId = e.getKey();
            BigInteger oldQty = existing.get(skuId);
            BigInteger newQty = e.getValue();
            LinkedHashMap<String, BigInteger> inner = po.supplierQuantities.get(skuId);
            if (inner == null || inner.isEmpty()) {
                Sku sku = requireSku(skuId);
                inner = new LinkedHashMap<>();
                inner.put(sku.supplierId(), oldQty);
            }
            LinkedHashMap<String, BigInteger> kept = new LinkedHashMap<>();
            BigInteger keepRemaining = newQty;
            for (Map.Entry<String, BigInteger> se : inner.entrySet()) {
                BigInteger q = se.getValue();
                BigInteger keep = keepRemaining.min(q);
                keepRemaining = keepRemaining.subtract(keep);
                BigInteger rel = q.subtract(keep);
                if (rel.signum() > 0) {
                    releaseBySupplier.merge(se.getKey(), rel, BigInteger::add);
                }
                if (keep.signum() > 0) {
                    kept.merge(se.getKey(), keep, BigInteger::add);
                }
            }
            if (!kept.isEmpty()) {
                newSupplierQuantities.put(skuId, kept);
            }
        }
        for (Map.Entry<String, BigInteger> e : releaseBySupplier.entrySet()) {
            String supplierId = e.getKey();
            BigInteger cost = e.getValue().multiply(po.unitPrice);
            if (cost.signum() <= 0) continue;
            BigInteger refunded = store == null ? ZERO : refundSupplierCredit(store, supplierId, cost);
            totals.refundedCredit = totals.refundedCredit.add(refunded);
            BigInteger charged = po.chargedBySupplier.getOrDefault(supplierId, ZERO).subtract(cost);
            if (charged.signum() <= 0) {
                po.chargedBySupplier.remove(supplierId);
            } else {
                po.chargedBySupplier.put(supplierId, charged);
            }
        }
        po.supplierQuantities.clear();
        po.supplierQuantities.putAll(newSupplierQuantities);

        List<PoLine> newLines = new ArrayList<>();
        BigInteger totalEach = ZERO;
        for (Map.Entry<String, BigInteger> e : resulting.entrySet()) {
            if (e.getValue().signum() <= 0) continue;
            newLines.add(new PoLine(e.getKey(), e.getValue()));
            totalEach = totalEach.add(e.getValue());
        }
        po.lines.clear();
        po.lines.addAll(newLines);
        po.totalCost = totalEach.multiply(po.unitPrice);
        appendOutboxEvent("PO_AMENDED", poId, po.storeId, po.dcId, singleSkuOf(po),
                released, totals.refundedCredit);

        Json lineArr = Json.array();
        for (PoLine l : po.lines) {
            lineArr.add(Json.object().put("sku_id", l.skuId()).put("quantity_each", l.quantityEach()));
        }

        return Json.object()
                .put("po_id", poId)
                .put("status", "RESERVED")
                .put("released_each", released)
                .put("refunded_credit", totals.refundedCredit)
                .put("total_cost", po.totalCost)
                .put("lines", lineArr);
    }

    private Json releaseAllocation(Json req) {
        String allocationId = requireString(req, "allocation_id");
        Allocation allocation = allocations.get(allocationId);
        if (allocation == null) {
            throw new ApiError("NOT_FOUND", "allocation not found: " + allocationId);
        }
        if (!"ACTIVE".equals(allocation.status)) {
            throw new ApiError("INVALID_STATE",
                    "allocation " + allocationId + " cannot be released from status " + allocation.status);
        }
        BigInteger released = releaseAllocationStock(allocation);
        allocation.status = "RELEASED";
        return Json.object()
                .put("allocation_id", allocationId)
                .put("dc_id", allocation.dcId)
                .put("sku_id", allocation.skuId)
                .put("released_each", released)
                .put("status", "RELEASED");
    }

    private BigInteger releaseAllocationStock(Allocation allocation) {
        String res = reservedBucket(allocation.dcId);
        String avail = availableBucket(allocation.dcId);
        BigInteger released = ZERO;
        for (Map.Entry<String, BigInteger> e : allocation.allocatedByStore.entrySet()) {
            if (e.getValue().signum() <= 0) continue;
            String mid = uniqueMovementId("RELALLOC:" + allocation.allocationId + ":" + e.getKey());
            appendMovement(mid, res, avail, allocation.skuId, e.getValue());
            released = released.add(e.getValue());
        }
        return released;
    }

    // ---------- Task 08 Part 2: business clock & reservation TTL ----------

    private Json setClock(Json req) {
        String now = requireIsoDate(req, "now");
        if (clockNow != null && now.compareTo(clockNow) < 0) {
            throw new ApiError("CLOCK_BACKWARDS",
                    "cannot move clock backwards from " + clockNow + " to " + now);
        }
        clockNow = now;
        return Json.object().put("now", clockNow);
    }

    private Json getClock(Json req) {
        return Json.object().put("now", clockNow == null ? Json.nullValue() : Json.of(clockNow));
    }

    private Json advanceClock(Json req) {
        if (clockNow == null) {
            throw new ApiError("CLOCK_NOT_SET", "business clock is not set");
        }
        String to = requireIsoDate(req, "to");
        if (to.compareTo(clockNow) < 0) {
            throw new ApiError("CLOCK_BACKWARDS",
                    "cannot move clock backwards from " + clockNow + " to " + to);
        }
        clockNow = to;

        List<Expiry> expiries = new ArrayList<>();
        for (PurchaseOrder po : pos.values()) {
            if (!"RESERVED".equals(po.status) || po.expiresAt == null) continue;
            if (po.expiresAt.compareTo(to) <= 0) {
                expiries.add(new Expiry(po.expiresAt, po.poId, po, null));
            }
        }
        for (Allocation a : allocations.values()) {
            if (!"ACTIVE".equals(a.status) || a.expiresAt == null) continue;
            if (a.expiresAt.compareTo(to) <= 0) {
                expiries.add(new Expiry(a.expiresAt, a.allocationId, null, a));
            }
        }
        expiries.sort(Comparator.comparing((Expiry e) -> e.expiresAt)
                .thenComparing(e -> e.id)
                .thenComparing(e -> e.po != null ? "PO" : "ALLOCATION"));

        ReleaseTotals totals = new ReleaseTotals();
        Json expiredIds = Json.array();
        for (Expiry e : expiries) {
            if (e.po != null) {
                ReleaseTotals poTotals = new ReleaseTotals();
                releaseReservedStock(e.po, poTotals);
                refundPoCredit(e.po, poTotals);
                e.po.status = "EXPIRED";
                updateRootAfterExpiry(e.po);
                totals.releasedEach = totals.releasedEach.add(poTotals.releasedEach);
                totals.refundedCredit = totals.refundedCredit.add(poTotals.refundedCredit);
                appendOutboxEvent("PO_EXPIRED", e.po.poId, e.po.storeId, e.po.dcId,
                        singleSkuOf(e.po), poTotals.releasedEach, poTotals.refundedCredit);
            } else {
                BigInteger released = releaseAllocationStock(e.allocation);
                totals.releasedEach = totals.releasedEach.add(released);
                e.allocation.status = "EXPIRED";
            }
            expiredIds.add(Json.of(e.id));
        }

        return Json.object()
                .put("now", to)
                .put("expired_ids", expiredIds)
                .put("released_each", totals.releasedEach)
                .put("refunded_credit", totals.refundedCredit);
    }

    /** Resolves the optional ttl_days field into an absolute expiry date (or null). */
    private String resolveExpiresAt(Json req) {
        Json v = req.get("ttl_days");
        if (v == null || v.kind == Json.Kind.NULL) return null;
        if (v.kind != Json.Kind.NUMBER || !v.isStrictInteger()) {
            throw new ApiError("VALIDATION_ERROR", "ttl_days must be an integer >= 1");
        }
        BigInteger ttl = v.bigInt();
        if (ttl.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "ttl_days must be >= 1");
        }
        if (clockNow == null) {
            throw new ApiError("CLOCK_NOT_SET", "ttl_days requires the business clock to be set");
        }
        long days;
        try {
            days = ttl.longValueExact();
        } catch (ArithmeticException e) {
            throw new ApiError("VALIDATION_ERROR", "ttl_days is out of range");
        }
        LocalDate base = LocalDate.parse(clockNow);
        return base.plusDays(days).toString();
    }

    /**
     * Resolves an optional as_of_date against the business clock. Explicit values always win.
     * When the flag is set, a missing value with no business clock is rejected.
     */
    private String resolveAsOfDateOptional(Json req, boolean required) {
        Json v = req.get("as_of_date");
        if (v != null && v.kind != Json.Kind.NULL) {
            if (v.kind != Json.Kind.STRING) {
                throw new ApiError("VALIDATION_ERROR", "as_of_date must be a YYYY-MM-DD date string");
            }
            return parseIsoDate(v.asString(), "as_of_date");
        }
        if (clockNow != null) return clockNow;
        if (required) {
            throw new ApiError("VALIDATION_ERROR",
                    "as_of_date is required when the business clock is not set");
        }
        return null;
    }

    // ---------- Task 09 Part 1: cross-cutting actor authorization ----------

    /** Parses the optional "actor" field; omitted or null defaults to SYSTEM. */
    private Actor parseActor(Json req) {
        Json v = req.get("actor");
        if (v == null || v.kind == Json.Kind.NULL) {
            return new Actor("SYSTEM", null);
        }
        if (v.kind != Json.Kind.OBJECT) {
            throw new ApiError("VALIDATION_ERROR", "actor must be a JSON object with type and id");
        }
        Json typeValue = v.get("type");
        if (typeValue == null || typeValue.kind != Json.Kind.STRING
                || !ACTOR_TYPES.contains(typeValue.asString())) {
            throw new ApiError("VALIDATION_ERROR",
                    "actor.type must be one of STORE, SUPPLIER, WMS, ADMIN, SYSTEM");
        }
        Json idValue = v.get("id");
        if (idValue == null || idValue.kind != Json.Kind.STRING || idValue.asString().trim().isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "actor.id must be a non-empty string");
        }
        return new Actor(typeValue.asString(), idValue.asString());
    }

    private void authorize(Actor actor, String op, Json req) {
        switch (actor.type()) {
            case "SYSTEM", "ADMIN" -> {
                // permitted on all mutating operations
            }
            case "WMS" -> {
                if (!WMS_OPS.contains(op)) throw forbidden(actor, op);
            }
            case "STORE" -> {
                if (!STORE_OPS.contains(op)) throw forbidden(actor, op);
                String targetStore = storeTargetOf(op, req);
                if (targetStore == null || !targetStore.equals(actor.id())) throw forbidden(actor, op);
            }
            case "SUPPLIER" -> {
                if (!SUPPLIER_OPS.contains(op)) throw forbidden(actor, op);
                String targetSupplier = supplierTargetOf(op, req);
                if (targetSupplier == null || !targetSupplier.equals(actor.id())) throw forbidden(actor, op);
            }
            default -> throw forbidden(actor, op);
        }
    }

    private static ApiError forbidden(Actor actor, String op) {
        return new ApiError("UNAUTHORIZED",
                "actor type " + actor.type() + (actor.id() == null ? "" : " (" + actor.id() + ")")
                        + " is not permitted to perform " + op);
    }

    /** Resolves the store a STORE actor must match for the given operation. */
    private String storeTargetOf(String op, Json req) {
        switch (op) {
            case "submit_po", "reserve_fefo_po", "create_rma", "report_store_consumption":
                return stringField(req, "store_id");
            case "cancel_po", "amend_po", "ingest_store_receipt": {
                String poId = stringField(req, "po_id");
                if (poId == null) return null;
                PurchaseOrder po = pos.get(poId);
                return po == null ? null : po.storeId;
            }
            default:
                return null;
        }
    }

    /** Resolves the supplier a SUPPLIER actor must match for the given operation. */
    private String supplierTargetOf(String op, Json req) {
        switch (op) {
            case "create_supplier_po", "vmi_replenish":
                return stringField(req, "supplier_id");
            case "acknowledge_supplier_po", "receive_supplier_goods", "receive_cross_dock": {
                String spoId = stringField(req, "spo_id");
                if (spoId == null) return null;
                SupplierPo spo = supplierPos.get(spoId);
                return spo == null ? null : spo.supplierId;
            }
            default:
                return null;
        }
    }

    private static String stringField(Json obj, String key) {
        Json v = obj.get(key);
        if (v == null || v.kind != Json.Kind.STRING) return null;
        return v.asString();
    }

    // ---------- Task 09 Part 2: vendor-managed inventory ----------

    private static String vmiKey(String supplierId, String storeId, String skuId) {
        return supplierId + "\u0000" + storeId + "\u0000" + skuId;
    }

    private static String consumptionKey(String storeId, String skuId) {
        return storeId + "\u0000" + skuId;
    }

    private static Json vmiConfigJson(VmiConfig cfg) {
        return Json.object()
                .put("supplier_id", cfg.supplierId())
                .put("store_id", cfg.storeId())
                .put("sku_id", cfg.skuId())
                .put("dc_id", cfg.dcId())
                .put("cover_days", cfg.coverDays())
                .put("unit_price", cfg.unitPrice());
    }

    private Json setVmiConfig(Json req) {
        String supplierId = requireString(req, "supplier_id");
        String storeId = requireString(req, "store_id");
        String skuId = requireString(req, "sku_id");
        String dcId = requireString(req, "dc_id");
        BigInteger coverDays = requireInt(req, "cover_days");
        if (coverDays.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "cover_days must be >= 1");
        }
        BigInteger unitPrice = requireInt(req, "unit_price");
        if (unitPrice.signum() < 0) {
            throw new ApiError("VALIDATION_ERROR", "unit_price must be >= 0");
        }

        Sku sku = requireSku(skuId);
        requirePackForSupplier(sku, supplierId);
        requireStore(storeId);
        requireDc(dcId);

        VmiConfig cfg = new VmiConfig(supplierId, storeId, skuId, dcId, coverDays, unitPrice);
        vmiConfigs.put(vmiKey(supplierId, storeId, skuId), cfg);
        return vmiConfigJson(cfg);
    }

    private Json reportStoreConsumption(Json req) {
        String storeId = requireString(req, "store_id");
        String skuId = requireString(req, "sku_id");
        BigInteger consumedEach = requireInt(req, "consumed_each");
        if (consumedEach.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "consumed_each must be > 0");
        }
        String day = requireIsoDate(req, "day");
        requireStore(storeId);
        requireSku(skuId);

        Map<String, BigInteger> byDay = storeConsumption.computeIfAbsent(
                consumptionKey(storeId, skuId), k -> new HashMap<>());
        BigInteger total = byDay.merge(day, consumedEach, BigInteger::add);

        return Json.object()
                .put("store_id", storeId)
                .put("sku_id", skuId)
                .put("day", day)
                .put("total_consumed_day_each", total);
    }

    private Json vmiReplenish(Json req) {
        String poId = requireString(req, "po_id");
        String supplierId = requireString(req, "supplier_id");
        String storeId = requireString(req, "store_id");
        String skuId = requireString(req, "sku_id");
        BigInteger quantity = requireInt(req, "quantity");
        if (quantity.signum() <= 0) {
            throw new ApiError("VALIDATION_ERROR", "quantity must be > 0");
        }
        String unit = requireUnit(req);
        String asOfDate = resolveAsOfDateOptional(req, true);

        if (pos.containsKey(poId)) {
            throw new ApiError("DUPLICATE_PO", "po_id already used: " + poId);
        }
        VmiConfig cfg = vmiConfigs.get(vmiKey(supplierId, storeId, skuId));
        if (cfg == null) {
            throw new ApiError("NOT_FOUND",
                    "no VMI config for supplier " + supplierId + ", store " + storeId + ", sku " + skuId);
        }
        Store store = requireStore(storeId);
        Sku sku = requireSku(skuId);
        PackConfig pack = requirePackForSupplier(sku, supplierId);
        BigInteger qtyEach = convertToEach(pack, quantity, unit);

        LocalDate asOf = LocalDate.parse(asOfDate);
        BigInteger trailing7d = ZERO;
        Map<String, BigInteger> byDay = storeConsumption.get(consumptionKey(storeId, skuId));
        if (byDay != null) {
            for (int i = 0; i < 7; i++) {
                BigInteger v = byDay.get(asOf.minusDays(i).toString());
                if (v != null) trailing7d = trailing7d.add(v);
            }
        }
        BigInteger maxReplenishEach = trailing7d.multiply(cfg.coverDays()).divide(BigInteger.valueOf(7));
        if (qtyEach.compareTo(maxReplenishEach) > 0) {
            throw new ApiError("VMI_CAP_EXCEEDED",
                    "quantity_each " + qtyEach + " exceeds max_replenish_each " + maxReplenishEach);
        }
        BigInteger mult = orderMultipleOf(skuId);
        if (qtyEach.mod(mult).signum() != 0) {
            throw new ApiError("ORDER_MULTIPLE_VIOLATION",
                    "quantity_each " + qtyEach + " for sku " + skuId
                            + " must be an exact multiple of order_multiple_each " + mult);
        }
        String dcId = cfg.dcId();
        if (isFrozen(dcId, skuId)) {
            throw new ApiError("SKU_FROZEN", "location " + dcId + "/" + skuId + " is frozen");
        }
        String availBucket = availableBucket(dcId);
        String resBucket = reservedBucket(dcId);
        if (balanceOf(availBucket, skuId).compareTo(qtyEach) < 0) {
            throw new ApiError("INSUFFICIENT_STOCK",
                    "insufficient stock in " + availBucket + " for sku " + skuId);
        }
        BigInteger totalCost = qtyEach.multiply(cfg.unitPrice());
        requireCreditHeadroom(store, supplierId, totalCost, "VMI replenishment");

        // commit (all checks passed)
        String mid = uniqueMovementId("VMI:" + poId + ":" + skuId);
        appendMovement(mid, availBucket, resBucket, skuId, qtyEach);
        chargeSupplierCredit(store, supplierId, totalCost);
        List<PoLine> lines = new ArrayList<>();
        lines.add(new PoLine(skuId, qtyEach));
        PurchaseOrder po = new PurchaseOrder(poId, storeId, dcId, totalCost, cfg.unitPrice(), lines, "RESERVED");
        po.chargedBySupplier.put(supplierId, totalCost);
        po.supplierQuantities.computeIfAbsent(skuId, k -> new LinkedHashMap<>()).put(supplierId, qtyEach);
        pos.put(poId, po);
        appendOutboxEvent("PO_RESERVED", poId, storeId, dcId, skuId, qtyEach, totalCost);

        return Json.object()
                .put("po_id", poId)
                .put("supplier_id", supplierId)
                .put("store_id", storeId)
                .put("dc_id", dcId)
                .put("sku_id", skuId)
                .put("quantity_each", qtyEach)
                .put("total_cost", totalCost)
                .put("max_replenish_each", maxReplenishEach)
                .put("status", "RESERVED");
    }

    // ---------- Task 11: event outbox & settlement accruals ----------

    private void appendOutboxEvent(String eventType, String entityId, String storeId, String dcId,
                                   String skuId, BigInteger quantityEach, BigInteger amount) {
        long seq = outboxLastSeq + 1;
        outboxLastSeq = seq;
        outbox.add(new OutboxEvent(seq, eventType, entityId, storeId, dcId, skuId,
                quantityEach == null ? ZERO : quantityEach,
                amount == null ? ZERO : amount));
    }

    /** Single sku of a PO, or null when the PO spans zero or multiple skus. */
    private static String singleSkuOf(PurchaseOrder po) {
        String only = null;
        for (PoLine line : po.lines) {
            if (only == null) {
                only = line.skuId();
            } else if (!only.equals(line.skuId())) {
                return null;
            }
        }
        return only;
    }

    private static Json nullableString(String s) {
        return s == null ? Json.nullValue() : Json.of(s);
    }

    private static Json outboxEventJson(OutboxEvent e) {
        return Json.object()
                .put("seq", e.seq())
                .put("event_type", e.eventType())
                .put("entity_id", nullableString(e.entityId()))
                .put("store_id", nullableString(e.storeId()))
                .put("dc_id", nullableString(e.dcId()))
                .put("sku_id", nullableString(e.skuId()))
                .put("quantity_each", e.quantityEach())
                .put("amount", e.amount());
    }

    private Json getOutbox(Json req) {
        BigInteger afterSeq = ZERO;
        if (req.has("after_seq")) {
            afterSeq = requireInt(req, "after_seq");
            if (afterSeq.signum() < 0) {
                throw new ApiError("VALIDATION_ERROR", "after_seq must be >= 0");
            }
        }
        BigInteger limit = BigInteger.valueOf(100);
        if (req.has("limit")) {
            limit = requireInt(req, "limit");
            if (limit.signum() <= 0) {
                throw new ApiError("VALIDATION_ERROR", "limit must be >= 1");
            }
        }

        Json events = Json.array();
        BigInteger count = ZERO;
        for (OutboxEvent e : outbox) {
            if (BigInteger.valueOf(e.seq()).compareTo(afterSeq) <= 0) continue;
            if (count.compareTo(limit) >= 0) break;
            events.add(outboxEventJson(e));
            count = count.add(ONE);
        }

        return Json.object()
                .put("events", events)
                .put("last_seq", outboxLastSeq)
                .put("acked_seq", outboxAckedSeq);
    }

    private Json ackOutbox(Json req) {
        BigInteger seq = requireStrictInt(req, "seq");
        BigInteger last = BigInteger.valueOf(outboxLastSeq);
        BigInteger acked = BigInteger.valueOf(outboxAckedSeq);
        if (seq.compareTo(acked) < 0 || seq.compareTo(last) > 0) {
            throw new ApiError("VALIDATION_ERROR",
                    "seq must satisfy acked_seq <= seq <= last_seq (" + acked + " <= seq <= " + last + ")");
        }
        outboxAckedSeq = seq.longValue();
        return Json.object().put("acked_seq", outboxAckedSeq);
    }

    private Json getSettlement(Json req) {
        String storeId = requireString(req, "store_id");
        requireStore(storeId);

        BigInteger dispatchedCost = ZERO;
        BigInteger rmaCredits = ZERO;
        BigInteger discrepancyCredits = ZERO;
        for (OutboxEvent e : outbox) {
            if (!storeId.equals(e.storeId())) continue;
            switch (e.eventType()) {
                case "PO_DISPATCHED" -> dispatchedCost = dispatchedCost.add(e.amount());
                case "RMA_DISPOSED" -> rmaCredits = rmaCredits.add(e.amount());
                case "DISCREPANCY_RECORDED" -> discrepancyCredits = discrepancyCredits.add(e.amount());
                default -> {
                }
            }
        }
        BigInteger netPayable = dispatchedCost.subtract(rmaCredits).subtract(discrepancyCredits);
        return Json.object()
                .put("store_id", storeId)
                .put("dispatched_cost", dispatchedCost)
                .put("rma_credits", rmaCredits)
                .put("discrepancy_credits", discrepancyCredits)
                .put("net_payable", netPayable);
    }

    /** Strict integer field accessor (rejects floats, strings, booleans, null). */
    private static BigInteger requireStrictInt(Json obj, String key) {
        return requireInt(obj, key);
    }

    // ---------- bucket naming ----------

    private static String availableBucket(String dcId) {
        return "DC:" + dcId + ":AVAILABLE";
    }

    private static String reservedBucket(String dcId) {
        return "DC:" + dcId + ":RESERVED";
    }

    private static String storeOnHandBucket(String storeId) {
        return "STORE:" + storeId + ":ON_HAND";
    }

    private static String dcQuarantineBucket(String dcId) {
        return "DC:" + dcId + ":QUARANTINE";
    }

    private static String vendorCreditBucket(String supplierId) {
        return "VENDOR_CREDIT:" + supplierId;
    }

    private static String inboundDockBucket(String dcId) {
        return "DC:" + dcId + ":INBOUND_DOCK";
    }

    private static String outboundStagingBucket(String dcId) {
        return "DC:" + dcId + ":OUTBOUND_STAGING";
    }

    // ---------- validation helpers ----------

    private static String requireString(Json obj, String key) {
        Json v = obj.get(key);
        if (v == null || v.kind != Json.Kind.STRING) {
            throw new ApiError("VALIDATION_ERROR", key + " must be a non-empty string");
        }
        String s = v.asString();
        if (s.trim().isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", key + " must be a non-empty string");
        }
        return s;
    }

    private static BigInteger requireInt(Json obj, String key) {
        Json v = obj.get(key);
        if (v == null || v.kind != Json.Kind.NUMBER || !v.isStrictInteger()) {
            throw new ApiError("VALIDATION_ERROR", key + " must be an integer");
        }
        return v.bigInt();
    }

    private static String requireIsoDate(Json obj, String key) {
        Json v = obj.get(key);
        if (v == null || v.kind != Json.Kind.STRING) {
            throw new ApiError("VALIDATION_ERROR", key + " must be a YYYY-MM-DD date string");
        }
        return parseIsoDate(v.asString(), key);
    }

    private static String parseIsoDate(String s, String key) {
        if (s == null || s.length() != 10 || s.charAt(4) != '-' || s.charAt(7) != '-') {
            throw new ApiError("VALIDATION_ERROR", key + " must be a valid YYYY-MM-DD date");
        }
        for (int i = 0; i < 10; i++) {
            if (i == 4 || i == 7) continue;
            char c = s.charAt(i);
            if (c < '0' || c > '9') {
                throw new ApiError("VALIDATION_ERROR", key + " must be a valid YYYY-MM-DD date");
            }
        }
        int year = Integer.parseInt(s.substring(0, 4));
        int month = Integer.parseInt(s.substring(5, 7));
        int day = Integer.parseInt(s.substring(8, 10));
        try {
            LocalDate.of(year, month, day);
        } catch (DateTimeException e) {
            throw new ApiError("VALIDATION_ERROR", key + " is not a valid calendar date: " + s);
        }
        return s;
    }

    private static String requireUnit(Json obj) {
        Json v = obj.get("unit");
        if (v == null || v.kind != Json.Kind.STRING) {
            throw new ApiError("VALIDATION_ERROR", "unit must be one of EACH, CASE, PALLET");
        }
        String u = v.asString();
        if (!u.equals("EACH") && !u.equals("CASE") && !u.equals("PALLET")) {
            throw new ApiError("VALIDATION_ERROR", "unit must be one of EACH, CASE, PALLET");
        }
        return u;
    }

    private Dc requireDc(String dcId) {
        Dc d = dcs.get(dcId);
        if (d == null) throw new ApiError("NOT_FOUND", "dc not found: " + dcId);
        return d;
    }

    private Sku requireSku(String skuId) {
        Sku s = skus.get(skuId);
        if (s == null) throw new ApiError("NOT_FOUND", "sku not found: " + skuId);
        return s;
    }

    private Store requireStore(String storeId) {
        Store s = stores.get(storeId);
        if (s == null) throw new ApiError("NOT_FOUND", "store not found: " + storeId);
        return s;
    }

    // ---------- Task 06 helpers ----------

    private static String packKey(String skuId, String supplierId) {
        return skuId + "\u0000" + supplierId;
    }

    private static PackConfig defaultPack(Sku sku) {
        return new PackConfig(sku.unitsPerCase(), sku.casesPerPallet());
    }

    private static String optionalSupplierId(Json obj) {
        Json v = obj.get("supplier_id");
        if (v == null || v.kind == Json.Kind.NULL) return null;
        if (v.kind != Json.Kind.STRING || v.asString().trim().isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "supplier_id must be a non-empty string");
        }
        return v.asString();
    }

    private PackConfig requirePackForSupplier(Sku sku, String supplierId) {
        if (supplierId == null || supplierId.trim().isEmpty()) {
            throw new ApiError("VALIDATION_ERROR", "supplier_id must be a non-empty string");
        }
        if (!suppliers.containsKey(supplierId)) {
            throw new ApiError("NOT_FOUND", "supplier not found: " + supplierId);
        }
        if (supplierId.equals(sku.supplierId())) {
            return defaultPack(sku);
        }
        VendorPack vp = vendorPacks.get(packKey(sku.id(), supplierId));
        if (vp == null) {
            throw new ApiError("SUPPLIER_MISMATCH",
                    "supplier " + supplierId + " has no pack configuration for sku " + sku.id());
        }
        return new PackConfig(vp.unitsPerCase(), vp.casesPerPallet());
    }

    private PackConfig resolveRequestPack(Sku sku, Json obj) {
        String supplierId = optionalSupplierId(obj);
        if (supplierId == null) return defaultPack(sku);
        return requirePackForSupplier(sku, supplierId);
    }

    private BigInteger orderMultipleOf(String skuId) {
        BigInteger v = skuOrderMultiples.get(skuId);
        return v == null ? ONE : v;
    }

    private BigInteger supplierMoqOf(String skuId, String supplierId) {
        Map<String, BigInteger> m = supplierMoqs.get(skuId);
        if (m == null) return ONE;
        BigInteger v = m.get(supplierId);
        return v == null ? ONE : v;
    }

    private Json supplierMoqsJson(String skuId) {
        Json obj = Json.object();
        Map<String, BigInteger> m = supplierMoqs.get(skuId);
        if (m != null) {
            for (Map.Entry<String, BigInteger> e : m.entrySet()) {
                obj.put(e.getKey(), e.getValue());
            }
        }
        return obj;
    }

    private static BigInteger convertToEach(Sku sku, BigInteger quantity, String unit) {
        return convertToEach(defaultPack(sku), quantity, unit);
    }

    private static BigInteger convertToEach(PackConfig pack, BigInteger quantity, String unit) {
        switch (unit) {
            case "EACH":
                return quantity;
            case "CASE":
                return quantity.multiply(pack.unitsPerCase());
            case "PALLET":
                return quantity.multiply(pack.casesPerPallet()).multiply(pack.unitsPerCase());
            default:
                throw new ApiError("VALIDATION_ERROR", "unit must be one of EACH, CASE, PALLET");
        }
    }
}
