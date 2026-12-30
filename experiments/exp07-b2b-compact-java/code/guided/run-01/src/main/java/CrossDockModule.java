import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Dock-to-staging cross-docking: inbound supplier deliveries can settle a BACKORDERED store
 * PO straight from the dock into DC:&lt;dc&gt;:OUTBOUND_STAGING (never touching
 * DC:&lt;dc&gt;:AVAILABLE), plus the read-only cross-dock availability view.
 *
 * All validations run before any ledger, credit, SPO or PO change, so rejections are atomic.
 */
public final class CrossDockModule {

    private static final String ACKNOWLEDGED = "ACKNOWLEDGED";
    private static final String PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED";
    private static final String RECEIVED = "RECEIVED";
    private static final String BACKORDERED = "BACKORDERED";
    private static final String STAGED = "STAGED";

    /** Supplier PO statuses that still leave quantity open for a cross-dock receipt. */
    private static final Set<String> RECEIVABLE_SPO_STATUSES =
            Set.of(ACKNOWLEDGED, PARTIALLY_RECEIVED);

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final PurchasingModule purchasing;
    private final ReceivingModule receiving;
    private final ReconciliationModule reconciliation;
    private final AtpModule atp;
    private final BusinessClock clock;
    private final CreditModule credit;
    private final OutboxModule outbox;

    /** target_po_id -> number of partial cross-docks that already produced a "-CD-<n>" child. */
    private final Map<String, Integer> partialChildCounters = new LinkedHashMap<>();

    public CrossDockModule(CatalogModule catalog, StockLedger ledger, PurchasingModule purchasing,
                           ReceivingModule receiving, ReconciliationModule reconciliation, AtpModule atp,
                           BusinessClock clock, CreditModule credit, OutboxModule outbox) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.purchasing = purchasing;
        this.receiving = receiving;
        this.reconciliation = reconciliation;
        this.atp = atp;
        this.clock = clock;
        this.credit = credit;
        this.outbox = outbox;
    }

    public Object receiveCrossDock(Map<String, Object> body) {
        Req r = new Req(body);
        String grnId = r.nonEmptyString("grn_id");
        if (receiving.grnExists(grnId)) {
            throw ApiException.duplicate("GRN already recorded: " + grnId);
        }
        String spoId = r.nonEmptyString("spo_id");
        String targetPoId = r.nonEmptyString("target_po_id");

        ReceivingModule.SupplierPo spo = receiving.supplierPoForUpdate(spoId);
        if (!RECEIVABLE_SPO_STATUSES.contains(spo.status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "supplier PO " + spoId + " cannot be cross-docked from status " + spo.status);
        }

        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        CatalogModule.Sku sku = catalog.requireSku(spo.skuId);
        CatalogModule.SkuPack pack = catalog.resolvePack(sku, spo.supplierId);
        long quantityEach = Units.toEach(unit, quantity, pack.unitsPerCase, pack.casesPerPallet);

        // Supplier PO over-receipt guard.
        long spoRemaining = spo.orderedEach - spo.receivedEach;
        if (quantityEach > spoRemaining) {
            throw new ApiException(ApiException.OVER_RECEIPT,
                    "cross-dock of " + quantityEach + " exceeds remaining " + spoRemaining
                            + " for supplier PO " + spoId);
        }

        // Target PO: backordered, same DC, exactly one line for the SPO's SKU.
        Map<String, Object> targetPo = purchasing.requirePo(targetPoId);
        String targetStatus = String.valueOf(targetPo.get("status"));
        if (!BACKORDERED.equals(targetStatus)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "PO " + targetPoId + " cannot be cross-docked from status " + targetStatus);
        }
        if (!spo.dcId.equals(targetPo.get("dc_id"))) {
            throw ApiException.validation("PO " + targetPoId + " belongs to DC " + targetPo.get("dc_id")
                    + ", not DC " + spo.dcId);
        }
        List<Map<String, Object>> matchingLines = matchingLines(targetPo, spo.skuId);
        if (matchingLines.size() != 1) {
            throw ApiException.validation("PO " + targetPoId + " must have exactly one line for sku "
                    + spo.skuId + " (found " + matchingLines.size() + ")");
        }
        Map<String, Object> line = matchingLines.get(0);
        long lineEach = asLong(line.get("quantity_each"));
        if (quantityEach > lineEach) {
            throw new ApiException(ApiException.OVER_RECEIPT,
                    "cross-dock of " + quantityEach + " exceeds PO " + targetPoId
                            + " line quantity " + lineEach + " for sku " + spo.skuId);
        }
        if (reconciliation.isFrozen(spo.dcId, spo.skuId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "sku " + spo.skuId + " at DC " + spo.dcId + " is frozen pending reconciliation");
        }

        // Store credit guard against the target PO's unit price, charged to the bucket of
        // the supplier that actually delivers the cross-docked goods (the SPO's supplier).
        String storeId = String.valueOf(targetPo.get("store_id"));
        catalog.requireStore(storeId);
        String creditSupplierId = spo.supplierId;
        long unitPrice = unitPriceOf(targetPo, targetPoId);
        long charge = multiply(quantityEach, unitPrice, "cross-dock charge overflow");
        credit.requireHeadroom(storeId, creditSupplierId, charge);

        boolean partial = quantityEach < lineEach;
        long remainingBackorder = partial ? lineEach - quantityEach : 0L;
        long remainingCost = remainingBackorder > 0L
                ? multiply(remainingBackorder, unitPrice, "remaining backorder cost overflow") : 0L;
        long stagedCost = multiply(quantityEach, unitPrice, "staged cost overflow");
        String childId = null;
        int childIndex = 0;
        if (partial) {
            childIndex = partialChildCounters.getOrDefault(targetPoId, 0) + 1;
            childId = targetPoId + "-CD-" + childIndex;
            if (purchasing.hasPo(childId)) {
                throw ApiException.duplicate("staged child PO already exists: " + childId);
            }
        }

        // All checks passed: apply atomically.
        String dockBucket = StockLedger.dcInboundDock(spo.dcId);
        String stagingBucket = StockLedger.dcOutboundStaging(spo.dcId);
        ledger.record(ledger.nextAutoMovementId(), StockLedger.EXTERNAL_VENDOR, dockBucket,
                spo.skuId, quantityEach);
        ledger.record(ledger.nextAutoMovementId(), dockBucket, stagingBucket, spo.skuId, quantityEach);
        spo.receivedEach += quantityEach;
        spo.status = spo.receivedEach == spo.orderedEach ? RECEIVED : PARTIALLY_RECEIVED;
        receiving.recordGrn(grnId);
        credit.charge(storeId, creditSupplierId, charge);

        String stagedPoId;
        if (!partial) {
            stagedPoId = targetPoId;
            targetPo.put("status", STAGED);
            targetPo.put("staged_po_id", targetPoId);
            targetPo.put("remaining_backorder_each", 0L);
            purchasing.recordCreditCharge(targetPoId, Map.<String, Long>of(creditSupplierId, charge));
            purchasing.recordSupplierEach(targetPoId,
                    Map.<String, Map<String, Long>>of(spo.skuId,
                            Map.<String, Long>of(creditSupplierId, quantityEach)));
        } else {
            line.put("quantity_each", remainingBackorder);
            targetPo.put("total_cost", remainingCost);
            targetPo.put("status", BACKORDERED);
            targetPo.put("staged_po_id", childId);
            targetPo.put("remaining_backorder_each", remainingBackorder);
            Map<String, Object> child = Json.obj(
                    "po_id", childId,
                    "store_id", storeId,
                    "dc_id", spo.dcId,
                    "status", STAGED,
                    "total_cost", stagedCost,
                    "lines", List.of(Json.obj("sku_id", spo.skuId, "quantity_each", quantityEach)));
            purchasing.registerStagedPo(child, unitPrice);
            purchasing.recordCreditCharge(childId, Map.<String, Long>of(creditSupplierId, charge));
            purchasing.recordSupplierEach(childId,
                    Map.<String, Map<String, Long>>of(spo.skuId,
                            Map.<String, Long>of(creditSupplierId, quantityEach)));
            purchasing.linkChild(targetPoId, childId);
            partialChildCounters.put(targetPoId, childIndex);
            stagedPoId = childId;
        }
        // The PO that actually became STAGED is the entity of the staging event.
        outbox.append(OutboxModule.PO_STAGED, stagedPoId, storeId, spo.dcId, spo.skuId, quantityEach,
                stagedCost);

        return Json.obj(
                "grn_id", grnId,
                "spo_id", spoId,
                "dc_id", spo.dcId,
                "sku_id", spo.skuId,
                "target_po_id", targetPoId,
                "staged_po_id", stagedPoId,
                "staged_each", quantityEach,
                "remaining_backorder_each", remainingBackorder,
                "spo_status", spo.status);
    }

    public Object getCrossDockAtp(Map<String, Object> body) {
        Req r = new Req(body);
        String dcId = r.nonEmptyString("dc_id");
        catalog.requireDc(dcId);
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireSku(skuId);
        String asOfDate = clock.resolveAsOfDate(r.raw("as_of_date"), "'as_of_date'");

        long availableEach = atp.availableEachOn(dcId, skuId, asOfDate);
        long stagedEach = ledger.balance(StockLedger.dcOutboundStaging(dcId), skuId);
        long inboundDockEach = ledger.balance(StockLedger.dcInboundDock(dcId), skuId);
        // Same formula as get_atp: staged stock is deliberately excluded from net ATP.
        long netAtpEach = availableEach
                + atp.inboundPoEach(dcId, skuId)
                + atp.inTransitInEach(dcId, skuId)
                - atp.backorderedEach(dcId, skuId);

        return Json.obj(
                "dc_id", dcId,
                "sku_id", skuId,
                "as_of_date", asOfDate,
                "available_each", availableEach,
                "staged_each", stagedEach,
                "inbound_dock_each", inboundDockEach,
                "net_atp_each", netAtpEach);
    }

    // ------------------------------------------------------------- internals

    /** Every line of a PO whose sku_id matches, in PO line order. */
    private static List<Map<String, Object>> matchingLines(Map<String, Object> po, String skuId) {
        List<Map<String, Object>> matches = new ArrayList<>();
        Object rawLines = po.get("lines");
        if (!(rawLines instanceof List<?> lines)) {
            return matches;
        }
        for (Object item : lines) {
            if (!(item instanceof Map<?, ?>)) {
                continue;
            }
            Map<String, Object> line = Req.asObject(item, "PO line");
            if (skuId.equals(line.get("sku_id"))) {
                matches.add(line);
            }
        }
        return matches;
    }

    /** Unit price captured at submit_po time, with a total-cost fallback for foreign POs. */
    private long unitPriceOf(Map<String, Object> po, String poId) {
        Long recorded = purchasing.unitPriceOf(poId);
        if (recorded != null) {
            return recorded.longValue();
        }
        long totalEach = PurchasingModule.totalLineEach(po);
        return totalEach > 0L ? asLong(po.get("total_cost")) / totalEach : 0L;
    }

    private static long multiply(long each, long unitPrice, String overflowMessage) {
        try {
            return Math.multiplyExact(each, unitPrice);
        } catch (ArithmeticException e) {
            throw ApiException.validation(overflowMessage);
        }
    }

    private static long asLong(Object value) {
        return value instanceof Long l ? l.longValue() : 0L;
    }
}
