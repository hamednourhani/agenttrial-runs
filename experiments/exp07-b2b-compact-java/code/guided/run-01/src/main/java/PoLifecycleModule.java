import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Post-submission PO lifecycle: pre-dispatch cancellation (including cascade cancellation
 * of split roots) and decrease-only amendments of a live reservation.
 *
 * All operations are atomic: every validation runs before any ledger movement, credit
 * refund, lot restoration or status change. The shared {@link Release} primitive is also
 * used by the business-clock expiry sweep so cancellation and expiry restore state
 * identically.
 */
public final class PoLifecycleModule {

    public static final String RESERVED = "RESERVED";
    public static final String STAGED = "STAGED";
    public static final String BACKORDERED = "BACKORDERED";
    private static final String SPLIT = "SPLIT";
    private static final String PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED";
    private static final String CANCELLED = "CANCELLED";
    private static final String EXPIRED = "EXPIRED";

    /** Statuses a plain (non-root) PO may be cancelled from. */
    private static final Set<String> CANCELLABLE_CHILD_STATUSES = Set.of(RESERVED, STAGED, BACKORDERED);
    /** Root statuses whose children are cascade-cancelled. */
    private static final Set<String> SPLIT_ROOT_STATUSES = Set.of(SPLIT, PARTIALLY_CANCELLED);

    /** Stock Each released and credit refunded by one reservation release. */
    public record Release(long releasedEach, long refundedCredit) {
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final PurchasingModule purchasing;
    private final LotModule lots;
    private final CreditModule credit;
    private final OutboxModule outbox;

    public PoLifecycleModule(CatalogModule catalog, StockLedger ledger, PurchasingModule purchasing,
                             LotModule lots, CreditModule credit, OutboxModule outbox) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.purchasing = purchasing;
        this.lots = lots;
        this.credit = credit;
        this.outbox = outbox;
    }

    // ------------------------------------------------------------- cancel_po

    public Object cancelPo(Map<String, Object> body) {
        Req r = new Req(body);
        String poId = r.nonEmptyString("po_id");
        r.nonEmptyString("reason");
        Map<String, Object> po = purchasing.requirePo(poId);
        String status = statusOf(po);

        if (SPLIT_ROOT_STATUSES.contains(status)) {
            return cancelSplitRoot(poId, po);
        }
        if (!CANCELLABLE_CHILD_STATUSES.contains(status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "PO " + poId + " cannot be cancelled from status " + status);
        }

        // Validate first (status already checked), then release and flip to CANCELLED.
        Release rel = release(po);
        po.put("status", CANCELLED);
        refreshCancelledRoot(poId);
        appendCancelled(poId, po, rel);
        return Json.obj(
                "po_id", poId,
                "status", CANCELLED,
                "released_each", rel.releasedEach(),
                "refunded_credit", rel.refundedCredit());
    }

    /**
     * Cascade cancellation of a SPLIT / PARTIALLY_CANCELLED root: every non-cancelled child
     * is cancelled atomically. A child that can no longer be cancelled (e.g. dispatched or
     * expired) rejects the whole request with zero side effects.
     */
    private Object cancelSplitRoot(String rootId, Map<String, Object> root) {
        List<String> children = purchasing.childrenOf(rootId);
        List<Map<String, Object>> toCancel = new ArrayList<>();
        for (String childId : children) {
            Map<String, Object> child = purchasing.requirePo(childId);
            String childStatus = statusOf(child);
            if (CANCELLED.equals(childStatus)) {
                continue;
            }
            if (!CANCELLABLE_CHILD_STATUSES.contains(childStatus)) {
                throw new ApiException(ApiException.INVALID_STATE,
                        "child PO " + childId + " of " + rootId + " cannot be cancelled from status "
                                + childStatus);
            }
            toCancel.add(child);
        }

        long releasedEach = 0L;
        long refundedCredit = 0L;
        for (Map<String, Object> child : toCancel) {
            Release rel = release(child);
            child.put("status", CANCELLED);
            releasedEach += rel.releasedEach();
            refundedCredit += rel.refundedCredit();
            appendCancelled(String.valueOf(child.get("po_id")), child, rel);
        }
        root.put("status", CANCELLED);
        return Json.obj(
                "po_id", rootId,
                "status", CANCELLED,
                "released_each", releasedEach,
                "refunded_credit", refundedCredit);
    }

    /**
     * After a child PO is cancelled, a SPLIT root becomes CANCELLED when every child is now
     * CANCELLED and PARTIALLY_CANCELLED otherwise.
     */
    private void refreshCancelledRoot(String poId) {
        String parentId = purchasing.parentOf(poId);
        if (parentId == null) {
            return;
        }
        Map<String, Object> parent = purchasing.requirePo(parentId);
        if (!SPLIT_ROOT_STATUSES.contains(statusOf(parent))) {
            return;
        }
        boolean allCancelled = true;
        for (String childId : purchasing.childrenOf(parentId)) {
            if (!CANCELLED.equals(statusOf(purchasing.requirePo(childId)))) {
                allCancelled = false;
                break;
            }
        }
        parent.put("status", allCancelled ? CANCELLED : PARTIALLY_CANCELLED);
    }

    // -------------------------------------------------------------- amend_po

    public Object amendPo(Map<String, Object> body) {
        Req r = new Req(body);
        String poId = r.nonEmptyString("po_id");
        Map<String, Object> po = purchasing.requirePo(poId);
        String status = statusOf(po);
        if (!RESERVED.equals(status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "PO " + poId + " cannot be amended from status " + status);
        }
        if (po.get("children") != null || !purchasing.childrenOf(poId).isEmpty()) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "split root PO " + poId + " cannot be amended; amend its child POs instead");
        }
        if (purchasing.isLotAllocated(poId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "FEFO lot-allocated PO " + poId + " cannot be amended");
        }

        // Parse the amendment lines, aggregating repeated SKUs in first-seen order.
        List<Object> rawLines = r.requireList("lines");
        if (rawLines.isEmpty()) {
            throw ApiException.validation("'lines' must be a non-empty list");
        }
        Map<String, Long> amended = new LinkedHashMap<>();
        Map<String, CatalogModule.Sku> skuById = new LinkedHashMap<>();
        for (int i = 0; i < rawLines.size(); i++) {
            String what = "lines[" + i + "]";
            Map<String, Object> line = Req.asObject(rawLines.get(i), what);
            String skuId = Req.nonEmptyStringFrom(line, "sku_id", what + ".sku_id");
            CatalogModule.Sku sku = catalog.requireSku(skuId);
            long quantity = Req.positiveIntegerFrom(line, "quantity", what + ".quantity");
            String unit = Units.requireUnit(line.get("unit"), what + ".unit");
            String supplierId = Req.optionalNonEmptyStringFrom(line, "supplier_id", what + ".supplier_id");
            long each = catalog.toEach(sku, quantity, unit, supplierId);
            Long previous = amended.get(skuId);
            long combined;
            try {
                combined = Math.addExact(previous == null ? 0L : previous.longValue(), each);
            } catch (ArithmeticException e) {
                throw ApiException.validation("quantity overflow for sku " + skuId);
            }
            amended.put(skuId, combined);
            skuById.put(skuId, sku);
        }

        // Existing PO lines, in PO order: the amendment may only shrink these.
        Map<String, Long> existing = new LinkedHashMap<>();
        for (Map<String, Object> line : PurchasingModule.linesOf(po)) {
            String skuId = String.valueOf(line.get("sku_id"));
            long each = PurchasingModule.lineQuantityEach(line);
            Long previous = existing.get(skuId);
            existing.put(skuId, previous == null ? each : previous.longValue() + each);
        }

        for (Map.Entry<String, Long> entry : amended.entrySet()) {
            String skuId = entry.getKey();
            Long old = existing.get(skuId);
            if (old == null) {
                throw ApiException.validation("sku " + skuId + " is not on PO " + poId
                        + "; amendments cannot introduce new SKUs");
            }
            if (entry.getValue().longValue() > old.longValue()) {
                throw ApiException.validation("quantity for sku " + skuId + " would increase from "
                        + old + " to " + entry.getValue() + "; amendments are decrease-only");
            }
            long multiple = skuById.get(skuId).orderMultipleEach;
            if (entry.getValue().longValue() % multiple != 0L) {
                throw ApiException.validation("quantity " + entry.getValue() + " for sku " + skuId
                        + " is not a multiple of order_multiple_each " + multiple);
            }
        }

        // Resulting lines keep the existing SKU order and drop SKUs reduced to zero.
        Map<String, Long> resulting = new LinkedHashMap<>();
        long oldTotal = 0L;
        long newTotal = 0L;
        for (Map.Entry<String, Long> entry : existing.entrySet()) {
            String skuId = entry.getKey();
            oldTotal += entry.getValue().longValue();
            long quantity = amended.containsKey(skuId) ? amended.get(skuId).longValue() : 0L;
            if (quantity > 0L) {
                resulting.put(skuId, quantity);
                newTotal += quantity;
            }
        }
        if (newTotal == 0L) {
            throw ApiException.validation("amendment would leave PO " + poId + " with no quantity");
        }
        if (newTotal >= oldTotal) {
            throw ApiException.validation("amendment makes no net reduction on PO " + poId);
        }

        long unitPrice = unitPriceOf(po, poId, oldTotal);
        long releasedEach;
        long newTotalCost;
        try {
            releasedEach = Math.subtractExact(oldTotal, newTotal);
            newTotalCost = Math.multiplyExact(newTotal, unitPrice);
        } catch (ArithmeticException e) {
            throw ApiException.validation("amendment cost overflow for PO " + poId);
        }

        // Attribute the shrink per supplier so each charged (store, supplier) bucket is
        // refunded exactly what its released lines were charged.
        Map<String, Map<String, Long>> existingBreakdown = supplierBreakdown(poId, existing);
        Map<String, Map<String, Long>> newBreakdown = new LinkedHashMap<>();
        Map<String, Long> releasedBySupplier = new LinkedHashMap<>();
        Map<String, Long> refundBySupplier = new LinkedHashMap<>();
        for (Map.Entry<String, Long> entry : existing.entrySet()) {
            String skuId = entry.getKey();
            long remainingNew = resulting.getOrDefault(skuId, 0L);
            Map<String, Long> newBySupplier = new LinkedHashMap<>();
            for (Map.Entry<String, Long> supplierEntry : existingBreakdown.get(skuId).entrySet()) {
                long original = supplierEntry.getValue().longValue();
                long kept = Math.min(remainingNew, original);
                if (kept > 0L) {
                    newBySupplier.put(supplierEntry.getKey(), kept);
                    remainingNew -= kept;
                }
                long released = original - kept;
                if (released > 0L) {
                    addTo(releasedBySupplier, supplierEntry.getKey(), released);
                }
            }
            if (!newBySupplier.isEmpty()) {
                newBreakdown.put(skuId, newBySupplier);
            }
        }
        for (Map.Entry<String, Long> entry : releasedBySupplier.entrySet()) {
            long amount;
            try {
                amount = Math.multiplyExact(entry.getValue().longValue(), unitPrice);
            } catch (ArithmeticException e) {
                throw ApiException.validation("amendment cost overflow for PO " + poId);
            }
            refundBySupplier.put(entry.getKey(), amount);
        }

        // All checks passed: apply atomically.
        String dcId = String.valueOf(po.get("dc_id"));
        String reservedBucket = StockLedger.dcReserved(dcId);
        String availableBucket = StockLedger.dcAvailable(dcId);
        for (Map.Entry<String, Long> entry : existing.entrySet()) {
            String skuId = entry.getKey();
            long quantity = amended.containsKey(skuId) ? amended.get(skuId).longValue() : 0L;
            long delta = entry.getValue().longValue() - quantity;
            if (delta > 0L) {
                ledger.record(ledger.nextAutoMovementId(), reservedBucket, availableBucket, skuId, delta);
            }
        }
        String storeId = String.valueOf(po.get("store_id"));
        catalog.requireStore(storeId);
        long refundedCredit = 0L;
        for (Map.Entry<String, Long> entry : refundBySupplier.entrySet()) {
            long refunded = credit.refund(storeId, entry.getKey(), entry.getValue().longValue());
            refundedCredit += refunded;
            purchasing.reduceCreditCharge(poId, entry.getKey(), refunded);
        }
        purchasing.recordSupplierEach(poId, newBreakdown);

        List<Object> linesOut = new ArrayList<>();
        for (Map.Entry<String, Long> entry : resulting.entrySet()) {
            linesOut.add(Json.obj("sku_id", entry.getKey(), "quantity_each", entry.getValue().longValue()));
        }
        String eventSku = OutboxModule.singleSkuOfPo(po);
        po.put("lines", linesOut);
        po.put("total_cost", newTotalCost);
        outbox.append(OutboxModule.PO_AMENDED, poId, storeId, dcId, eventSku, releasedEach,
                refundedCredit);

        return Json.obj(
                "po_id", poId,
                "status", RESERVED,
                "released_each", releasedEach,
                "refunded_credit", refundedCredit,
                "total_cost", newTotalCost,
                "lines", linesOut);
    }

    // ------------------------------------------------------- shared release

    /**
     * Full release semantics for one PO reservation: reserved (or staged) stock returns to
     * the DC's AVAILABLE bucket, FEFO lot holds are restored, and every (store, supplier)
     * credit bucket the PO charged is refunded exactly that amount (floored at zero).
     */
    public Release release(Map<String, Object> po) {
        String status = statusOf(po);
        if (BACKORDERED.equals(status)) {
            return new Release(0L, 0L);
        }
        String dcId = String.valueOf(po.get("dc_id"));
        String toBucket = StockLedger.dcAvailable(dcId);
        String fromBucket;
        if (RESERVED.equals(status)) {
            fromBucket = StockLedger.dcReserved(dcId);
        } else if (STAGED.equals(status)) {
            fromBucket = StockLedger.dcOutboundStaging(dcId);
        } else {
            return new Release(0L, 0L);
        }

        long releasedEach = 0L;
        for (Map<String, Object> line : PurchasingModule.linesOf(po)) {
            String skuId = String.valueOf(line.get("sku_id"));
            long quantity = PurchasingModule.lineQuantityEach(line);
            if (quantity <= 0L) {
                continue;
            }
            ledger.record(ledger.nextAutoMovementId(), fromBucket, toBucket, skuId, quantity);
            releasedEach += quantity;
        }
        if (RESERVED.equals(status)) {
            // Only FEFO reservations hold lot quantities; the call is a no-op otherwise.
            lots.releaseLotAllocations(String.valueOf(po.get("po_id")));
        }

        String storeId = String.valueOf(po.get("store_id"));
        catalog.requireStore(storeId);
        long refundedCredit = refundChargedBuckets(storeId, String.valueOf(po.get("po_id")), po);
        return new Release(releasedEach, refundedCredit);
    }

    /**
     * Refunds the exact (store, supplier) buckets a PO charged. POs registered without a
     * credit record fall back to refunding total_cost from the first line's SKU supplier.
     */
    private long refundChargedBuckets(String storeId, String poId, Map<String, Object> po) {
        Map<String, Long> charged = purchasing.creditChargeOf(poId);
        long refundedTotal = 0L;
        if (charged != null && !charged.isEmpty()) {
            for (Map.Entry<String, Long> entry : charged.entrySet()) {
                long refunded = credit.refund(storeId, entry.getKey(), entry.getValue().longValue());
                refundedTotal += refunded;
                purchasing.reduceCreditCharge(poId, entry.getKey(), refunded);
            }
            return refundedTotal;
        }
        long amount = PurchasingModule.longField(po, "total_cost");
        if (amount <= 0L) {
            return 0L;
        }
        return credit.refund(storeId, firstLineSupplier(po), amount);
    }

    /** Registered default supplier of the first SKU on a PO (fallback credit attribution). */
    private String firstLineSupplier(Map<String, Object> po) {
        for (Map<String, Object> line : PurchasingModule.linesOf(po)) {
            Object skuId = line.get("sku_id");
            if (skuId instanceof String s) {
                return catalog.requireSku(s).supplierId;
            }
        }
        throw new ApiException(ApiException.INTERNAL_ERROR,
                "PO " + po.get("po_id") + " carries no line to attribute credit to");
    }

    /**
     * Clock-driven expiry of one RESERVED PO: full release semantics plus the EXPIRED
     * status and the parent root status refresh.
     */
    public Release expire(String poId) {
        Map<String, Object> po = purchasing.requirePo(poId);
        if (!RESERVED.equals(statusOf(po))) {
            return new Release(0L, 0L);
        }
        Release rel = release(po);
        po.put("status", EXPIRED);
        refreshExpiredRoot(poId);
        outbox.append(OutboxModule.PO_EXPIRED, poId, OutboxModule.textOf(po.get("store_id")),
                OutboxModule.textOf(po.get("dc_id")), OutboxModule.singleSkuOfPo(po), rel.releasedEach(),
                rel.refundedCredit());
        return rel;
    }

    /** Appends the PO_CANCELLED event for one leaf PO that was actually cancelled. */
    private void appendCancelled(String poId, Map<String, Object> po, Release rel) {
        outbox.append(OutboxModule.PO_CANCELLED, poId, OutboxModule.textOf(po.get("store_id")),
                OutboxModule.textOf(po.get("dc_id")), OutboxModule.singleSkuOfPo(po), rel.releasedEach(),
                rel.refundedCredit());
    }

    /**
     * After a child expires: an all-EXPIRED root becomes EXPIRED, an all-CANCELLED root
     * becomes CANCELLED, any other mix stays PARTIALLY_CANCELLED.
     */
    private void refreshExpiredRoot(String poId) {
        String parentId = purchasing.parentOf(poId);
        if (parentId == null) {
            return;
        }
        Map<String, Object> parent = purchasing.requirePo(parentId);
        if (!SPLIT_ROOT_STATUSES.contains(statusOf(parent))) {
            return;
        }
        boolean allExpired = true;
        boolean allCancelled = true;
        for (String childId : purchasing.childrenOf(parentId)) {
            String childStatus = statusOf(purchasing.requirePo(childId));
            if (!EXPIRED.equals(childStatus)) {
                allExpired = false;
            }
            if (!CANCELLED.equals(childStatus)) {
                allCancelled = false;
            }
        }
        if (allExpired) {
            parent.put("status", EXPIRED);
        } else if (allCancelled) {
            parent.put("status", CANCELLED);
        } else {
            parent.put("status", PARTIALLY_CANCELLED);
        }
    }

    // ------------------------------------------------------------- internals

    /**
     * Per-(sku, supplier) attribution of a PO's existing lines. POs whose lines were
     * recorded without a supplier breakdown attribute everything to the SKU's default
     * registered supplier.
     */
    private Map<String, Map<String, Long>> supplierBreakdown(String poId, Map<String, Long> existing) {
        Map<String, Map<String, Long>> recorded = purchasing.supplierEachOf(poId);
        Map<String, Map<String, Long>> breakdown = new LinkedHashMap<>();
        for (Map.Entry<String, Long> entry : existing.entrySet()) {
            String skuId = entry.getKey();
            Map<String, Long> recordedBySku = recorded.get(skuId);
            if (recordedBySku != null && !recordedBySku.isEmpty()) {
                breakdown.put(skuId, new LinkedHashMap<>(recordedBySku));
            } else {
                Map<String, Long> single = new LinkedHashMap<>();
                single.put(catalog.requireSku(skuId).supplierId, entry.getValue());
                breakdown.put(skuId, single);
            }
        }
        return breakdown;
    }

    private static void addTo(Map<String, Long> totals, String key, long amount) {
        Long previous = totals.get(key);
        totals.put(key, previous == null ? amount : previous.longValue() + amount);
    }

    private long unitPriceOf(Map<String, Object> po, String poId, long totalEach) {
        Long recorded = purchasing.unitPriceOf(poId);
        if (recorded != null) {
            return recorded.longValue();
        }
        return totalEach > 0L ? PurchasingModule.longField(po, "total_cost") / totalEach : 0L;
    }

    private static String statusOf(Map<String, Object> po) {
        Object status = po.get("status");
        return status instanceof String s ? s : String.valueOf(status);
    }
}
