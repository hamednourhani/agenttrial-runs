import java.math.BigInteger;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Vendor-Managed Inventory (VMI): per-(supplier, store, sku) replenishment configs, trailing
 * store consumption reporting, and replenishment POs capped by the trailing 7-day
 * consumption scaled to the configured cover days.
 *
 * Replenishment is atomic: every guard runs before any ledger movement, credit charge or
 * PO registration, and the resulting PO is a normal RESERVED PO in the shared registry.
 */
public final class VmiModule {

    private static final String RESERVED = "RESERVED";
    /** Window length in days for the trailing consumption cap (today + 6 prior days). */
    private static final long TRAILING_WINDOW_DAYS = 7L;

    private record ConfigKey(String supplierId, String storeId, String skuId) {
    }

    private record ConsumptionKey(String storeId, String skuId, String day) {
    }

    private static final class VmiConfig {
        final String supplierId;
        final String storeId;
        final String skuId;
        final String dcId;
        final long coverDays;
        final long unitPrice;

        VmiConfig(String supplierId, String storeId, String skuId, String dcId,
                  long coverDays, long unitPrice) {
            this.supplierId = supplierId;
            this.storeId = storeId;
            this.skuId = skuId;
            this.dcId = dcId;
            this.coverDays = coverDays;
            this.unitPrice = unitPrice;
        }
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final ReconciliationModule reconciliation;
    private final PurchasingModule purchasing;
    private final BusinessClock clock;
    private final CreditModule credit;
    private final OutboxModule outbox;
    private final Map<ConfigKey, VmiConfig> configs = new LinkedHashMap<>();
    private final Map<ConsumptionKey, Long> consumption = new LinkedHashMap<>();

    public VmiModule(CatalogModule catalog, StockLedger ledger, ReconciliationModule reconciliation,
                     PurchasingModule purchasing, BusinessClock clock, CreditModule credit,
                     OutboxModule outbox) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.reconciliation = reconciliation;
        this.purchasing = purchasing;
        this.clock = clock;
        this.credit = credit;
        this.outbox = outbox;
    }

    // ------------------------------------------------------------- set_vmi_config

    public Object setVmiConfig(Map<String, Object> body) {
        Req r = new Req(body);
        String supplierId = r.nonEmptyString("supplier_id");
        String storeId = r.nonEmptyString("store_id");
        String skuId = r.nonEmptyString("sku_id");
        String dcId = r.nonEmptyString("dc_id");
        long coverDays = r.integerAtLeast("cover_days", 1);
        long unitPrice = r.integerAtLeast("unit_price", 0);

        CatalogModule.Sku sku = catalog.requireSku(skuId);
        catalog.requireStore(storeId);
        catalog.requireDc(dcId);
        // Supplier must be the SKU's default supplier or hold a registered vendor pack.
        catalog.resolvePack(sku, supplierId);

        configs.put(new ConfigKey(supplierId, storeId, skuId),
                new VmiConfig(supplierId, storeId, skuId, dcId, coverDays, unitPrice));
        return Json.obj(
                "supplier_id", supplierId,
                "store_id", storeId,
                "sku_id", skuId,
                "dc_id", dcId,
                "cover_days", coverDays,
                "unit_price", unitPrice);
    }

    // -------------------------------------------------- report_store_consumption

    public Object reportStoreConsumption(Map<String, Object> body) {
        Req r = new Req(body);
        String storeId = r.nonEmptyString("store_id");
        String skuId = r.nonEmptyString("sku_id");
        long consumedEach = r.positiveInteger("consumed_each");
        String day = IsoDate.require(r.raw("day"), "'day'");
        catalog.requireStore(storeId);
        catalog.requireSku(skuId);

        ConsumptionKey key = new ConsumptionKey(storeId, skuId, day);
        Long previous = consumption.get(key);
        long total;
        try {
            total = Math.addExact(previous == null ? 0L : previous.longValue(), consumedEach);
        } catch (ArithmeticException e) {
            throw ApiException.validation("consumption overflow for store " + storeId
                    + ", sku " + skuId + " on " + day);
        }
        consumption.put(key, total);
        return Json.obj(
                "store_id", storeId,
                "sku_id", skuId,
                "day", day,
                "total_consumed_day_each", total);
    }

    // -------------------------------------------------------------- vmi_replenish

    public Object vmiReplenish(Map<String, Object> body) {
        Req r = new Req(body);
        String poId = r.nonEmptyString("po_id");
        String supplierId = r.nonEmptyString("supplier_id");
        String storeId = r.nonEmptyString("store_id");
        String skuId = r.nonEmptyString("sku_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        String asOfDate = clock.resolveAsOfDate(r.raw("as_of_date"), "'as_of_date'");

        if (purchasing.hasPo(poId)) {
            throw ApiException.duplicate("PO already exists: " + poId);
        }
        VmiConfig config = configs.get(new ConfigKey(supplierId, storeId, skuId));
        if (config == null) {
            throw ApiException.notFound("no VMI config for supplier " + supplierId
                    + ", store " + storeId + ", sku " + skuId);
        }

        CatalogModule.Sku sku = catalog.requireSku(skuId);
        catalog.requireStore(storeId);
        catalog.requireDc(config.dcId);
        long quantityEach = catalog.toEach(sku, quantity, unit, supplierId);

        long trailing7dEach = trailingConsumptionEach(storeId, skuId, asOfDate);
        long maxReplenishEach = scaleByCoverDays(trailing7dEach, config.coverDays);

        if (quantityEach > maxReplenishEach) {
            throw ApiException.validation("quantity_each " + quantityEach
                    + " exceeds max_replenish_each " + maxReplenishEach
                    + " for store " + storeId + ", sku " + skuId + " on " + asOfDate);
        }
        long multiple = sku.orderMultipleEach;
        if (quantityEach % multiple != 0L) {
            throw ApiException.validation("quantity " + quantityEach + " for sku " + skuId
                    + " is not a multiple of order_multiple_each " + multiple);
        }
        if (reconciliation.isFrozen(config.dcId, skuId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "sku " + skuId + " at DC " + config.dcId + " is frozen pending reconciliation");
        }
        String availableBucket = StockLedger.dcAvailable(config.dcId);
        long available = ledger.balance(availableBucket, skuId);
        if (available < quantityEach) {
            throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                    "insufficient available stock for sku " + skuId + " in DC " + config.dcId
                            + ": available=" + available + ", requested=" + quantityEach);
        }
        long totalCost;
        try {
            totalCost = Math.multiplyExact(quantityEach, config.unitPrice);
        } catch (ArithmeticException e) {
            throw ApiException.validation("total cost overflow for PO " + poId);
        }
        // The bucket charged is the (store, supplier) of this VMI config's supplier.
        credit.requireHeadroom(storeId, supplierId, totalCost);

        // All checks passed: apply atomically (reserve stock, charge credit, register PO).
        ledger.record(ledger.nextAutoMovementId(), availableBucket,
                StockLedger.dcReserved(config.dcId), skuId, quantityEach);
        credit.charge(storeId, supplierId, totalCost);

        Map<String, Object> po = Json.obj(
                "po_id", poId,
                "store_id", storeId,
                "dc_id", config.dcId,
                "status", RESERVED,
                "total_cost", totalCost,
                "lines", List.of(Json.obj("sku_id", skuId, "quantity_each", quantityEach)));
        purchasing.registerPricedPo(po, config.unitPrice);
        purchasing.recordCreditCharge(poId, Map.<String, Long>of(supplierId, totalCost));
        purchasing.recordSupplierEach(poId,
                Map.<String, Map<String, Long>>of(skuId, Map.<String, Long>of(supplierId, quantityEach)));
        outbox.append(OutboxModule.PO_RESERVED, poId, storeId, config.dcId, skuId, quantityEach,
                totalCost);

        return Json.obj(
                "po_id", poId,
                "supplier_id", supplierId,
                "store_id", storeId,
                "dc_id", config.dcId,
                "sku_id", skuId,
                "quantity_each", quantityEach,
                "total_cost", totalCost,
                "max_replenish_each", maxReplenishEach,
                "status", RESERVED);
    }

    // ------------------------------------------------------------------ internals

    /** Sum of reported consumption for (store, sku) across [as_of_date - 6 days, as_of_date]. */
    private long trailingConsumptionEach(String storeId, String skuId, String asOfDate) {
        String windowStart = IsoDate.plusDays(asOfDate, -(TRAILING_WINDOW_DAYS - 1L));
        long total = 0L;
        for (Map.Entry<ConsumptionKey, Long> entry : consumption.entrySet()) {
            ConsumptionKey key = entry.getKey();
            if (!key.storeId().equals(storeId) || !key.skuId().equals(skuId)) {
                continue;
            }
            if (IsoDate.compare(key.day(), windowStart) < 0
                    || IsoDate.compare(key.day(), asOfDate) > 0) {
                continue;
            }
            try {
                total = Math.addExact(total, entry.getValue().longValue());
            } catch (ArithmeticException e) {
                throw ApiException.validation("trailing consumption overflow for store " + storeId
                        + ", sku " + skuId);
            }
        }
        return total;
    }

    /** (trailing_7d_each * cover_days) // 7, computed without overflow. */
    private static long scaleByCoverDays(long trailing7dEach, long coverDays) {
        BigInteger product = BigInteger.valueOf(trailing7dEach).multiply(BigInteger.valueOf(coverDays));
        BigInteger scaled = product.divide(BigInteger.valueOf(TRAILING_WINDOW_DAYS));
        return scaled.bitLength() > 63 ? Long.MAX_VALUE : scaled.longValue();
    }
}
