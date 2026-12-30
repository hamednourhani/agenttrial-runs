import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Reverse logistics (RMA): store stock is moved into DC quarantine with a credit value,
 * then disposed either back into DC available stock (RESTOCK, freeze-guarded) or out to
 * the SKU's supplier as VENDOR_CREDIT. Disposal reverses the store credit used.
 */
public final class RmaModule {

    private static final String IN_QUARANTINE = "IN_QUARANTINE";
    private static final String RESTOCKED = "RESTOCKED";
    private static final String RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR";

    private static final String DISPOSITION_RESTOCK = "RESTOCK";
    private static final String DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR";

    /** One RMA: a quantity of a SKU travelling from a store back through a DC. */
    private static final class Rma {
        final String rmaId;
        final String storeId;
        final String dcId;
        final String skuId;
        final long quantityEach;
        final long totalCredit;
        final String reason;
        String status = IN_QUARANTINE;

        Rma(String rmaId, String storeId, String dcId, String skuId, long quantityEach,
            long totalCredit, String reason) {
            this.rmaId = rmaId;
            this.storeId = storeId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.quantityEach = quantityEach;
            this.totalCredit = totalCredit;
            this.reason = reason;
        }

        Map<String, Object> snapshot() {
            return Json.obj(
                    "rma_id", rmaId,
                    "store_id", storeId,
                    "dc_id", dcId,
                    "sku_id", skuId,
                    "quantity_each", quantityEach,
                    "total_credit", totalCredit,
                    "reason", reason,
                    "status", status);
        }
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final ReconciliationModule reconciliation;
    private final CreditModule credit;
    private final OutboxModule outbox;
    private final Map<String, Rma> rmas = new LinkedHashMap<>();

    public RmaModule(CatalogModule catalog, StockLedger ledger, ReconciliationModule reconciliation,
                     CreditModule credit, OutboxModule outbox) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.reconciliation = reconciliation;
        this.credit = credit;
        this.outbox = outbox;
    }

    public Object createRma(Map<String, Object> body) {
        Req r = new Req(body);
        String rmaId = r.nonEmptyString("rma_id");
        if (rmas.containsKey(rmaId)) {
            throw ApiException.duplicate("RMA already exists: " + rmaId);
        }
        String storeId = r.nonEmptyString("store_id");
        String dcId = r.nonEmptyString("dc_id");
        String skuId = r.nonEmptyString("sku_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        long unitCredit = r.integerAtLeast("unit_credit", 0);
        String reason = r.nonEmptyString("reason");

        catalog.requireStore(storeId);
        catalog.requireDc(dcId);
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        long quantityEach = sku.toEach(quantity, unit);
        long totalCredit;
        try {
            totalCredit = Math.multiplyExact(quantityEach, unitCredit);
        } catch (ArithmeticException e) {
            throw ApiException.validation("total credit overflow");
        }

        String storeBucket = StockLedger.storeOnHand(storeId);
        long onHand = ledger.balance(storeBucket, skuId);
        if (onHand < quantityEach) {
            throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                    "insufficient store stock for sku " + skuId + " at store " + storeId
                            + ": on_hand=" + onHand + ", requested=" + quantityEach);
        }

        // All checks passed: apply atomically.
        ledger.record(ledger.nextAutoMovementId(), storeBucket, StockLedger.dcQuarantine(dcId),
                skuId, quantityEach);
        Rma rma = new Rma(rmaId, storeId, dcId, skuId, quantityEach, totalCredit, reason);
        rmas.put(rmaId, rma);
        outbox.append(OutboxModule.RMA_CREATED, rmaId, storeId, dcId, skuId, quantityEach, totalCredit);
        return rma.snapshot();
    }

    public Object disposeRma(Map<String, Object> body) {
        Req r = new Req(body);
        String rmaId = r.nonEmptyString("rma_id");
        String disposition = r.nonEmptyString("disposition");
        if (!DISPOSITION_RESTOCK.equals(disposition)
                && !DISPOSITION_RETURN_TO_VENDOR.equals(disposition)) {
            throw ApiException.validation(
                    "'disposition' must be one of RESTOCK, RETURN_TO_VENDOR");
        }
        Rma rma = rmas.get(rmaId);
        if (rma == null) {
            throw ApiException.notFound("RMA not found: " + rmaId);
        }
        if (!IN_QUARANTINE.equals(rma.status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "RMA " + rmaId + " cannot be disposed from status " + rma.status);
        }

        String quarantineBucket = StockLedger.dcQuarantine(rma.dcId);
        CatalogModule.Sku sku = catalog.requireSku(rma.skuId);
        if (DISPOSITION_RESTOCK.equals(disposition)) {
            if (reconciliation.isFrozen(rma.dcId, rma.skuId)) {
                throw new ApiException(ApiException.INVALID_STATE,
                        "sku " + rma.skuId + " at DC " + rma.dcId
                                + " is frozen pending reconciliation");
            }
            ledger.record(ledger.nextAutoMovementId(), quarantineBucket,
                    StockLedger.dcAvailable(rma.dcId), rma.skuId, rma.quantityEach);
            rma.status = RESTOCKED;
        } else {
            ledger.record(ledger.nextAutoMovementId(), quarantineBucket,
                    StockLedger.vendorCredit(sku.supplierId), rma.skuId, rma.quantityEach);
            rma.status = RETURNED_TO_VENDOR;
        }

        catalog.requireStore(rma.storeId);
        // The refund returns to the SKU's default supplier bucket, floored at zero.
        credit.refund(rma.storeId, sku.supplierId, rma.totalCredit);
        outbox.append(OutboxModule.RMA_DISPOSED, rma.rmaId, rma.storeId, rma.dcId, rma.skuId,
                rma.quantityEach, rma.totalCredit);

        Map<String, Object> data = rma.snapshot();
        data.put("store_credit_used", credit.storeCreditUsed(rma.storeId));
        return data;
    }
}
