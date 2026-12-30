import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Multi-DC affinity routing: owns each store's ordered DC priority list and selects the
 * first eligible (non-frozen) DC for a set of requested SKU quantities.
 */
public final class RoutingModule {

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final ReconciliationModule reconciliation;
    private final Map<String, List<String>> affinities = new LinkedHashMap<>();

    public RoutingModule(CatalogModule catalog, StockLedger ledger, ReconciliationModule reconciliation) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.reconciliation = reconciliation;
    }

    public Object setStoreDcAffinity(Map<String, Object> body) {
        Req r = new Req(body);
        String storeId = r.nonEmptyString("store_id");
        catalog.requireStore(storeId);
        List<Object> rawPriority = r.requireList("dc_priority");
        if (rawPriority.isEmpty()) {
            throw ApiException.validation("'dc_priority' must be a non-empty list");
        }
        List<String> priority = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (int i = 0; i < rawPriority.size(); i++) {
            String what = "dc_priority[" + i + "]";
            Object value = rawPriority.get(i);
            if (!(value instanceof String s)) {
                throw ApiException.validation(what + " must be a string");
            }
            String dcId = s.trim();
            if (dcId.isEmpty()) {
                throw ApiException.validation(what + " must be a non-empty string");
            }
            catalog.requireDc(dcId);
            if (!seen.add(dcId)) {
                throw ApiException.validation("duplicate dc_id in 'dc_priority': " + dcId);
            }
            priority.add(dcId);
        }
        affinities.put(storeId, priority);
        return Json.obj("store_id", storeId, "dc_priority", priority);
    }

    /** Copy of the store's affinity list, or null when none is configured. */
    public List<String> affinityFor(String storeId) {
        List<String> priority = affinities.get(storeId);
        return priority == null ? null : new ArrayList<>(priority);
    }

    /**
     * First DC in affinity order that is non-frozen for every requested SKU and can
     * fulfill every requested SKU in full from DC available stock; null when none.
     */
    public String selectFullyFulfillable(String storeId, Map<String, Long> requested) {
        for (String dcId : eligibleCandidates(storeId, requested.keySet())) {
            String availableBucket = StockLedger.dcAvailable(dcId);
            boolean allFulfillable = true;
            for (Map.Entry<String, Long> entry : requested.entrySet()) {
                if (ledger.balance(availableBucket, entry.getKey()) < entry.getValue().longValue()) {
                    allFulfillable = false;
                    break;
                }
            }
            if (allFulfillable) {
                return dcId;
            }
        }
        return null;
    }

    /**
     * Non-frozen DC in affinity order that can immediately fulfill the largest total
     * Each across the requested SKUs after flooring every SKU's fill to a whole
     * multiple of its order multiple (ties broken by affinity order); null when none.
     */
    public String selectMaxFill(String storeId, Map<String, Long> requested, Map<String, Long> multiples) {
        String best = null;
        long bestFill = -1L;
        for (String dcId : eligibleCandidates(storeId, requested.keySet())) {
            long fill = immediateFill(dcId, requested, multiples);
            if (fill > bestFill) {
                bestFill = fill;
                best = dcId;
            }
        }
        return best;
    }

    /** Affinity candidates minus any DC that is frozen for a requested SKU. */
    private List<String> eligibleCandidates(String storeId, Collection<String> skuIds) {
        List<String> priority = affinities.get(storeId);
        if (priority == null) {
            return List.of();
        }
        List<String> candidates = new ArrayList<>();
        for (String dcId : priority) {
            if (!anyFrozen(dcId, skuIds)) {
                candidates.add(dcId);
            }
        }
        return candidates;
    }

    private boolean anyFrozen(String dcId, Collection<String> skuIds) {
        for (String skuId : skuIds) {
            if (reconciliation.isFrozen(dcId, skuId)) {
                return true;
            }
        }
        return false;
    }

    private long immediateFill(String dcId, Map<String, Long> requested, Map<String, Long> multiples) {
        String availableBucket = StockLedger.dcAvailable(dcId);
        long total = 0;
        for (Map.Entry<String, Long> entry : requested.entrySet()) {
            long available = Math.max(0L, ledger.balance(availableBucket, entry.getKey()));
            Long multipleValue = multiples.get(entry.getKey());
            long multiple = multipleValue == null ? 1L : multipleValue.longValue();
            long capped = Math.min(available, entry.getValue().longValue());
            long fill = (capped / multiple) * multiple;
            try {
                total = Math.addExact(total, fill);
            } catch (ArithmeticException e) {
                throw ApiException.validation("immediate fill overflow at DC " + dcId);
            }
        }
        return total;
    }
}
