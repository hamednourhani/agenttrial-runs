import java.math.BigInteger;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Deterministic tier-based fair-share rationing: when multiple stores compete for
 * limited stock of a SKU at a DC, available Each is handed out in whole units
 * proportional to each store's tier weight, with a priority tie-breaker for leftovers.
 *
 * Also owns the lifetime of an allocation: optional TTL expiry, explicit release and the
 * reserved-stock restoration that both perform.
 */
public final class FairShareModule {

    private static final long FLAGSHIP_WEIGHT = 3L;
    private static final long STANDARD_WEIGHT = 2L;
    private static final long OUTLET_WEIGHT = 1L;

    private static final String ACTIVE = "ACTIVE";
    private static final String RELEASED = "RELEASED";
    private static final String EXPIRED = "EXPIRED";

    private record Request(String storeId, String tier, long weight, long requestedEach) {
    }

    /** One granted store slice of an allocation, kept so the reservation can be released. */
    private record Grant(String storeId, long allocatedEach) {
    }

    /** Lifetime state of one fair-share allocation. */
    private static final class Allocation {
        final String allocationId;
        final String dcId;
        final String skuId;
        final List<Grant> grants;
        final String expiresAt;
        String status = ACTIVE;

        Allocation(String allocationId, String dcId, String skuId, List<Grant> grants, String expiresAt) {
            this.allocationId = allocationId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.grants = grants;
            this.expiresAt = expiresAt;
        }
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final ReconciliationModule reconciliation;
    private final BusinessClock clock;
    private final Set<String> allocationIds = new HashSet<>();
    private final Map<String, Allocation> allocations = new LinkedHashMap<>();

    public FairShareModule(CatalogModule catalog, StockLedger ledger, ReconciliationModule reconciliation,
                           BusinessClock clock) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.reconciliation = reconciliation;
        this.clock = clock;
    }

    public Object allocateFairShare(Map<String, Object> body) {
        Req r = new Req(body);
        String allocationId = r.nonEmptyString("allocation_id");
        if (allocationIds.contains(allocationId)) {
            throw ApiException.duplicate("allocation_id already used: " + allocationId);
        }
        String dcId = r.nonEmptyString("dc_id");
        catalog.requireDc(dcId);
        String skuId = r.nonEmptyString("sku_id");
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        Long ttlDays = r.optionalIntegral("ttl_days", 1);
        String expiresAt = ttlDays == null ? null : clock.requirePlusDays(ttlDays.longValue());
        List<Object> rawRequests = r.requireList("requests");
        if (rawRequests.isEmpty()) {
            throw ApiException.validation("'requests' must be a non-empty list");
        }

        List<Request> requests = new ArrayList<>();
        Set<String> seenStores = new HashSet<>();
        for (int i = 0; i < rawRequests.size(); i++) {
            String what = "requests[" + i + "]";
            Map<String, Object> item = Req.asObject(rawRequests.get(i), what);
            String storeId = Req.nonEmptyStringFrom(item, "store_id", what + ".store_id");
            CatalogModule.Store store = catalog.requireStore(storeId);
            if (!seenStores.add(storeId)) {
                throw ApiException.validation("duplicate store_id in 'requests': " + storeId);
            }
            long quantity = Req.positiveIntegerFrom(item, "quantity", what + ".quantity");
            String unit = Units.requireUnit(item.get("unit"), what + ".unit");
            long each = sku.toEach(quantity, unit);
            requests.add(new Request(storeId, store.tier, tierWeight(store.tier), each));
        }

        // Order-multiple invariant: every store's requested quantity must be a whole multiple.
        long multiple = sku.orderMultipleEach;
        for (Request req : requests) {
            if (req.requestedEach() % multiple != 0L) {
                throw ApiException.validation("requested quantity " + req.requestedEach() + " for store "
                        + req.storeId() + " is not a multiple of order_multiple_each " + multiple);
            }
        }

        if (reconciliation.isFrozen(dcId, skuId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "sku " + skuId + " at DC " + dcId + " is frozen pending reconciliation");
        }

        long available = Math.max(0L, ledger.balance(StockLedger.dcAvailable(dcId), skuId));
        long totalRequested = 0L;
        try {
            for (Request req : requests) {
                totalRequested = Math.addExact(totalRequested, req.requestedEach());
            }
        } catch (ArithmeticException e) {
            throw ApiException.validation("total requested quantity overflow");
        }

        // Allocation operates in whole multiples: pool_units = available // mult,
        // req_units = requested_each // mult, with each granted unit worth mult Each.
        long poolUnits = available / multiple;
        int n = requests.size();
        long[] allocatedUnits = new long[n];
        long[] remainingUnits = new long[n];
        long totalRequestedUnits = 0L;
        for (int i = 0; i < n; i++) {
            long units = requests.get(i).requestedEach() / multiple;
            remainingUnits[i] = units;
            totalRequestedUnits += units;
        }

        if (totalRequestedUnits <= poolUnits) {
            for (int i = 0; i < n; i++) {
                allocatedUnits[i] = remainingUnits[i];
                remainingUnits[i] = 0L;
            }
        } else {
            long pool = poolUnits;
            while (pool > 0) {
                List<Integer> active = new ArrayList<>();
                BigInteger weightSum = BigInteger.ZERO;
                for (int i = 0; i < n; i++) {
                    if (remainingUnits[i] > 0L) {
                        active.add(i);
                        weightSum = weightSum.add(BigInteger.valueOf(requests.get(i).weight()));
                    }
                }
                if (active.isEmpty()) {
                    break;
                }
                long[] grants = new long[n];
                long grantSum = 0L;
                for (int i : active) {
                    BigInteger product = BigInteger.valueOf(pool)
                            .multiply(BigInteger.valueOf(requests.get(i).weight()));
                    BigInteger floorShare = product.divide(weightSum);
                    long share = floorShare.bitLength() > 63 ? Long.MAX_VALUE : floorShare.longValue();
                    long grant = Math.min(share, remainingUnits[i]);
                    if (grant > 0L) {
                        grants[i] = grant;
                        grantSum += grant;
                    }
                }
                if (grantSum <= 0L) {
                    break;
                }
                for (int i = 0; i < n; i++) {
                    if (grants[i] > 0L) {
                        allocatedUnits[i] += grants[i];
                        remainingUnits[i] -= grants[i];
                    }
                }
                pool -= grantSum;
            }
            // Leftover whole units go to unsatisfied stores by (-tier_weight, store_id).
            if (pool > 0L) {
                List<Integer> order = new ArrayList<>();
                for (int i = 0; i < n; i++) {
                    order.add(i);
                }
                order.sort((a, b) -> {
                    int byWeight = Long.compare(requests.get(b).weight(), requests.get(a).weight());
                    if (byWeight != 0) {
                        return byWeight;
                    }
                    return requests.get(a).storeId().compareTo(requests.get(b).storeId());
                });
                for (int i : order) {
                    if (pool <= 0L) {
                        break;
                    }
                    long give = Math.min(pool, remainingUnits[i]);
                    if (give > 0L) {
                        allocatedUnits[i] += give;
                        remainingUnits[i] -= give;
                        pool -= give;
                    }
                }
            }
        }

        // All checks passed: apply atomically, in input order, only for positive allocations.
        String availableBucket = StockLedger.dcAvailable(dcId);
        String reservedBucket = StockLedger.dcReserved(dcId);
        List<Object> allocationLines = new ArrayList<>();
        List<Grant> grants = new ArrayList<>();
        long totalAllocated = 0L;
        for (int i = 0; i < n; i++) {
            Request req = requests.get(i);
            long granted = allocatedUnits[i] * multiple;
            if (granted > 0L) {
                ledger.record(ledger.nextAutoMovementId(), availableBucket, reservedBucket, skuId, granted);
            }
            try {
                totalAllocated = Math.addExact(totalAllocated, granted);
            } catch (ArithmeticException e) {
                throw ApiException.validation("total allocated quantity overflow");
            }
            if (granted > 0L) {
                grants.add(new Grant(req.storeId(), granted));
            }
            allocationLines.add(Json.obj(
                    "store_id", req.storeId(),
                    "tier", req.tier(),
                    "requested_each", req.requestedEach(),
                    "allocated_each", granted));
        }

        allocationIds.add(allocationId);
        allocations.put(allocationId, new Allocation(allocationId, dcId, skuId, grants, expiresAt));
        return Json.obj(
                "allocation_id", allocationId,
                "dc_id", dcId,
                "sku_id", skuId,
                "total_allocated_each", totalAllocated,
                "allocations", allocationLines);
    }

    public Object releaseAllocation(Map<String, Object> body) {
        Req r = new Req(body);
        String allocationId = r.nonEmptyString("allocation_id");
        Allocation allocation = allocations.get(allocationId);
        if (allocation == null) {
            throw ApiException.notFound("allocation not found: " + allocationId);
        }
        if (!ACTIVE.equals(allocation.status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "allocation " + allocationId + " is already " + allocation.status);
        }
        long released = restoreStock(allocation, RELEASED);
        return Json.obj(
                "allocation_id", allocation.allocationId,
                "dc_id", allocation.dcId,
                "sku_id", allocation.skuId,
                "released_each", released,
                "status", RELEASED);
    }

    /** Auto-expiry entry point: restores reserved stock and marks the allocation EXPIRED. */
    public long expireAllocation(String allocationId) {
        Allocation allocation = allocations.get(allocationId);
        if (allocation == null || !ACTIVE.equals(allocation.status)) {
            return 0L;
        }
        return restoreStock(allocation, EXPIRED);
    }

    /** allocation_id -> expires_at for every still-active allocation carrying an expiry date. */
    public Map<String, String> activeAllocationExpiries() {
        Map<String, String> active = new LinkedHashMap<>();
        for (Allocation allocation : allocations.values()) {
            if (ACTIVE.equals(allocation.status) && allocation.expiresAt != null) {
                active.put(allocation.allocationId, allocation.expiresAt);
            }
        }
        return active;
    }

    /** Moves every granted slice DC:&lt;dc&gt;:RESERVED -> AVAILABLE and stamps the new status. */
    private long restoreStock(Allocation allocation, String newStatus) {
        String reservedBucket = StockLedger.dcReserved(allocation.dcId);
        String availableBucket = StockLedger.dcAvailable(allocation.dcId);
        long released = 0L;
        for (Grant grant : allocation.grants) {
            if (grant.allocatedEach() > 0L) {
                ledger.record(ledger.nextAutoMovementId(), reservedBucket, availableBucket,
                        allocation.skuId, grant.allocatedEach());
                released += grant.allocatedEach();
            }
        }
        allocation.status = newStatus;
        return released;
    }

    private static long tierWeight(String tier) {
        switch (tier) {
            case "FLAGSHIP":
                return FLAGSHIP_WEIGHT;
            case "STANDARD":
                return STANDARD_WEIGHT;
            case "OUTLET":
                return OUTLET_WEIGHT;
            default:
                throw ApiException.validation("unsupported store tier: " + tier);
        }
    }
}
