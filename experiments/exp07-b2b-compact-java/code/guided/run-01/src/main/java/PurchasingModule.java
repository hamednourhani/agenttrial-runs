import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Store replenishment PO submission engine: per-supplier credit checks, explicit or
 * affinity-routed DC selection, frozen-SKU guards, atomic single-DC reservation, and
 * deterministic splitting into an immediate child PO plus a backorder child PO.
 *
 * Also owns the shared PO registry and the side state that never belongs in the PO
 * payload: unit prices, per-supplier credit charges, per-supplier line attribution,
 * split parent/child links, FEFO-lot markers and reservation expiry dates.
 */
public final class PurchasingModule {

    private static final String RESERVED = "RESERVED";
    private static final String BACKORDERED = "BACKORDERED";
    private static final String SPLIT = "SPLIT";

    /** One PO line identity used for credit: the SKU bought and the supplier it is bought from. */
    private record LineKey(String skuId, String supplierId) {
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final RoutingModule routing;
    private final ReconciliationModule reconciliation;
    private final BusinessClock clock;
    private final CreditModule credit;
    private final OutboxModule outbox;
    private final Map<String, Map<String, Object>> purchaseOrders = new LinkedHashMap<>();
    /** po_id -> unit price agreed at submit_po time (side registry; not part of the PO payload). */
    private final Map<String, Long> unitPriceByPo = new LinkedHashMap<>();
    /** po_id -> reservation expiry date (side registry; absent means never expires). */
    private final Map<String, String> expiresAtByPo = new LinkedHashMap<>();
    /** child po_id -> split root po_id. */
    private final Map<String, String> parentByPo = new LinkedHashMap<>();
    /** split root po_id -> child po_ids in creation order. */
    private final Map<String, List<String>> childrenByRoot = new LinkedHashMap<>();
    /** po_ids whose reservation is backed by FEFO lot allocations (amend_po rejects these). */
    private final Set<String> lotAllocatedPoIds = new LinkedHashSet<>();
    /** po_id -> supplier_id -> credit charged to that (store, supplier) bucket by the PO. */
    private final Map<String, Map<String, Long>> creditChargedByPo = new LinkedHashMap<>();
    /** po_id -> sku_id -> supplier_id -> quantity_each attributed to that supplier. */
    private final Map<String, Map<String, Map<String, Long>>> supplierEachByPo = new LinkedHashMap<>();

    public PurchasingModule(CatalogModule catalog, StockLedger ledger, RoutingModule routing,
                            ReconciliationModule reconciliation, BusinessClock clock, CreditModule credit,
                            OutboxModule outbox) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.routing = routing;
        this.reconciliation = reconciliation;
        this.clock = clock;
        this.credit = credit;
        this.outbox = outbox;
    }

    public Object submitPo(Map<String, Object> body) {
        Req r = new Req(body);
        String poId = r.nonEmptyString("po_id");
        if (purchaseOrders.containsKey(poId)) {
            throw ApiException.duplicate("PO already exists: " + poId);
        }
        String storeId = r.nonEmptyString("store_id");
        catalog.requireStore(storeId);

        // dc_id is optional: an explicit (non-null) value keeps single-DC rules unchanged.
        String dcId = null;
        if (r.raw("dc_id") != null) {
            dcId = r.nonEmptyString("dc_id");
            catalog.requireDc(dcId);
        }

        long unitPrice = r.integerAtLeast("unit_price", 0);
        boolean allowSplit = r.optionalBool("allow_split", false);
        // Optional reservation TTL: absent/null means the reservation never expires.
        Long ttlDays = r.optionalIntegral("ttl_days", 1);
        String expiresAt = ttlDays == null ? null : clock.requirePlusDays(ttlDays.longValue());
        List<Object> rawLines = r.requireList("lines");
        if (rawLines.isEmpty()) {
            throw ApiException.validation("'lines' must be a non-empty list");
        }

        // Aggregate repeated SKUs in first-seen order, everything converted to Each.
        // Quantities are tracked both per (sku, supplier) — the credit attribution unit —
        // and per SKU, which is the unit of stock movement, order multiples and PO lines.
        Map<LineKey, Long> eachByLineKey = new LinkedHashMap<>();
        Map<String, Long> aggregated = new LinkedHashMap<>();
        Map<String, CatalogModule.Sku> skuById = new LinkedHashMap<>();
        for (int i = 0; i < rawLines.size(); i++) {
            String what = "lines[" + i + "]";
            Map<String, Object> line = Req.asObject(rawLines.get(i), what);
            String skuId = Req.nonEmptyStringFrom(line, "sku_id", what + ".sku_id");
            CatalogModule.Sku sku = catalog.requireSku(skuId);
            long quantity = Req.positiveIntegerFrom(line, "quantity", what + ".quantity");
            String unit = Units.requireUnit(line.get("unit"), what + ".unit");
            String lineSupplier = Req.optionalNonEmptyStringFrom(line, "supplier_id", what + ".supplier_id");
            // A line's supplier is its own supplier_id, else the SKU's registered default.
            String supplierId = lineSupplier == null ? sku.supplierId : lineSupplier;
            long each = catalog.toEach(sku, quantity, unit, supplierId);
            accumulate(eachByLineKey, new LineKey(skuId, supplierId), each, "quantity overflow for sku " + skuId);
            accumulate(aggregated, skuId, each, "quantity overflow for sku " + skuId);
            skuById.put(skuId, sku);
        }

        // Order-multiple invariant: every aggregated SKU total must be a whole multiple.
        Map<String, Long> orderMultiples = new LinkedHashMap<>();
        for (Map.Entry<String, Long> entry : aggregated.entrySet()) {
            CatalogModule.Sku sku = skuById.get(entry.getKey());
            long multiple = sku.orderMultipleEach;
            long requested = entry.getValue().longValue();
            if (requested % multiple != 0L) {
                throw ApiException.validation("quantity " + requested + " for sku " + entry.getKey()
                        + " is not a multiple of order_multiple_each " + multiple);
            }
            orderMultiples.put(entry.getKey(), multiple);
        }

        // Cost is summed separately per supplier; the full requested cost of every touched
        // supplier is checked atomically before any bucket is charged.
        Map<String, Long> requestedCostBySupplier =
                costBySupplier(eachByLineKey, unitPrice, "total cost overflow");
        long totalCost = 0L;
        for (Long cost : requestedCostBySupplier.values()) {
            totalCost = addExact(totalCost, cost.longValue(), "total cost overflow");
        }
        credit.requireHeadroomAll(storeId, requestedCostBySupplier);

        if (!allowSplit) {
            return submitAllOrNothing(poId, storeId, dcId, unitPrice, totalCost, aggregated,
                    eachByLineKey, requestedCostBySupplier, expiresAt);
        }
        return submitWithSplit(poId, storeId, dcId, unitPrice, aggregated, orderMultiples,
                eachByLineKey, expiresAt);
    }

    /** Classic all-or-nothing submission: every aggregated SKU must be available in full. */
    private Map<String, Object> submitAllOrNothing(String poId, String storeId, String dcId,
                                                   long unitPrice, long totalCost,
                                                   Map<String, Long> aggregated,
                                                   Map<LineKey, Long> eachByLineKey,
                                                   Map<String, Long> requestedCostBySupplier,
                                                   String expiresAt) {
        String chosen = dcId;
        if (chosen == null) {
            requireAffinity(storeId);
            chosen = routing.selectFullyFulfillable(storeId, aggregated);
            if (chosen == null) {
                throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                        "no eligible DC in the affinity list of store " + storeId
                                + " can fulfill the order in full");
            }
        }
        requireNotFrozen(chosen, aggregated.keySet());
        requireAvailability(chosen, aggregated);

        // All checks passed: apply atomically.
        reserve(chosen, aggregated);
        credit.chargeAll(storeId, requestedCostBySupplier);

        Map<String, Object> po = newPo(poId, storeId, chosen, RESERVED, totalCost, linesOut(aggregated));
        storePo(poId, po, unitPrice);
        recordCreditCharge(poId, requestedCostBySupplier);
        recordSupplierEach(poId, supplierEachOf(eachByLineKey));
        if (expiresAt != null) {
            expiresAtByPo.put(poId, expiresAt);
        }
        outbox.append(OutboxModule.PO_RESERVED, poId, storeId, chosen,
                OutboxModule.singleSkuOf(aggregated.keySet()), totalEach(aggregated), totalCost);
        return po;
    }

    /** Splittable submission: immediate stock is reserved, shortfall becomes a backorder. */
    private Map<String, Object> submitWithSplit(String poId, String storeId, String dcId,
                                                long unitPrice, Map<String, Long> aggregated,
                                                Map<String, Long> orderMultiples,
                                                Map<LineKey, Long> eachByLineKey, String expiresAt) {
        String chosen = dcId;
        if (chosen == null) {
            requireAffinity(storeId);
            chosen = routing.selectMaxFill(storeId, aggregated, orderMultiples);
            if (chosen == null) {
                throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                        "no eligible non-frozen DC exists in the affinity list of store " + storeId);
            }
        }
        requireNotFrozen(chosen, aggregated.keySet());

        String availableBucket = StockLedger.dcAvailable(chosen);
        Map<String, Long> immediate = new LinkedHashMap<>();
        Map<String, Long> backordered = new LinkedHashMap<>();
        Map<String, Long> fillBySku = new LinkedHashMap<>();
        long immediateEach = 0;
        long backorderEach = 0;
        try {
            for (Map.Entry<String, Long> entry : aggregated.entrySet()) {
                long requested = entry.getValue().longValue();
                long multiple = orderMultiples.get(entry.getKey()).longValue();
                long available = Math.max(0L, ledger.balance(availableBucket, entry.getKey()));
                // Floor the immediate fill to a whole multiple of order_multiple_each.
                long fill = (Math.min(available, requested) / multiple) * multiple;
                long back = requested - fill;
                if (fill > 0L) {
                    immediate.put(entry.getKey(), fill);
                    fillBySku.put(entry.getKey(), fill);
                    immediateEach = Math.addExact(immediateEach, fill);
                }
                if (back > 0L) {
                    backordered.put(entry.getKey(), back);
                    backorderEach = Math.addExact(backorderEach, back);
                }
            }
        } catch (ArithmeticException e) {
            throw ApiException.validation("quantity overflow while splitting order " + poId);
        }

        // Attribute the SKU-level split across that SKU's supplier lines in first-seen order,
        // so each supplier is charged only for what it actually gets reserved.
        Map<LineKey, Long> fillByLineKey = new LinkedHashMap<>();
        Map<LineKey, Long> backByLineKey = new LinkedHashMap<>();
        Map<String, Long> fillRemaining = new LinkedHashMap<>(fillBySku);
        for (Map.Entry<LineKey, Long> entry : eachByLineKey.entrySet()) {
            String skuId = entry.getKey().skuId();
            long requested = entry.getValue().longValue();
            long remainingFill = fillRemaining.getOrDefault(skuId, 0L);
            long fill = Math.min(remainingFill, requested);
            if (fill > 0L) {
                fillByLineKey.put(entry.getKey(), fill);
                fillRemaining.put(skuId, remainingFill - fill);
            }
            long back = requested - fill;
            if (back > 0L) {
                backByLineKey.put(entry.getKey(), back);
            }
        }
        Map<String, Long> immediateCostBySupplier =
                costBySupplier(fillByLineKey, unitPrice, "immediate cost overflow");

        if (backorderEach == 0L) {
            // Full availability: behaves exactly like an all-or-nothing reservation.
            reserve(chosen, aggregated);
            long fullCost = multiplyEach(immediateEach, unitPrice, "total cost overflow");
            credit.chargeAll(storeId, immediateCostBySupplier);
            Map<String, Object> po = newPo(poId, storeId, chosen, RESERVED, fullCost, linesOut(aggregated));
            storePo(poId, po, unitPrice);
            recordCreditCharge(poId, immediateCostBySupplier);
            recordSupplierEach(poId, supplierEachOf(eachByLineKey));
            if (expiresAt != null) {
                expiresAtByPo.put(poId, expiresAt);
            }
            outbox.append(OutboxModule.PO_RESERVED, poId, storeId, chosen,
                    OutboxModule.singleSkuOf(aggregated.keySet()), immediateEach, fullCost);
            return po;
        }
        if (immediateEach == 0L) {
            // Zero availability: nothing reserved, nothing charged.
            Map<String, Object> po = newPo(poId, storeId, chosen, BACKORDERED, 0L, linesOut(aggregated));
            storePo(poId, po, unitPrice);
            recordCreditCharge(poId, Map.<String, Long>of());
            recordSupplierEach(poId, supplierEachOf(backByLineKey));
            outbox.append(OutboxModule.PO_RESERVED, poId, storeId, chosen,
                    OutboxModule.singleSkuOf(aggregated.keySet()), 0L, 0L);
            return po;
        }

        long immediateCost = multiplyEach(immediateEach, unitPrice, "immediate cost overflow");
        long backorderCost = multiplyEach(backorderEach, unitPrice, "backorder cost overflow");
        String childReservedId = poId + "-A";
        String childBackorderId = poId + "-B";
        if (purchaseOrders.containsKey(childReservedId) || purchaseOrders.containsKey(childBackorderId)) {
            throw ApiException.duplicate("child PO already exists for: " + poId);
        }

        // All checks passed: apply atomically (only immediate stock moves, only immediate cost is charged).
        reserve(chosen, immediate);
        credit.chargeAll(storeId, immediateCostBySupplier);

        Map<String, Object> childReserved =
                newPo(childReservedId, storeId, chosen, RESERVED, immediateCost, linesOut(immediate));
        Map<String, Object> childBackorder =
                newPo(childBackorderId, storeId, chosen, BACKORDERED, backorderCost, linesOut(backordered));
        Map<String, Object> root = Json.obj(
                "po_id", poId,
                "store_id", storeId,
                "dc_id", chosen,
                "status", SPLIT,
                "children", List.of(childReservedId, childBackorderId),
                "total_cost", immediateCost,
                "lines", linesOut(aggregated));

        storePo(childReservedId, childReserved, unitPrice);
        storePo(childBackorderId, childBackorder, unitPrice);
        storePo(poId, root, unitPrice);
        recordCreditCharge(childReservedId, immediateCostBySupplier);
        recordSupplierEach(childReservedId, supplierEachOf(fillByLineKey));
        recordCreditCharge(childBackorderId, Map.<String, Long>of());
        recordSupplierEach(childBackorderId, supplierEachOf(backByLineKey));
        linkChild(poId, childReservedId);
        linkChild(poId, childBackorderId);
        // The TTL belongs to the reserved child only; the backorder child never holds stock.
        if (expiresAt != null) {
            expiresAtByPo.put(childReservedId, expiresAt);
        }
        // The reservation lives on the "-A" child, so that is the entity it is recorded against.
        outbox.append(OutboxModule.PO_RESERVED, childReservedId, storeId, chosen,
                OutboxModule.singleSkuOf(immediate.keySet()), immediateEach, immediateCost);
        return root;
    }

    /** Records that a PO was reserved against FEFO lot allocations (amend_po rejects these). */
    public void markLotAllocated(String poId) {
        lotAllocatedPoIds.add(poId);
    }

    // ------------------------------------------- per-supplier credit attribution

    /** Records the credit charged per supplier bucket by a PO (copied defensively). */
    public void recordCreditCharge(String poId, Map<String, Long> amountBySupplier) {
        creditChargedByPo.put(poId, new LinkedHashMap<>(amountBySupplier));
    }

    /** Credit charged per supplier bucket by a PO, or null when the PO never charged any. */
    public Map<String, Long> creditChargeOf(String poId) {
        return creditChargedByPo.get(poId);
    }

    /** Reduces one supplier's recorded charge after a partial refund (floored at zero). */
    public void reduceCreditCharge(String poId, String supplierId, long refundedAmount) {
        Map<String, Long> charged = creditChargedByPo.get(poId);
        if (charged == null || refundedAmount <= 0L) {
            return;
        }
        Long current = charged.get(supplierId);
        if (current == null) {
            return;
        }
        charged.put(supplierId, Math.max(0L, current.longValue() - refundedAmount));
    }

    /** Records the per-(sku, supplier) quantity attribution of a PO's lines. */
    public void recordSupplierEach(String poId, Map<String, Map<String, Long>> eachBySku) {
        Map<String, Map<String, Long>> copy = new LinkedHashMap<>();
        for (Map.Entry<String, Map<String, Long>> entry : eachBySku.entrySet()) {
            copy.put(entry.getKey(), new LinkedHashMap<>(entry.getValue()));
        }
        supplierEachByPo.put(poId, copy);
    }

    /** Per-(sku, supplier) quantity attribution of a PO's lines; empty when unrecorded. */
    public Map<String, Map<String, Long>> supplierEachOf(String poId) {
        Map<String, Map<String, Long>> recorded = supplierEachByPo.get(poId);
        return recorded == null ? Map.of() : recorded;
    }

    /** Groups a (sku, supplier) quantity map by SKU, keeping supplier first-seen order. */
    private static Map<String, Map<String, Long>> supplierEachOf(Map<LineKey, Long> eachByLineKey) {
        Map<String, Map<String, Long>> bySku = new LinkedHashMap<>();
        for (Map.Entry<LineKey, Long> entry : eachByLineKey.entrySet()) {
            bySku.computeIfAbsent(entry.getKey().skuId(), key -> new LinkedHashMap<>())
                    .put(entry.getKey().supplierId(), entry.getValue());
        }
        return bySku;
    }

    /** Cost per supplier for a (sku, supplier) quantity map at one unit price. */
    private static Map<String, Long> costBySupplier(Map<LineKey, Long> eachByLineKey, long unitPrice,
                                                    String overflowMessage) {
        Map<String, Long> bySupplier = new LinkedHashMap<>();
        for (Map.Entry<LineKey, Long> entry : eachByLineKey.entrySet()) {
            long cost = multiplyEach(entry.getValue().longValue(), unitPrice, overflowMessage);
            accumulate(bySupplier, entry.getKey().supplierId(), cost, overflowMessage);
        }
        return bySupplier;
    }

    /** Adds {@code amount} to one key of an ordered accumulator, rejecting overflow. */
    private static <K> void accumulate(Map<K, Long> totals, K key, long amount, String overflowMessage) {
        Long previous = totals.get(key);
        long combined;
        try {
            combined = Math.addExact(previous == null ? 0L : previous.longValue(), amount);
        } catch (ArithmeticException e) {
            throw ApiException.validation(overflowMessage);
        }
        totals.put(key, combined);
    }

    private static long addExact(long left, long right, String overflowMessage) {
        try {
            return Math.addExact(left, right);
        } catch (ArithmeticException e) {
            throw ApiException.validation(overflowMessage);
        }
    }

    public boolean isLotAllocated(String poId) {
        return lotAllocatedPoIds.contains(poId);
    }

    /** Links a split (or cross-dock) child PO to the root it was derived from. */
    public void linkChild(String parentPoId, String childPoId) {
        parentByPo.put(childPoId, parentPoId);
        childrenByRoot.computeIfAbsent(parentPoId, key -> new ArrayList<>()).add(childPoId);
    }

    /** Root PO id of a child, or null when the PO is a root/standalone. */
    public String parentOf(String poId) {
        return parentByPo.get(poId);
    }

    /** Children of a root PO in creation order (empty for leaves). */
    public List<String> childrenOf(String poId) {
        List<String> children = childrenByRoot.get(poId);
        return children == null ? List.of() : children;
    }

    /** Reservation expiry date of a PO, or null when it never expires. */
    public String expiresAtOf(String poId) {
        return expiresAtByPo.get(poId);
    }

    public void setExpiresAt(String poId, String expiresAt) {
        if (expiresAt != null) {
            expiresAtByPo.put(poId, expiresAt);
        }
    }

    /** po_id -> expires_at for every still-RESERVED PO that carries an expiry date. */
    public Map<String, String> activeReservationExpiries() {
        Map<String, String> active = new LinkedHashMap<>();
        for (Map.Entry<String, Map<String, Object>> entry : purchaseOrders.entrySet()) {
            String poId = entry.getKey();
            String expiresAt = expiresAtByPo.get(poId);
            if (expiresAt == null) {
                continue;
            }
            if (RESERVED.equals(entry.getValue().get("status"))) {
                active.put(poId, expiresAt);
            }
        }
        return active;
    }

    /** Registers a PO in the shared registry together with the unit price it was priced at. */
    private Map<String, Object> storePo(String poId, Map<String, Object> po, long unitPrice) {
        purchaseOrders.put(poId, po);
        unitPriceByPo.put(poId, unitPrice);
        return po;
    }

    public Object getPo(Map<String, Object> body) {
        Req r = new Req(body);
        String poId = r.nonEmptyString("po_id");
        return requirePo(poId);
    }

    /** True when any PO (root, split child, or lot-reserved) already uses this id. */
    public boolean hasPo(String poId) {
        return purchaseOrders.containsKey(poId);
    }

    /** Store id of a registered PO, or null when the PO does not exist. */
    public String storeIdOfPo(String poId) {
        if (poId == null) {
            return null;
        }
        Map<String, Object> po = purchaseOrders.get(poId);
        Object value = po == null ? null : po.get("store_id");
        return value instanceof String s ? s : null;
    }

    /**
     * Registers a PO built by another module (e.g. FEFO lot reservation) in the shared
     * registry so {@code get_po} and {@code ingest_wms_dispatch} treat it like its own.
     */
    public Map<String, Object> registerPo(Map<String, Object> po) {
        String poId = (String) po.get("po_id");
        purchaseOrders.put(poId, po);
        return po;
    }

    /** Registers a PO created by another module (cross-dock staging) with its unit price. */
    public Map<String, Object> registerStagedPo(Map<String, Object> po, long unitPrice) {
        return registerPricedPo(po, unitPrice);
    }

    /**
     * Registers a PO built by another module (e.g. VMI replenishment, cross-dock staging)
     * together with the unit price it was priced at.
     */
    public Map<String, Object> registerPricedPo(Map<String, Object> po, long unitPrice) {
        String poId = (String) po.get("po_id");
        unitPriceByPo.put(poId, unitPrice);
        return registerPo(po);
    }

    /** Unit price captured for a submitted PO, or null when the PO was registered elsewhere. */
    public Long unitPriceOf(String poId) {
        return unitPriceByPo.get(poId);
    }

    /** Every stored PO (roots and children), for cross-echelon availability queries. */
    public List<Map<String, Object>> poSnapshots() {
        return new ArrayList<>(purchaseOrders.values());
    }

    public Map<String, Object> requirePo(String poId) {
        Map<String, Object> po = purchaseOrders.get(poId);
        if (po == null) {
            throw ApiException.notFound("PO not found: " + poId);
        }
        return po;
    }

    /** Sum of quantity_each across every line of a PO (0 when it has no lines). */
    public static long totalLineEach(Map<String, Object> po) {
        long total = 0L;
        for (Map<String, Object> line : linesOf(po)) {
            total += quantityEachOf(line);
        }
        return total;
    }

    /**
     * Total quantity_each of the PO lines for one SKU, or null when the PO carries no
     * line for that SKU.
     */
    public static Long lineQuantityEachFor(Map<String, Object> po, String skuId) {
        Long total = null;
        for (Map<String, Object> line : linesOf(po)) {
            if (!skuId.equals(line.get("sku_id"))) {
                continue;
            }
            long each = quantityEachOf(line);
            total = total == null ? each : total.longValue() + each;
        }
        return total;
    }

    @SuppressWarnings("unchecked")
    public static List<Map<String, Object>> linesOf(Map<String, Object> po) {
        Object raw = po.get("lines");
        if (!(raw instanceof List<?> list)) {
            return List.of();
        }
        List<Map<String, Object>> lines = new ArrayList<>();
        for (Object item : list) {
            if (item instanceof Map<?, ?> m) {
                lines.add((Map<String, Object>) m);
            }
        }
        return lines;
    }

    private static long quantityEachOf(Map<String, Object> line) {
        Object value = line.get("quantity_each");
        return value instanceof Long l ? l.longValue() : 0L;
    }

    /** Strict integer read of a PO line's quantity_each (0 when absent/non-integral). */
    public static long lineQuantityEach(Map<String, Object> line) {
        return quantityEachOf(line);
    }

    /** Strict integer read of any integral field of a PO (0 when absent/non-integral). */
    public static long longField(Map<String, Object> po, String key) {
        Object value = po.get(key);
        return value instanceof Long l ? l.longValue() : 0L;
    }

    // ------------------------------------------------------------- internals

    private static Map<String, Object> newPo(String poId, String storeId, String dcId, String status,
                                             long totalCost, List<Object> lines) {
        return Json.obj(
                "po_id", poId,
                "store_id", storeId,
                "dc_id", dcId,
                "status", status,
                "total_cost", totalCost,
                "lines", lines);
    }

    private static List<Object> linesOut(Map<String, Long> quantities) {
        List<Object> lines = new ArrayList<>();
        for (Map.Entry<String, Long> entry : quantities.entrySet()) {
            lines.add(Json.obj("sku_id", entry.getKey(), "quantity_each", entry.getValue().longValue()));
        }
        return lines;
    }

    /** Sum of the quantity_each values of a (sku -> each) map. */
    private static long totalEach(Map<String, Long> quantities) {
        long total = 0L;
        for (Long each : quantities.values()) {
            total += each.longValue();
        }
        return total;
    }

    private static long multiplyEach(long each, long unitPrice, String overflowMessage) {
        try {
            return Math.multiplyExact(each, unitPrice);
        } catch (ArithmeticException e) {
            throw ApiException.validation(overflowMessage);
        }
    }

    private void requireAffinity(String storeId) {
        if (routing.affinityFor(storeId) == null) {
            throw ApiException.validation("store " + storeId
                    + " has no DC affinity list configured; provide 'dc_id' or call set_store_dc_affinity");
        }
    }

    private void requireNotFrozen(String dcId, Collection<String> skuIds) {
        for (String skuId : skuIds) {
            if (reconciliation.isFrozen(dcId, skuId)) {
                throw new ApiException(ApiException.INVALID_STATE,
                        "sku " + skuId + " at DC " + dcId + " is frozen pending reconciliation");
            }
        }
    }

    private void requireAvailability(String dcId, Map<String, Long> aggregated) {
        String availableBucket = StockLedger.dcAvailable(dcId);
        for (Map.Entry<String, Long> entry : aggregated.entrySet()) {
            long available = ledger.balance(availableBucket, entry.getKey());
            if (available < entry.getValue().longValue()) {
                throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                        "insufficient available stock for sku " + entry.getKey() + " in DC " + dcId
                                + ": available=" + available + ", requested=" + entry.getValue());
            }
        }
    }

    private void reserve(String dcId, Map<String, Long> quantities) {
        String availableBucket = StockLedger.dcAvailable(dcId);
        String reservedBucket = StockLedger.dcReserved(dcId);
        for (Map.Entry<String, Long> entry : quantities.entrySet()) {
            ledger.record(ledger.nextAutoMovementId(), availableBucket, reservedBucket,
                    entry.getKey(), entry.getValue().longValue());
        }
    }
}
