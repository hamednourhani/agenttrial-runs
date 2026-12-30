import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

public class Main {

    public static void main(String[] args) throws Exception {
        Engine engine = new Engine();
        BufferedReader reader = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        BufferedWriter writer = new BufferedWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8));
        String line;
        while ((line = reader.readLine()) != null) {
            if (line.trim().isEmpty()) {
                continue;
            }
            Json response = processLine(engine, line);
            writer.write(Json.write(response));
            writer.write("\n");
            writer.flush();
        }
        writer.flush();
    }

    private static Json processLine(Engine engine, String line) {
        try {
            Json request = Json.parse(line);
            if (request.kind != Json.OBJECT) {
                return errorResponse("INVALID_REQUEST", "request must be a JSON object");
            }
            Json data = engine.handle(request);
            return successResponse(data);
        } catch (Json.JsonException e) {
            return errorResponse("PARSE_ERROR", e.getMessage() == null ? "invalid JSON" : e.getMessage());
        } catch (ApiException e) {
            return errorResponse(e.code, e.getMessage());
        } catch (RuntimeException e) {
            return errorResponse("INTERNAL_ERROR", e.getMessage() == null ? "internal error" : e.getMessage());
        }
    }

    private static Json successResponse(Json data) {
        return Json.object().put("ok", Json.of(true)).put("data", data);
    }

    private static Json errorResponse(String code, String message) {
        Json err = Json.object().put("code", Json.of(code)).put("message", Json.of(message == null ? "" : message));
        return Json.object().put("ok", Json.of(false)).put("error", err);
    }

    static final class ApiException extends RuntimeException {
        private static final long serialVersionUID = 1L;
        final String code;

        ApiException(String code, String message) {
            super(message);
            this.code = code;
        }
    }

    // =================================================================
    // Domain engine
    // =================================================================

    static final class Engine {

        static final String EXTERNAL_VENDOR = "EXTERNAL_VENDOR";
        static final String OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED";
        static final String IN_TRANSIT = "IN_TRANSIT";
        static final Set<String> UNITS = Set.of("EACH", "CASE", "PALLET");
        static final Set<String> TIERS = Set.of("FLAGSHIP", "STANDARD", "OUTLET");

        private final Map<String, Supplier> suppliers = new LinkedHashMap<>();
        private final Map<String, Dc> dcs = new LinkedHashMap<>();
        private final Map<String, Store> stores = new LinkedHashMap<>();
        private final Map<String, Sku> skus = new LinkedHashMap<>();

        private final Map<String, Map<String, Long>> balances = new HashMap<>();
        private final Map<String, Movement> movementsById = new HashMap<>();
        private final List<Movement> movements = new ArrayList<>();

        private final Map<String, PurchaseOrder> purchaseOrders = new LinkedHashMap<>();
        private final Map<String, SupplierPo> supplierPos = new LinkedHashMap<>();
        private final Set<String> grnIds = new HashSet<>();
        private final Map<String, Json> dispatchByEventId = new HashMap<>();
        private final Map<String, Json> dispatchByIdempotencyKey = new HashMap<>();

        // ---------------- entity records ----------------

        static final class Supplier {
            final String supplierId;
            final String name;

            Supplier(String supplierId, String name) {
                this.supplierId = supplierId;
                this.name = name;
            }
        }

        static final class Dc {
            final String dcId;
            final String name;
            final String region;

            Dc(String dcId, String name, String region) {
                this.dcId = dcId;
                this.name = name;
                this.region = region;
            }
        }

        static final class Store {
            final String storeId;
            final String name;
            final String tier;
            final long creditLimit;
            long creditUsed;

            Store(String storeId, String name, String tier, long creditLimit) {
                this.storeId = storeId;
                this.name = name;
                this.tier = tier;
                this.creditLimit = creditLimit;
            }
        }

        static final class Sku {
            final String skuId;
            final String name;
            final String supplierId;
            final long unitsPerCase;
            final long casesPerPallet;

            Sku(String skuId, String name, String supplierId, long unitsPerCase, long casesPerPallet) {
                this.skuId = skuId;
                this.name = name;
                this.supplierId = supplierId;
                this.unitsPerCase = unitsPerCase;
                this.casesPerPallet = casesPerPallet;
            }
        }

        static final class Movement {
            final String movementId;
            final String fromBucket;
            final String toBucket;
            final String skuId;
            final long quantityEach;

            Movement(String movementId, String fromBucket, String toBucket, String skuId, long quantityEach) {
                this.movementId = movementId;
                this.fromBucket = fromBucket;
                this.toBucket = toBucket;
                this.skuId = skuId;
                this.quantityEach = quantityEach;
            }
        }

        static final class PoLine {
            final String skuId;
            final long quantityEach;

            PoLine(String skuId, long quantityEach) {
                this.skuId = skuId;
                this.quantityEach = quantityEach;
            }
        }

        static final class PurchaseOrder {
            final String poId;
            final String storeId;
            final String dcId;
            String status;
            final long totalCost;
            final List<PoLine> lines;

            PurchaseOrder(String poId, String storeId, String dcId, String status, long totalCost, List<PoLine> lines) {
                this.poId = poId;
                this.storeId = storeId;
                this.dcId = dcId;
                this.status = status;
                this.totalCost = totalCost;
                this.lines = lines;
            }
        }

        static final class SupplierPo {
            final String spoId;
            final String supplierId;
            final String dcId;
            final String skuId;
            final long orderedEach;
            long receivedEach;
            String status;

            SupplierPo(String spoId, String supplierId, String dcId, String skuId, long orderedEach) {
                this.spoId = spoId;
                this.supplierId = supplierId;
                this.dcId = dcId;
                this.skuId = skuId;
                this.orderedEach = orderedEach;
                this.status = "CREATED";
            }
        }

        // ---------------- validation helpers ----------------

        private static String reqString(Json obj, String key) {
            Json v = obj.get(key);
            if (v == null) {
                throw new ApiException("VALIDATION_ERROR", "missing required field: " + key);
            }
            if (v.kind != Json.STRING) {
                throw new ApiException("VALIDATION_ERROR", key + " must be a string");
            }
            String s = v.text.trim();
            if (s.isEmpty()) {
                throw new ApiException("VALIDATION_ERROR", key + " must be a non-empty string");
            }
            return s;
        }

        private static long reqInt(Json obj, String key) {
            Json v = obj.get(key);
            if (v == null) {
                throw new ApiException("VALIDATION_ERROR", "missing required field: " + key);
            }
            Long value = v.strictLong();
            if (value == null) {
                throw new ApiException("VALIDATION_ERROR", key + " must be an integer");
            }
            return value.longValue();
        }

        private static long reqPositiveInt(Json obj, String key) {
            long value = reqInt(obj, key);
            if (value <= 0) {
                throw new ApiException("VALIDATION_ERROR", key + " must be > 0");
            }
            return value;
        }

        private static String reqUnit(Json obj, String key) {
            String unit = reqString(obj, key);
            if (!UNITS.contains(unit)) {
                throw new ApiException("VALIDATION_ERROR", key + " must be one of EACH, CASE, PALLET");
            }
            return unit;
        }

        private static long addExact(long a, long b) {
            try {
                return Math.addExact(a, b);
            } catch (ArithmeticException e) {
                throw new ApiException("VALIDATION_ERROR", "integer overflow");
            }
        }

        private static long mulExact(long a, long b) {
            try {
                return Math.multiplyExact(a, b);
            } catch (ArithmeticException e) {
                throw new ApiException("VALIDATION_ERROR", "integer overflow");
            }
        }

        private Supplier requireSupplier(String id) {
            Supplier s = suppliers.get(id);
            if (s == null) {
                throw new ApiException("NOT_FOUND", "supplier not found: " + id);
            }
            return s;
        }

        private Dc requireDc(String id) {
            Dc d = dcs.get(id);
            if (d == null) {
                throw new ApiException("NOT_FOUND", "dc not found: " + id);
            }
            return d;
        }

        private Store requireStore(String id) {
            Store s = stores.get(id);
            if (s == null) {
                throw new ApiException("NOT_FOUND", "store not found: " + id);
            }
            return s;
        }

        private Sku requireSku(String id) {
            Sku s = skus.get(id);
            if (s == null) {
                throw new ApiException("NOT_FOUND", "sku not found: " + id);
            }
            return s;
        }

        // ---------------- ledger helpers ----------------

        private long balance(String bucket, String skuId) {
            Map<String, Long> bySku = balances.get(bucket);
            if (bySku == null) {
                return 0L;
            }
            Long v = bySku.get(skuId);
            return v == null ? 0L : v.longValue();
        }

        private void addBalance(String bucket, String skuId, long delta) {
            Map<String, Long> bySku = balances.computeIfAbsent(bucket, k -> new HashMap<String, Long>());
            Long current = bySku.get(skuId);
            long next = addExact(current == null ? 0L : current.longValue(), delta);
            bySku.put(skuId, Long.valueOf(next));
        }

        private void recordMovement(Movement m) {
            movements.add(m);
            movementsById.put(m.movementId, m);
            addBalance(m.fromBucket, m.skuId, -m.quantityEach);
            addBalance(m.toBucket, m.skuId, m.quantityEach);
        }

        private String uniqueMovementId(String base) {
            String candidate = base;
            int suffix = 1;
            while (movementsById.containsKey(candidate)) {
                suffix++;
                candidate = base + "#" + suffix;
            }
            return candidate;
        }

        private long toEach(Sku sku, long quantity, String unit) {
            if ("EACH".equals(unit)) {
                return quantity;
            }
            if ("CASE".equals(unit)) {
                return mulExact(quantity, sku.unitsPerCase);
            }
            if ("PALLET".equals(unit)) {
                return mulExact(mulExact(quantity, sku.casesPerPallet), sku.unitsPerCase);
            }
            throw new ApiException("VALIDATION_ERROR", "unit must be one of EACH, CASE, PALLET");
        }

        // ---------------- serializers ----------------

        private static Json supplierJson(Supplier s) {
            return Json.object().put("supplier_id", s.supplierId).put("name", s.name);
        }

        private static Json dcJson(Dc d) {
            return Json.object().put("dc_id", d.dcId).put("name", d.name).put("region", d.region);
        }

        private static Json storeJson(Store s) {
            return Json.object()
                    .put("store_id", s.storeId)
                    .put("name", s.name)
                    .put("tier", s.tier)
                    .put("credit_limit", s.creditLimit);
        }

        private static Json skuJson(Sku s) {
            return Json.object()
                    .put("sku_id", s.skuId)
                    .put("name", s.name)
                    .put("supplier_id", s.supplierId)
                    .put("units_per_case", s.unitsPerCase)
                    .put("cases_per_pallet", s.casesPerPallet);
        }

        private static Json movementJson(Movement m) {
            return Json.object()
                    .put("movement_id", m.movementId)
                    .put("from_bucket", m.fromBucket)
                    .put("to_bucket", m.toBucket)
                    .put("sku_id", m.skuId)
                    .put("quantity_each", m.quantityEach);
        }

        private static Json poJson(PurchaseOrder po) {
            Json lines = Json.array();
            for (PoLine line : po.lines) {
                lines.add(Json.object().put("sku_id", line.skuId).put("quantity_each", line.quantityEach));
            }
            return Json.object()
                    .put("po_id", po.poId)
                    .put("store_id", po.storeId)
                    .put("dc_id", po.dcId)
                    .put("status", po.status)
                    .put("total_cost", po.totalCost)
                    .put("lines", lines);
        }

        private static Json supplierPoJson(SupplierPo spo) {
            return Json.object()
                    .put("spo_id", spo.spoId)
                    .put("supplier_id", spo.supplierId)
                    .put("dc_id", spo.dcId)
                    .put("sku_id", spo.skuId)
                    .put("ordered_each", spo.orderedEach)
                    .put("received_each", spo.receivedEach)
                    .put("status", spo.status);
        }

        // ---------------- dispatch ----------------

        Json handle(Json req) {
            String op = reqString(req, "op");
            switch (op) {
                case "register_supplier":
                    return registerSupplier(req);
                case "register_dc":
                    return registerDc(req);
                case "register_store":
                    return registerStore(req);
                case "register_sku":
                    return registerSku(req);
                case "convert_uom":
                    return convertUom(req);
                case "get_entity":
                    return getEntity(req);
                case "stock_in":
                    return stockIn(req);
                case "stock_out":
                    return stockOut(req);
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
                default:
                    throw new ApiException("UNKNOWN_OPERATION", "unknown operation: " + op);
            }
        }

        // ---------------- Part 1 ----------------

        private Json registerSupplier(Json req) {
            String supplierId = reqString(req, "supplier_id");
            String name = reqString(req, "name");
            if (suppliers.containsKey(supplierId)) {
                throw new ApiException("DUPLICATE_ID", "supplier already exists: " + supplierId);
            }
            Supplier s = new Supplier(supplierId, name);
            suppliers.put(supplierId, s);
            return supplierJson(s);
        }

        private Json registerDc(Json req) {
            String dcId = reqString(req, "dc_id");
            String name = reqString(req, "name");
            String region = reqString(req, "region");
            if (dcs.containsKey(dcId)) {
                throw new ApiException("DUPLICATE_ID", "dc already exists: " + dcId);
            }
            Dc d = new Dc(dcId, name, region);
            dcs.put(dcId, d);
            return dcJson(d);
        }

        private Json registerStore(Json req) {
            String storeId = reqString(req, "store_id");
            String name = reqString(req, "name");
            String tier = reqString(req, "tier");
            if (!TIERS.contains(tier)) {
                throw new ApiException("VALIDATION_ERROR", "tier must be one of FLAGSHIP, STANDARD, OUTLET");
            }
            long creditLimit = reqInt(req, "credit_limit");
            if (creditLimit < 0) {
                throw new ApiException("VALIDATION_ERROR", "credit_limit must be >= 0");
            }
            if (stores.containsKey(storeId)) {
                throw new ApiException("DUPLICATE_ID", "store already exists: " + storeId);
            }
            Store s = new Store(storeId, name, tier, creditLimit);
            stores.put(storeId, s);
            return storeJson(s);
        }

        private Json registerSku(Json req) {
            String skuId = reqString(req, "sku_id");
            String name = reqString(req, "name");
            String supplierId = reqString(req, "supplier_id");
            long unitsPerCase = reqPositiveInt(req, "units_per_case");
            long casesPerPallet = reqPositiveInt(req, "cases_per_pallet");
            if (!suppliers.containsKey(supplierId)) {
                throw new ApiException("NOT_FOUND", "supplier not found: " + supplierId);
            }
            if (skus.containsKey(skuId)) {
                throw new ApiException("DUPLICATE_ID", "sku already exists: " + skuId);
            }
            Sku s = new Sku(skuId, name, supplierId, unitsPerCase, casesPerPallet);
            skus.put(skuId, s);
            return skuJson(s);
        }

        private Json convertUom(Json req) {
            String skuId = reqString(req, "sku_id");
            long quantity = reqPositiveInt(req, "quantity");
            String unit = reqUnit(req, "unit");
            Sku sku = requireSku(skuId);
            long each = toEach(sku, quantity, unit);
            return Json.object().put("sku_id", skuId).put("quantity_each", each).put("unit", "EACH");
        }

        private Json getEntity(Json req) {
            String entityType = reqString(req, "entity_type");
            String id = reqString(req, "id");
            switch (entityType) {
                case "supplier":
                    return supplierJson(requireSupplier(id));
                case "dc":
                    return dcJson(requireDc(id));
                case "store":
                    return storeJson(requireStore(id));
                case "sku":
                    return skuJson(requireSku(id));
                default:
                    throw new ApiException("VALIDATION_ERROR", "entity_type must be one of supplier, dc, store, sku");
            }
        }

        // ---------------- Part 2 ----------------

        private Json stockIn(Json req) {
            String movementId = reqString(req, "movement_id");
            String dcId = reqString(req, "dc_id");
            String skuId = reqString(req, "sku_id");
            long quantity = reqPositiveInt(req, "quantity");
            String unit = reqUnit(req, "unit");
            requireDc(dcId);
            Sku sku = requireSku(skuId);
            if (movementsById.containsKey(movementId)) {
                throw new ApiException("DUPLICATE_ID", "movement already exists: " + movementId);
            }
            long each = toEach(sku, quantity, unit);
            String toBucket = "DC:" + dcId + ":AVAILABLE";
            Movement m = new Movement(movementId, EXTERNAL_VENDOR, toBucket, skuId, each);
            recordMovement(m);
            return movementJson(m);
        }

        private Json stockOut(Json req) {
            String movementId = reqString(req, "movement_id");
            String dcId = reqString(req, "dc_id");
            String skuId = reqString(req, "sku_id");
            long quantity = reqPositiveInt(req, "quantity");
            String unit = reqUnit(req, "unit");
            requireDc(dcId);
            Sku sku = requireSku(skuId);
            if (movementsById.containsKey(movementId)) {
                throw new ApiException("DUPLICATE_ID", "movement already exists: " + movementId);
            }
            long each = toEach(sku, quantity, unit);
            String fromBucket = "DC:" + dcId + ":AVAILABLE";
            if (balance(fromBucket, skuId) < each) {
                throw new ApiException("INSUFFICIENT_STOCK", "insufficient available stock in " + fromBucket + " for " + skuId);
            }
            Movement m = new Movement(movementId, fromBucket, OUTBOUND_CONSUMED, skuId, each);
            recordMovement(m);
            return movementJson(m);
        }

        private Json getBalance(Json req) {
            String bucket = reqString(req, "bucket");
            String skuId = reqString(req, "sku_id");
            requireSku(skuId);
            long qty = balance(bucket, skuId);
            return Json.object().put("bucket", bucket).put("sku_id", skuId).put("quantity_each", qty);
        }

        private Json exportLedger(Json req) {
            Json list = Json.array();
            for (Movement m : movements) {
                list.add(movementJson(m));
            }
            return Json.object().put("movements", list);
        }

        // ---------------- Part 3 ----------------

        private Json submitPo(Json req) {
            String poId = reqString(req, "po_id");
            String storeId = reqString(req, "store_id");
            String dcId = reqString(req, "dc_id");
            long unitPrice = reqInt(req, "unit_price");
            if (unitPrice < 0) {
                throw new ApiException("VALIDATION_ERROR", "unit_price must be >= 0");
            }
            Store store = requireStore(storeId);
            requireDc(dcId);
            if (purchaseOrders.containsKey(poId)) {
                throw new ApiException("DUPLICATE_ID", "po already exists: " + poId);
            }
            Json linesValue = req.get("lines");
            if (linesValue == null || linesValue.kind != Json.ARRAY || linesValue.elements.isEmpty()) {
                throw new ApiException("VALIDATION_ERROR", "lines must be a non-empty array");
            }
            LinkedHashMap<String, Long> aggregated = new LinkedHashMap<>();
            for (Json line : linesValue.elements) {
                if (line == null || line.kind != Json.OBJECT) {
                    throw new ApiException("VALIDATION_ERROR", "each line must be an object");
                }
                String skuId = reqString(line, "sku_id");
                long quantity = reqPositiveInt(line, "quantity");
                String unit = reqUnit(line, "unit");
                Sku sku = requireSku(skuId);
                long each = toEach(sku, quantity, unit);
                Long previous = aggregated.get(skuId);
                aggregated.put(skuId, Long.valueOf(previous == null ? each : addExact(previous.longValue(), each)));
            }

            long totalEach = 0L;
            for (Long value : aggregated.values()) {
                totalEach = addExact(totalEach, value.longValue());
            }
            long totalCost = mulExact(totalEach, unitPrice);

            if (addExact(store.creditUsed, totalCost) > store.creditLimit) {
                throw new ApiException("CREDIT_LIMIT_EXCEEDED", "credit limit exceeded for store " + storeId);
            }

            String availableBucket = "DC:" + dcId + ":AVAILABLE";
            for (Map.Entry<String, Long> entry : aggregated.entrySet()) {
                long available = balance(availableBucket, entry.getKey());
                if (available < entry.getValue().longValue()) {
                    throw new ApiException("INSUFFICIENT_STOCK",
                            "insufficient available stock in " + availableBucket + " for " + entry.getKey());
                }
            }

            // All checks passed: commit atomically.
            String reservedBucket = "DC:" + dcId + ":RESERVED";
            List<PoLine> poLines = new ArrayList<>();
            int index = 0;
            for (Map.Entry<String, Long> entry : aggregated.entrySet()) {
                index++;
                String movementId = uniqueMovementId("PO:" + poId + ":" + index);
                Movement m = new Movement(movementId, availableBucket, reservedBucket, entry.getKey(), entry.getValue().longValue());
                recordMovement(m);
                poLines.add(new PoLine(entry.getKey(), entry.getValue().longValue()));
            }
            store.creditUsed = addExact(store.creditUsed, totalCost);
            PurchaseOrder po = new PurchaseOrder(poId, storeId, dcId, "RESERVED", totalCost, poLines);
            purchaseOrders.put(poId, po);
            return poJson(po);
        }

        private Json getPo(Json req) {
            String poId = reqString(req, "po_id");
            PurchaseOrder po = purchaseOrders.get(poId);
            if (po == null) {
                throw new ApiException("NOT_FOUND", "po not found: " + poId);
            }
            return poJson(po);
        }

        // ---------------- Part 4 ----------------

        private Json createSupplierPo(Json req) {
            String spoId = reqString(req, "spo_id");
            String supplierId = reqString(req, "supplier_id");
            String dcId = reqString(req, "dc_id");
            String skuId = reqString(req, "sku_id");
            long quantity = reqPositiveInt(req, "quantity");
            String unit = reqUnit(req, "unit");
            requireSupplier(supplierId);
            requireDc(dcId);
            Sku sku = requireSku(skuId);
            if (!sku.supplierId.equals(supplierId)) {
                throw new ApiException("VALIDATION_ERROR", "supplier_id does not match the sku supplier");
            }
            if (supplierPos.containsKey(spoId)) {
                throw new ApiException("DUPLICATE_ID", "supplier po already exists: " + spoId);
            }
            long orderedEach = toEach(sku, quantity, unit);
            SupplierPo spo = new SupplierPo(spoId, supplierId, dcId, skuId, orderedEach);
            supplierPos.put(spoId, spo);
            return supplierPoJson(spo);
        }

        private Json acknowledgeSupplierPo(Json req) {
            String spoId = reqString(req, "spo_id");
            SupplierPo spo = supplierPos.get(spoId);
            if (spo == null) {
                throw new ApiException("NOT_FOUND", "supplier po not found: " + spoId);
            }
            if (!"CREATED".equals(spo.status)) {
                throw new ApiException("INVALID_STATE", "supplier po must be in CREATED status");
            }
            spo.status = "ACKNOWLEDGED";
            return supplierPoJson(spo);
        }

        private Json receiveSupplierGoods(Json req) {
            String grnId = reqString(req, "grn_id");
            String spoId = reqString(req, "spo_id");
            long quantity = reqPositiveInt(req, "quantity");
            String unit = reqUnit(req, "unit");
            SupplierPo spo = supplierPos.get(spoId);
            if (spo == null) {
                throw new ApiException("NOT_FOUND", "supplier po not found: " + spoId);
            }
            if (!"ACKNOWLEDGED".equals(spo.status) && !"PARTIALLY_RECEIVED".equals(spo.status)) {
                throw new ApiException("INVALID_STATE", "supplier po must be ACKNOWLEDGED or PARTIALLY_RECEIVED");
            }
            if (grnIds.contains(grnId)) {
                throw new ApiException("DUPLICATE_ID", "grn already exists: " + grnId);
            }
            Sku sku = requireSku(spo.skuId);
            long each = toEach(sku, quantity, unit);
            long newTotal = addExact(spo.receivedEach, each);
            if (newTotal > spo.orderedEach) {
                throw new ApiException("OVER_RECEIPT",
                        "receipt would exceed ordered quantity: ordered=" + spo.orderedEach + ", received=" + newTotal);
            }
            String toBucket = "DC:" + spo.dcId + ":AVAILABLE";
            String movementId = uniqueMovementId("GRN:" + grnId);
            Movement m = new Movement(movementId, EXTERNAL_VENDOR, toBucket, spo.skuId, each);
            recordMovement(m);
            grnIds.add(grnId);
            spo.receivedEach = newTotal;
            spo.status = newTotal == spo.orderedEach ? "RECEIVED" : "PARTIALLY_RECEIVED";
            return Json.object()
                    .put("grn_id", grnId)
                    .put("spo_id", spo.spoId)
                    .put("dc_id", spo.dcId)
                    .put("sku_id", spo.skuId)
                    .put("received_each", each)
                    .put("total_received_each", newTotal)
                    .put("status", spo.status);
        }

        // ---------------- Part 5 ----------------

        private Json ingestWmsDispatch(Json req) {
            String eventId = reqString(req, "event_id");
            String idempotencyKey = reqString(req, "idempotency_key");
            String poId = reqString(req, "po_id");
            String shipmentId = reqString(req, "shipment_id");

            Json cached = dispatchByEventId.get(eventId);
            if (cached != null) {
                return cached;
            }
            cached = dispatchByIdempotencyKey.get(idempotencyKey);
            if (cached != null) {
                return cached;
            }

            PurchaseOrder po = purchaseOrders.get(poId);
            if (po == null) {
                throw new ApiException("NOT_FOUND", "po not found: " + poId);
            }
            if (!"RESERVED".equals(po.status)) {
                throw new ApiException("INVALID_STATE", "po must be in RESERVED status to dispatch");
            }

            String reservedBucket = "DC:" + po.dcId + ":RESERVED";
            long totalDispatched = 0L;
            List<Movement> pending = new ArrayList<>();
            int index = 0;
            for (PoLine line : po.lines) {
                index++;
                totalDispatched = addExact(totalDispatched, line.quantityEach);
                String movementId = uniqueMovementId("WMS:" + eventId + ":" + index);
                pending.add(new Movement(movementId, reservedBucket, IN_TRANSIT, line.skuId, line.quantityEach));
            }
            for (Movement m : pending) {
                recordMovement(m);
            }
            po.status = "DISPATCHED";

            Json data = Json.object()
                    .put("event_id", eventId)
                    .put("idempotency_key", idempotencyKey)
                    .put("po_id", poId)
                    .put("shipment_id", shipmentId)
                    .put("dc_id", po.dcId)
                    .put("status", "DISPATCHED")
                    .put("total_dispatched_each", totalDispatched);
            dispatchByEventId.put(eventId, data);
            dispatchByIdempotencyKey.put(idempotencyKey, data);
            return data;
        }
    }
}
