import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * Store receipt discrepancy recording: splits a dispatched PO line into sellable units
 * arriving at the store and unsellable loss (damaged + short) with strict conservation
 * of units. Only positive quantity legs are appended to the ledger.
 */
public final class DiscrepancyModule {

    private final PurchasingModule purchasing;
    private final StockLedger ledger;
    private final OutboxModule outbox;
    private final Set<String> receiptIds = new HashSet<>();

    public DiscrepancyModule(PurchasingModule purchasing, StockLedger ledger, OutboxModule outbox) {
        this.purchasing = purchasing;
        this.ledger = ledger;
        this.outbox = outbox;
    }

    public Object recordStoreDiscrepancyReceipt(Map<String, Object> body) {
        Req r = new Req(body);
        String receiptId = r.nonEmptyString("receipt_id");
        if (receiptIds.contains(receiptId)) {
            throw ApiException.duplicate("receipt already recorded: " + receiptId);
        }
        String poId = r.nonEmptyString("po_id");
        String skuId = r.nonEmptyString("sku_id");
        long goodEach = r.integerAtLeast("good_each", 0);
        long damagedEach = r.integerAtLeast("damaged_each", 0);

        Map<String, Object> po = purchasing.requirePo(poId);
        Object statusValue = po.get("status");
        String status = statusValue instanceof String s ? s : String.valueOf(statusValue);
        if (!"DISPATCHED".equals(status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "PO " + poId + " cannot record a discrepancy receipt from status " + status);
        }
        Long shippedValue = PurchasingModule.lineQuantityEachFor(po, skuId);
        if (shippedValue == null) {
            throw ApiException.notFound("PO " + poId + " has no line for sku " + skuId);
        }
        long shippedEach = shippedValue.longValue();

        long accounted;
        try {
            accounted = Math.addExact(goodEach, damagedEach);
        } catch (ArithmeticException e) {
            throw ApiException.validation("good_each + damaged_each overflow");
        }
        if (accounted > shippedEach) {
            throw ApiException.validation("good_each + damaged_each (" + accounted
                    + ") exceeds shipped_each (" + shippedEach + ") for sku " + skuId
                    + " on PO " + poId);
        }

        long shortEach = shippedEach - accounted;
        long lossEach = damagedEach + shortEach;
        long lossAmount;
        try {
            lossAmount = Math.multiplyExact(lossEach, unitPriceOf(po, poId));
        } catch (ArithmeticException e) {
            throw ApiException.validation("discrepancy loss amount overflow for PO " + poId);
        }
        String storeId = (String) po.get("store_id");
        String storeBucket = StockLedger.storeOnHand(storeId);

        // All checks passed: apply atomically (only positive legs are appended).
        if (goodEach > 0L) {
            ledger.record(ledger.nextAutoMovementId(), StockLedger.IN_TRANSIT, storeBucket,
                    skuId, goodEach);
        }
        if (lossEach > 0L) {
            ledger.record(ledger.nextAutoMovementId(), StockLedger.IN_TRANSIT,
                    StockLedger.LOSS_UNSELLABLE, skuId, lossEach);
        }
        String newStatus = lossEach > 0L ? "DELIVERED_WITH_DISCREPANCY" : "DELIVERED";
        po.put("status", newStatus);
        receiptIds.add(receiptId);
        outbox.append(OutboxModule.DISCREPANCY_RECORDED, poId, storeId,
                OutboxModule.textOf(po.get("dc_id")), skuId, lossEach, lossAmount);

        return Json.obj(
                "receipt_id", receiptId,
                "po_id", poId,
                "store_id", storeId,
                "sku_id", skuId,
                "shipped_each", shippedEach,
                "good_each", goodEach,
                "damaged_each", damagedEach,
                "short_each", shortEach,
                "status", newStatus);
    }

    /** Unit price captured at submit_po time, with a total-cost fallback for foreign POs. */
    private long unitPriceOf(Map<String, Object> po, String poId) {
        Long recorded = purchasing.unitPriceOf(poId);
        if (recorded != null) {
            return recorded.longValue();
        }
        long totalEach = PurchasingModule.totalLineEach(po);
        return totalEach > 0L ? PurchasingModule.longField(po, "total_cost") / totalEach : 0L;
    }
}
