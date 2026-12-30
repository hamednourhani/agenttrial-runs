import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Master data registry: suppliers, DCs, stores and SKUs, plus UOM conversion lookups.
 * A store's registered {@code credit_limit} is the default limit of every one of its
 * per-supplier credit buckets (see {@link CreditModule}).
 */
public final class CatalogModule {

    private static final java.util.Set<String> TIERS = java.util.Set.of("FLAGSHIP", "STANDARD", "OUTLET");

    public static final class Supplier {
        public final String supplierId;
        public final String name;

        Supplier(String supplierId, String name) {
            this.supplierId = supplierId;
            this.name = name;
        }

        public Map<String, Object> snapshot() {
            return Json.obj("supplier_id", supplierId, "name", name);
        }
    }

    public static final class Dc {
        public final String dcId;
        public final String name;
        public final String region;

        Dc(String dcId, String name, String region) {
            this.dcId = dcId;
            this.name = name;
            this.region = region;
        }

        public Map<String, Object> snapshot() {
            return Json.obj("dc_id", dcId, "name", name, "region", region);
        }
    }

    public static final class Store {
        public final String storeId;
        public final String name;
        public final String tier;
        /** Default credit limit of every (store, supplier) bucket until overridden. */
        public final long creditLimit;

        Store(String storeId, String name, String tier, long creditLimit) {
            this.storeId = storeId;
            this.name = name;
            this.tier = tier;
            this.creditLimit = creditLimit;
        }

        public Map<String, Object> snapshot() {
            return Json.obj("store_id", storeId, "name", name, "tier", tier, "credit_limit", creditLimit);
        }
    }

    /** One pack configuration (case + pallet sizes) used to convert UOMs to Each. */
    public static final class SkuPack {
        public final long unitsPerCase;
        public final long casesPerPallet;

        SkuPack(long unitsPerCase, long casesPerPallet) {
            this.unitsPerCase = unitsPerCase;
            this.casesPerPallet = casesPerPallet;
        }
    }

    public static final class Sku {
        public final String skuId;
        public final String name;
        public final String supplierId;
        public final long unitsPerCase;
        public final long casesPerPallet;

        /** Order multiple enforced on store reservation paths (default 1 = unrestricted). */
        public long orderMultipleEach = 1L;
        /** Per-supplier MOQ (Each) for supplier PO creation; absent means default 1. */
        public final Map<String, Long> supplierMoqs = new LinkedHashMap<>();

        Sku(String skuId, String name, String supplierId, long unitsPerCase, long casesPerPallet) {
            this.skuId = skuId;
            this.name = name;
            this.supplierId = supplierId;
            this.unitsPerCase = unitsPerCase;
            this.casesPerPallet = casesPerPallet;
        }

        public long toEach(long quantity, String unit) {
            return Units.toEach(unit, quantity, unitsPerCase, casesPerPallet);
        }

        public Map<String, Object> snapshot() {
            return Json.obj("sku_id", skuId, "name", name, "supplier_id", supplierId,
                    "units_per_case", unitsPerCase, "cases_per_pallet", casesPerPallet);
        }
    }

    private final Map<String, Supplier> suppliers = new LinkedHashMap<>();
    private final Map<String, Dc> dcs = new LinkedHashMap<>();
    private final Map<String, Store> stores = new LinkedHashMap<>();
    private final Map<String, Sku> skus = new LinkedHashMap<>();
    /** sku_id -> (supplier_id -> vendor-specific pack configuration). */
    private final Map<String, Map<String, SkuPack>> vendorPacks = new LinkedHashMap<>();

    // ------------------------------------------------------------------ ops

    public Object registerSupplier(Map<String, Object> body) {
        Req r = new Req(body);
        String supplierId = r.nonEmptyString("supplier_id");
        String name = r.nonEmptyString("name");
        if (suppliers.containsKey(supplierId)) {
            throw ApiException.duplicate("supplier already registered: " + supplierId);
        }
        Supplier supplier = new Supplier(supplierId, name);
        suppliers.put(supplierId, supplier);
        return supplier.snapshot();
    }

    public Object registerDc(Map<String, Object> body) {
        Req r = new Req(body);
        String dcId = r.nonEmptyString("dc_id");
        String name = r.nonEmptyString("name");
        String region = r.nonEmptyString("region");
        if (dcs.containsKey(dcId)) {
            throw ApiException.duplicate("dc already registered: " + dcId);
        }
        Dc dc = new Dc(dcId, name, region);
        dcs.put(dcId, dc);
        return dc.snapshot();
    }

    public Object registerStore(Map<String, Object> body) {
        Req r = new Req(body);
        String storeId = r.nonEmptyString("store_id");
        String name = r.nonEmptyString("name");
        String tier = r.nonEmptyString("tier");
        if (!TIERS.contains(tier)) {
            throw ApiException.validation("'tier' must be one of FLAGSHIP, STANDARD, OUTLET");
        }
        long creditLimit = r.integerAtLeast("credit_limit", 0);
        if (stores.containsKey(storeId)) {
            throw ApiException.duplicate("store already registered: " + storeId);
        }
        Store store = new Store(storeId, name, tier, creditLimit);
        stores.put(storeId, store);
        return store.snapshot();
    }

    public Object registerSku(Map<String, Object> body) {
        Req r = new Req(body);
        String skuId = r.nonEmptyString("sku_id");
        String name = r.nonEmptyString("name");
        String supplierId = r.nonEmptyString("supplier_id");
        if (skus.containsKey(skuId)) {
            throw ApiException.duplicate("sku already registered: " + skuId);
        }
        if (!suppliers.containsKey(supplierId)) {
            throw ApiException.notFound("supplier not found: " + supplierId);
        }
        long unitsPerCase = r.positiveInteger("units_per_case");
        long casesPerPallet = r.positiveInteger("cases_per_pallet");
        Sku sku = new Sku(skuId, name, supplierId, unitsPerCase, casesPerPallet);
        skus.put(skuId, sku);
        return sku.snapshot();
    }

    public Object registerVendorPack(Map<String, Object> body) {
        Req r = new Req(body);
        String skuId = r.nonEmptyString("sku_id");
        String supplierId = r.nonEmptyString("supplier_id");
        Sku sku = requireSku(skuId);
        requireSupplier(supplierId);
        long unitsPerCase = r.positiveInteger("units_per_case");
        long casesPerPallet = r.positiveInteger("cases_per_pallet");
        // The SKU's default registered supplier already owns the default pack configuration.
        if (sku.supplierId.equals(supplierId) || vendorPack(skuId, supplierId) != null) {
            throw ApiException.duplicate("pack configuration already exists for sku " + skuId
                    + " and supplier " + supplierId);
        }
        SkuPack pack = new SkuPack(unitsPerCase, casesPerPallet);
        vendorPacks.computeIfAbsent(skuId, key -> new LinkedHashMap<>()).put(supplierId, pack);
        return Json.obj(
                "sku_id", skuId,
                "supplier_id", supplierId,
                "units_per_case", unitsPerCase,
                "cases_per_pallet", casesPerPallet);
    }

    public Object setSkuOrderRules(Map<String, Object> body) {
        Req r = new Req(body);
        String skuId = r.nonEmptyString("sku_id");
        Sku sku = requireSku(skuId);

        Object multipleRaw = r.raw("order_multiple_each");
        Object supplierRaw = r.raw("supplier_id");
        Object moqRaw = r.raw("moq_each");
        boolean hasMultiple = body.containsKey("order_multiple_each");
        boolean hasSupplier = supplierRaw != null;
        boolean hasMoq = body.containsKey("moq_each");
        if (!hasMultiple && !hasSupplier && !hasMoq) {
            throw ApiException.validation(
                    "provide 'order_multiple_each' and/or both 'supplier_id' and 'moq_each'");
        }
        if (hasSupplier != hasMoq) {
            throw ApiException.validation("'supplier_id' and 'moq_each' must be provided together");
        }

        Long newMultiple = null;
        if (hasMultiple) {
            long value = Req.strictLong(multipleRaw, "'order_multiple_each'");
            if (value < 1) {
                throw ApiException.validation("'order_multiple_each' must be an integer >= 1");
            }
            newMultiple = value;
        }

        String supplierId = null;
        Long newMoq = null;
        if (hasSupplier) {
            if (!(supplierRaw instanceof String s)) {
                throw ApiException.validation("'supplier_id' must be a string");
            }
            supplierId = s.trim();
            if (supplierId.isEmpty()) {
                throw ApiException.validation("'supplier_id' must be a non-empty string");
            }
            // Validates that the supplier is registered and linked to this SKU.
            resolvePack(sku, supplierId);
            long value = Req.strictLong(moqRaw, "'moq_each'");
            if (value < 1) {
                throw ApiException.validation("'moq_each' must be an integer >= 1");
            }
            newMoq = value;
        }

        // All checks passed: apply atomically, preserving whichever setting was not provided.
        if (newMultiple != null) {
            sku.orderMultipleEach = newMultiple.longValue();
        }
        if (supplierId != null) {
            sku.supplierMoqs.put(supplierId, newMoq);
        }

        return Json.obj(
                "sku_id", sku.skuId,
                "order_multiple_each", sku.orderMultipleEach,
                "supplier_moqs", new LinkedHashMap<>(sku.supplierMoqs));
    }

    public Object convertUom(Map<String, Object> body) {
        Req r = new Req(body);
        String skuId = r.nonEmptyString("sku_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        String supplierId = r.optionalNonEmptyString("supplier_id");
        Sku sku = requireSku(skuId);
        long quantityEach = toEach(sku, quantity, unit, supplierId);
        return Json.obj("sku_id", skuId, "quantity_each", quantityEach, "unit", Units.EACH);
    }

    public Object getEntity(Map<String, Object> body) {
        Req r = new Req(body);
        String entityType = r.nonEmptyString("entity_type");
        String id = r.nonEmptyString("id");
        switch (entityType) {
            case "supplier": {
                Supplier s = suppliers.get(id);
                if (s == null) {
                    throw ApiException.notFound("supplier not found: " + id);
                }
                return s.snapshot();
            }
            case "dc": {
                Dc d = dcs.get(id);
                if (d == null) {
                    throw ApiException.notFound("dc not found: " + id);
                }
                return d.snapshot();
            }
            case "store": {
                Store s = stores.get(id);
                if (s == null) {
                    throw ApiException.notFound("store not found: " + id);
                }
                return s.snapshot();
            }
            case "sku": {
                Sku s = skus.get(id);
                if (s == null) {
                    throw ApiException.notFound("sku not found: " + id);
                }
                return s.snapshot();
            }
            default:
                throw ApiException.validation("'entity_type' must be one of supplier, dc, store, sku");
        }
    }

    // -------------------------------------------------------------- lookups

    public Sku requireSku(String skuId) {
        Sku sku = skus.get(skuId);
        if (sku == null) {
            throw ApiException.notFound("sku not found: " + skuId);
        }
        return sku;
    }

    public Store requireStore(String storeId) {
        Store store = stores.get(storeId);
        if (store == null) {
            throw ApiException.notFound("store not found: " + storeId);
        }
        return store;
    }

    public Dc requireDc(String dcId) {
        Dc dc = dcs.get(dcId);
        if (dc == null) {
            throw ApiException.notFound("dc not found: " + dcId);
        }
        return dc;
    }

    public Supplier requireSupplier(String supplierId) {
        Supplier supplier = suppliers.get(supplierId);
        if (supplier == null) {
            throw ApiException.notFound("supplier not found: " + supplierId);
        }
        return supplier;
    }

    // ------------------------------------------------------- vendor pack rules

    /** The vendor-specific pack registered for (sku_id, supplier_id), or null when none. */
    public SkuPack vendorPack(String skuId, String supplierId) {
        Map<String, SkuPack> packs = vendorPacks.get(skuId);
        return packs == null ? null : packs.get(supplierId);
    }

    /**
     * Vendor pack resolution contract: a null supplier_id selects the SKU's default
     * registered pack; a non-null supplier_id must be the SKU's default supplier or a
     * registered vendor pack for that pair.
     */
    public SkuPack resolvePack(Sku sku, String supplierId) {
        if (supplierId == null) {
            return new SkuPack(sku.unitsPerCase, sku.casesPerPallet);
        }
        if (sku.supplierId.equals(supplierId)) {
            return new SkuPack(sku.unitsPerCase, sku.casesPerPallet);
        }
        requireSupplier(supplierId);
        SkuPack pack = vendorPack(sku.skuId, supplierId);
        if (pack == null) {
            throw ApiException.validation("supplier " + supplierId + " is not linked to sku " + sku.skuId
                    + " (no vendor pack registered)");
        }
        return pack;
    }

    /** Converts a quantity for a SKU using the optional supplier's resolved pack. */
    public long toEach(Sku sku, long quantity, String unit, String supplierId) {
        SkuPack pack = resolvePack(sku, supplierId);
        return Units.toEach(unit, quantity, pack.unitsPerCase, pack.casesPerPallet);
    }

    /** Configured MOQ (Each) for (sku, supplier); defaults to 1 when unset. */
    public long moqEach(Sku sku, String supplierId) {
        Long moq = sku.supplierMoqs.get(supplierId);
        return moq == null ? 1L : moq.longValue();
    }
}
