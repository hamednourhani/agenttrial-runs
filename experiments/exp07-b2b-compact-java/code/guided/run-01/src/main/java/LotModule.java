import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Lot-level expiry tracking for DC inventory: lot receipts, First-Expired-First-Out
 * reservation of eligible lots, and quarantine of expired stock into LOSS:EXPIRED.
 */
public final class LotModule {

    private static final String STATUS_RESERVED = "RESERVED";

    /** A tracked lot: one (dc_id, sku_id) pair with an expiry date and three quantities. */
    public static final class Lot {
        public final String lotId;
        public final String dcId;
        public final String skuId;
        public final String expiryDate;
        public long availableEach;
        public long reservedEach;
        public long expiredEach;

        Lot(String lotId, String dcId, String skuId, String expiryDate, long availableEach) {
            this.lotId = lotId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.expiryDate = expiryDate;
            this.availableEach = availableEach;
        }
    }

    /** FEFO consumption order: earliest expiry first, ties broken by lot_id ascending. */
    public static final Comparator<Lot> FEFO_ORDER = (a, b) -> {
        int byExpiry = IsoDate.compare(a.expiryDate, b.expiryDate);
        if (byExpiry != 0) {
            return byExpiry;
        }
        return a.lotId.compareTo(b.lotId);
    };

    private record Allocation(Lot lot, long quantityEach) {
    }

    /** One lot consumption recorded against a PO, so a release can restore the lot. */
    private record LotHold(String lotId, long quantityEach) {
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final ReconciliationModule reconciliation;
    private final PurchasingModule purchasing;
    private final BusinessClock clock;
    private final CreditModule credit;
    private final OutboxModule outbox;
    private final Map<String, Lot> lots = new LinkedHashMap<>();
    /** po_id -> lot holds taken by reserve_fefo_po, in FEFO plan order. */
    private final Map<String, List<LotHold>> holdsByPo = new LinkedHashMap<>();

    public LotModule(CatalogModule catalog, StockLedger ledger, ReconciliationModule reconciliation,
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

    /**
     * Restores every lot hold taken by a FEFO reservation (reserved_each -> available_each)
     * and returns the total restored Each. Unknown/absent holds are a no-op.
     */
    public long releaseLotAllocations(String poId) {
        List<LotHold> holds = holdsByPo.remove(poId);
        if (holds == null) {
            return 0L;
        }
        long restored = 0L;
        for (LotHold hold : holds) {
            Lot lot = lots.get(hold.lotId());
            if (lot == null) {
                continue;
            }
            long quantity = hold.quantityEach();
            lot.reservedEach -= quantity;
            lot.availableEach += quantity;
            restored += quantity;
        }
        return restored;
    }

    /** All lots tracked at one (dc_id, sku_id) pair, in insertion order. */
    public List<Lot> lotsAt(String dcId, String skuId) {
        List<Lot> result = new ArrayList<>();
        for (Lot lot : lots.values()) {
            if (lot.dcId.equals(dcId) && lot.skuId.equals(skuId)) {
                result.add(lot);
            }
        }
        return result;
    }

    public Object receiveLot(Map<String, Object> body) {
        Req r = new Req(body);
        String lotId = r.nonEmptyString("lot_id");
        if (lots.containsKey(lotId)) {
            throw ApiException.duplicate("lot already exists: " + lotId);
        }
        String dcId = r.nonEmptyString("dc_id");
        catalog.requireDc(dcId);
        String skuId = r.nonEmptyString("sku_id");
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        String expiryDate = IsoDate.require(r.raw("expiry_date"), "'expiry_date'");
        String supplierId = r.optionalNonEmptyString("supplier_id");
        requireNotFrozen(dcId, skuId);
        long quantityEach = catalog.toEach(sku, quantity, unit, supplierId);

        // All checks passed: apply atomically.
        ledger.record(ledger.nextAutoMovementId(), StockLedger.EXTERNAL_VENDOR,
                StockLedger.dcAvailable(dcId), skuId, quantityEach);
        Lot lot = new Lot(lotId, dcId, skuId, expiryDate, quantityEach);
        lots.put(lotId, lot);
        return Json.obj(
                "lot_id", lot.lotId,
                "dc_id", lot.dcId,
                "sku_id", lot.skuId,
                "expiry_date", lot.expiryDate,
                "available_each", lot.availableEach,
                "reserved_each", lot.reservedEach,
                "expired_each", lot.expiredEach);
    }

    public Object reserveFefoPo(Map<String, Object> body) {
        Req r = new Req(body);
        String poId = r.nonEmptyString("po_id");
        if (purchasing.hasPo(poId)) {
            throw ApiException.duplicate("PO already exists: " + poId);
        }
        String storeId = r.nonEmptyString("store_id");
        catalog.requireStore(storeId);
        String dcId = r.nonEmptyString("dc_id");
        catalog.requireDc(dcId);
        String skuId = r.nonEmptyString("sku_id");
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        long unitPrice = r.integerAtLeast("unit_price", 0);
        String asOfDate = clock.resolveAsOfDate(r.raw("as_of_date"), "'as_of_date'");
        Long ttlDays = r.optionalIntegral("ttl_days", 1);
        String expiresAt = ttlDays == null ? null : clock.requirePlusDays(ttlDays.longValue());
        String lineSupplier = r.optionalNonEmptyString("supplier_id");
        // The bucket charged is the explicit supplier when given, else the SKU's default.
        String supplierId = lineSupplier == null ? sku.supplierId : lineSupplier;
        requireNotFrozen(dcId, skuId);

        long quantityEach = catalog.toEach(sku, quantity, unit, supplierId);
        long multiple = sku.orderMultipleEach;
        if (quantityEach % multiple != 0L) {
            throw ApiException.validation("quantity " + quantityEach + " for sku " + skuId
                    + " is not a multiple of order_multiple_each " + multiple);
        }
        long totalCost;
        try {
            totalCost = Math.multiplyExact(quantityEach, unitPrice);
        } catch (ArithmeticException e) {
            throw ApiException.validation("total cost overflow");
        }
        credit.requireHeadroom(storeId, supplierId, totalCost);

        // FEFO plan over eligible lots only (never expired or untracked stock).
        List<Lot> eligible = eligibleLots(dcId, skuId, asOfDate);
        List<Allocation> plan = new ArrayList<>();
        long remaining = quantityEach;
        long plannable = 0L;
        for (Lot lot : eligible) {
            if (remaining <= 0L) {
                break;
            }
            long take = Math.min(lot.availableEach, remaining);
            if (take <= 0L) {
                continue;
            }
            plan.add(new Allocation(lot, take));
            remaining -= take;
            plannable += take;
        }
        if (remaining > 0L) {
            throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                    "insufficient eligible lot stock for sku " + skuId + " in DC " + dcId
                            + ": eligible=" + plannable + ", requested=" + quantityEach);
        }

        // All checks passed: apply atomically, one ledger movement per consumed lot.
        String availableBucket = StockLedger.dcAvailable(dcId);
        String reservedBucket = StockLedger.dcReserved(dcId);
        List<Object> lotAllocations = new ArrayList<>();
        List<LotHold> holds = new ArrayList<>();
        for (Allocation allocation : plan) {
            Lot lot = allocation.lot();
            long allocated = allocation.quantityEach();
            lot.availableEach -= allocated;
            lot.reservedEach += allocated;
            ledger.record(ledger.nextAutoMovementId(), availableBucket, reservedBucket, skuId, allocated);
            holds.add(new LotHold(lot.lotId, allocated));
            lotAllocations.add(Json.obj(
                    "lot_id", lot.lotId,
                    "expiry_date", lot.expiryDate,
                    "quantity_each", allocated));
        }
        credit.charge(storeId, supplierId, totalCost);

        Map<String, Object> po = Json.obj(
                "po_id", poId,
                "store_id", storeId,
                "dc_id", dcId,
                "status", STATUS_RESERVED,
                "total_cost", totalCost,
                "lines", List.of(Json.obj("sku_id", skuId, "quantity_each", quantityEach)));
        purchasing.registerPo(po);
        purchasing.recordCreditCharge(poId, Map.<String, Long>of(supplierId, totalCost));
        purchasing.recordSupplierEach(poId,
                Map.<String, Map<String, Long>>of(skuId, Map.<String, Long>of(supplierId, quantityEach)));
        purchasing.markLotAllocated(poId);
        purchasing.setExpiresAt(poId, expiresAt);
        holdsByPo.put(poId, holds);
        outbox.append(OutboxModule.PO_RESERVED, poId, storeId, dcId, skuId, quantityEach, totalCost);

        return Json.obj(
                "po_id", poId,
                "store_id", storeId,
                "dc_id", dcId,
                "sku_id", skuId,
                "status", STATUS_RESERVED,
                "total_cost", totalCost,
                "quantity_each", quantityEach,
                "lot_allocations", lotAllocations);
    }

    public Object quarantineExpiredLots(Map<String, Object> body) {
        Req r = new Req(body);
        String dcId = r.nonEmptyString("dc_id");
        catalog.requireDc(dcId);
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireSku(skuId);
        String asOfDate = clock.resolveAsOfDate(r.raw("as_of_date"), "'as_of_date'");

        List<Lot> expired = new ArrayList<>();
        for (Lot lot : lotsAt(dcId, skuId)) {
            if (lot.availableEach > 0L && IsoDate.compare(lot.expiryDate, asOfDate) <= 0) {
                expired.add(lot);
            }
        }
        expired.sort((a, b) -> a.lotId.compareTo(b.lotId));

        String availableBucket = StockLedger.dcAvailable(dcId);
        long quarantinedTotal = 0L;
        List<Object> quarantinedLots = new ArrayList<>();
        for (Lot lot : expired) {
            long moved = lot.availableEach;
            lot.availableEach = 0L;
            lot.expiredEach += moved;
            ledger.record(ledger.nextAutoMovementId(), availableBucket, StockLedger.LOSS_EXPIRED,
                    skuId, moved);
            quarantinedTotal += moved;
            quarantinedLots.add(Json.obj("lot_id", lot.lotId, "quarantined_each", moved));
        }

        return Json.obj(
                "dc_id", dcId,
                "sku_id", skuId,
                "as_of_date", asOfDate,
                "quarantined_each", quarantinedTotal,
                "lots", quarantinedLots);
    }

    // ------------------------------------------------------------- internals

    /** Lots with stock left that are still eligible on as_of_date, in FEFO order. */
    private List<Lot> eligibleLots(String dcId, String skuId, String asOfDate) {
        List<Lot> eligible = new ArrayList<>();
        for (Lot lot : lotsAt(dcId, skuId)) {
            if (lot.availableEach > 0L && IsoDate.compare(lot.expiryDate, asOfDate) > 0) {
                eligible.add(lot);
            }
        }
        eligible.sort(FEFO_ORDER);
        return eligible;
    }

    private void requireNotFrozen(String dcId, String skuId) {
        if (reconciliation.isFrozen(dcId, skuId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "sku " + skuId + " at DC " + dcId + " is frozen pending reconciliation");
        }
    }
}
