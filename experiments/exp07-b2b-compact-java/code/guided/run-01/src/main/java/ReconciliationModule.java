import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * Ledger reconciliation and drift handling: simulated balance drift, drift detection
 * with automatic SKU-location freeze, and projection rebuild from the append-only ledger.
 */
public final class ReconciliationModule {

    private record Key(String dcId, String skuId) {
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final Set<Key> frozen = new HashSet<>();

    public ReconciliationModule(CatalogModule catalog, StockLedger ledger) {
        this.catalog = catalog;
        this.ledger = ledger;
    }

    /** True while (dc_id, sku_id) is frozen pending a projection rebuild. */
    public boolean isFrozen(String dcId, String skuId) {
        return frozen.contains(new Key(dcId, skuId));
    }

    public Object injectBalanceDrift(Map<String, Object> body) {
        Req r = new Req(body);
        String bucket = r.nonEmptyString("bucket");
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireSku(skuId);
        long delta = Req.strictLong(r.raw("delta_each"), "'delta_each'");
        if (delta == 0L) {
            throw ApiException.validation("'delta_each' must be a non-zero integer");
        }
        long materialized;
        try {
            materialized = Math.addExact(ledger.balance(bucket, skuId), delta);
        } catch (ArithmeticException e) {
            throw ApiException.validation("materialized balance overflow for bucket " + bucket);
        }
        // Materialized projection only: no ledger movement is appended.
        ledger.setBalance(bucket, skuId, materialized);
        return Json.obj("bucket", bucket, "sku_id", skuId, "materialized_each", materialized);
    }

    public Object reconcileSku(Map<String, Object> body) {
        Req r = new Req(body);
        String dcId = r.nonEmptyString("dc_id");
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireDc(dcId);
        catalog.requireSku(skuId);

        String availableBucket = StockLedger.dcAvailable(dcId);
        String reservedBucket = StockLedger.dcReserved(dcId);
        long availableMaterialized = ledger.balance(availableBucket, skuId);
        long availableReplayed = ledger.replayedBalance(availableBucket, skuId);
        long reservedMaterialized = ledger.balance(reservedBucket, skuId);
        long reservedReplayed = ledger.replayedBalance(reservedBucket, skuId);

        boolean driftDetected = availableMaterialized != availableReplayed
                || reservedMaterialized != reservedReplayed;
        Key key = new Key(dcId, skuId);
        if (driftDetected) {
            frozen.add(key);
        }
        return Json.obj(
                "dc_id", dcId,
                "sku_id", skuId,
                "drift_detected", driftDetected,
                "frozen", frozen.contains(key),
                "available_materialized", availableMaterialized,
                "available_replayed", availableReplayed,
                "reserved_materialized", reservedMaterialized,
                "reserved_replayed", reservedReplayed);
    }

    public Object rebuildProjection(Map<String, Object> body) {
        Req r = new Req(body);
        String dcId = r.nonEmptyString("dc_id");
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireDc(dcId);
        catalog.requireSku(skuId);

        String availableBucket = StockLedger.dcAvailable(dcId);
        String reservedBucket = StockLedger.dcReserved(dcId);
        long availableEach = ledger.replayedBalance(availableBucket, skuId);
        long reservedEach = ledger.replayedBalance(reservedBucket, skuId);
        ledger.setBalance(availableBucket, skuId, availableEach);
        ledger.setBalance(reservedBucket, skuId, reservedEach);
        frozen.remove(new Key(dcId, skuId));

        return Json.obj(
                "dc_id", dcId,
                "sku_id", skuId,
                "frozen", Boolean.FALSE,
                "available_each", availableEach,
                "reserved_each", reservedEach);
    }
}
