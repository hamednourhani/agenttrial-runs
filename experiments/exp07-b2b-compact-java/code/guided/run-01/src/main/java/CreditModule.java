import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Store credit, held as independent buckets keyed by {@code (store_id, supplier_id)}.
 *
 * A bucket's default limit is the store's registered {@code credit_limit}; only
 * {@code set_supplier_credit} overrides it, and it never touches other suppliers' limits
 * or any existing {@code credit_used}. Every reservation path charges the bucket of the
 * supplier it buys from and every refund path returns money to that same bucket (floored
 * at zero).
 */
public final class CreditModule {

    /** One credit bucket identity: the store whose credit is consumed and the supplier owed. */
    private record Key(String storeId, String supplierId) {
    }

    private final CatalogModule catalog;
    /** (store, supplier) -> explicit limit override (absent means the store default). */
    private final Map<Key, Long> limitOverrides = new LinkedHashMap<>();
    /** (store, supplier) -> cumulative credit currently charged to that bucket. */
    private final Map<Key, Long> usedByBucket = new LinkedHashMap<>();

    public CreditModule(CatalogModule catalog) {
        this.catalog = catalog;
    }

    // -------------------------------------------------------------------- ops

    public Object setSupplierCredit(Map<String, Object> body) {
        Req r = new Req(body);
        String storeId = r.nonEmptyString("store_id");
        String supplierId = r.nonEmptyString("supplier_id");
        catalog.requireStore(storeId);
        catalog.requireSupplier(supplierId);
        long creditLimit = r.integerAtLeast("credit_limit", 0);
        limitOverrides.put(new Key(storeId, supplierId), creditLimit);
        return Json.obj(
                "store_id", storeId,
                "supplier_id", supplierId,
                "credit_limit", creditLimit);
    }

    public Object getSupplierCredit(Map<String, Object> body) {
        Req r = new Req(body);
        String storeId = r.nonEmptyString("store_id");
        String supplierId = r.nonEmptyString("supplier_id");
        catalog.requireStore(storeId);
        catalog.requireSupplier(supplierId);
        long limit = creditLimit(storeId, supplierId);
        long used = creditUsed(storeId, supplierId);
        return Json.obj(
                "store_id", storeId,
                "supplier_id", supplierId,
                "credit_limit", limit,
                "credit_used", used,
                "available_credit", limit - used);
    }

    // ----------------------------------------------------------------- buckets

    /** Effective limit of one bucket: the override when set, else the store's default. */
    public long creditLimit(String storeId, String supplierId) {
        Long override = limitOverrides.get(new Key(storeId, supplierId));
        if (override != null) {
            return override.longValue();
        }
        return catalog.requireStore(storeId).creditLimit;
    }

    /** Credit currently charged to one bucket (0 when never used). */
    public long creditUsed(String storeId, String supplierId) {
        Long used = usedByBucket.get(new Key(storeId, supplierId));
        return used == null ? 0L : used.longValue();
    }

    /** Sum of {@code credit_used} across every supplier bucket of one store. */
    public long storeCreditUsed(String storeId) {
        long total = 0L;
        for (Map.Entry<Key, Long> entry : usedByBucket.entrySet()) {
            if (entry.getKey().storeId().equals(storeId)) {
                total += entry.getValue().longValue();
            }
        }
        return total;
    }

    // ------------------------------------------------------------- mutations

    /** Headroom guard for one bucket; throws {@code INSUFFICIENT_CREDIT} when over limit. */
    public void requireHeadroom(String storeId, String supplierId, long amount) {
        long limit = creditLimit(storeId, supplierId);
        long used = creditUsed(storeId, supplierId);
        if (amount > limit - used) {
            throw new ApiException(ApiException.INSUFFICIENT_CREDIT,
                    "credit limit exceeded for store " + storeId + " and supplier " + supplierId
                            + ": limit=" + limit + ", used=" + used + ", requested=" + amount);
        }
    }

    /**
     * Atomic multi-supplier headroom guard: every touched bucket must have enough room
     * before any bucket is charged.
     */
    public void requireHeadroomAll(String storeId, Map<String, Long> amountBySupplier) {
        for (Map.Entry<String, Long> entry : amountBySupplier.entrySet()) {
            requireHeadroom(storeId, entry.getKey(), entry.getValue().longValue());
        }
    }

    /** Charges one bucket (no-op for non-positive amounts). */
    public void charge(String storeId, String supplierId, long amount) {
        if (amount <= 0L) {
            return;
        }
        Key key = new Key(storeId, supplierId);
        Long previous = usedByBucket.get(key);
        long combined;
        try {
            combined = Math.addExact(previous == null ? 0L : previous.longValue(), amount);
        } catch (ArithmeticException e) {
            throw ApiException.validation("credit usage overflow for store " + storeId
                    + " and supplier " + supplierId);
        }
        usedByBucket.put(key, combined);
    }

    /** Charges every bucket of one atomic request. */
    public void chargeAll(String storeId, Map<String, Long> amountBySupplier) {
        for (Map.Entry<String, Long> entry : amountBySupplier.entrySet()) {
            charge(storeId, entry.getKey(), entry.getValue().longValue());
        }
    }

    /**
     * Refunds up to {@code amount} from one bucket, floored at zero, and returns the amount
     * actually refunded.
     */
    public long refund(String storeId, String supplierId, long amount) {
        if (amount <= 0L) {
            return 0L;
        }
        Key key = new Key(storeId, supplierId);
        long before = creditUsed(storeId, supplierId);
        long after = before <= amount ? 0L : before - amount;
        usedByBucket.put(key, after);
        return before - after;
    }
}
