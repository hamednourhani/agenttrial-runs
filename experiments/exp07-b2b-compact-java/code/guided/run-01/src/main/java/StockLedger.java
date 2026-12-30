import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Append-only double-entry stock ledger. Every movement debits one bucket and credits
 * another for a SKU in integral Each. Prior movements are never edited or removed.
 */
public final class StockLedger {

    public static final String EXTERNAL_VENDOR = "EXTERNAL_VENDOR";
    public static final String OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED";
    public static final String IN_TRANSIT = "IN_TRANSIT";
    public static final String IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC";
    public static final String LOSS_EXPIRED = "LOSS:EXPIRED";
    public static final String LOSS_UNSELLABLE = "LOSS:UNSELLABLE";

    public static String dcAvailable(String dcId) {
        return "DC:" + dcId + ":AVAILABLE";
    }

    public static String dcReserved(String dcId) {
        return "DC:" + dcId + ":RESERVED";
    }

    public static String dcQuarantine(String dcId) {
        return "DC:" + dcId + ":QUARANTINE";
    }

    /** Cross-dock: inbound supplier deliveries landing at the dock but never in AVAILABLE. */
    public static String dcInboundDock(String dcId) {
        return "DC:" + dcId + ":INBOUND_DOCK";
    }

    /** Cross-dock: stock staged for a specific store PO, awaiting WMS dispatch. */
    public static String dcOutboundStaging(String dcId) {
        return "DC:" + dcId + ":OUTBOUND_STAGING";
    }

    public static String storeOnHand(String storeId) {
        return "STORE:" + storeId + ":ON_HAND";
    }

    public static String vendorCredit(String supplierId) {
        return "VENDOR_CREDIT:" + supplierId;
    }

    private record Key(String bucket, String skuId) {
    }

    private final List<Map<String, Object>> movements = new ArrayList<>();
    private final Set<String> movementIds = new HashSet<>();
    private final Map<Key, Long> balances = new HashMap<>();
    private long autoIdCounter = 0;

    public boolean hasMovementId(String movementId) {
        return movementIds.contains(movementId);
    }

    public void requireUnusedMovementId(String movementId) {
        if (movementIds.contains(movementId)) {
            throw ApiException.duplicate("movement_id already used: " + movementId);
        }
    }

    /** Generates a movement id that cannot collide with any caller-supplied or generated id. */
    public String nextAutoMovementId() {
        while (true) {
            autoIdCounter++;
            String candidate = "AUTO-MOV-" + autoIdCounter;
            if (!movementIds.contains(candidate)) {
                return candidate;
            }
        }
    }

    public long balance(String bucket, String skuId) {
        Long value = balances.get(new Key(bucket, skuId));
        return value == null ? 0L : value.longValue();
    }

    /**
     * Appends a movement from one bucket to another. Two-sided update of balances is
     * applied atomically after the movement id uniqueness check.
     */
    public Map<String, Object> record(String movementId, String fromBucket, String toBucket, String skuId, long quantityEach) {
        requireUnusedMovementId(movementId);
        movementIds.add(movementId);
        Map<String, Object> movement = Json.obj(
                "movement_id", movementId,
                "from_bucket", fromBucket,
                "to_bucket", toBucket,
                "sku_id", skuId,
                "quantity_each", quantityEach);
        movements.add(movement);
        adjust(fromBucket, skuId, -quantityEach);
        adjust(toBucket, skuId, quantityEach);
        return movement;
    }

    private void adjust(String bucket, String skuId, long delta) {
        Key key = new Key(bucket, skuId);
        Long current = balances.get(key);
        long base = current == null ? 0L : current.longValue();
        balances.put(key, base + delta);
    }

    /**
     * Overwrites the materialized balance for a bucket/SKU pair. Used by projection
     * rebuilds; never creates a ledger movement.
     */
    public void setBalance(String bucket, String skuId, long value) {
        balances.put(new Key(bucket, skuId), value);
    }

    /**
     * Reconciliation view: the balance implied by replaying the append-only ledger for
     * the given bucket/SKU pair.
     */
    public long replayedBalance(String bucket, String skuId) {
        long total = 0;
        for (Map<String, Object> movement : movements) {
            if (!skuId.equals(movement.get("sku_id"))) {
                continue;
            }
            Object quantity = movement.get("quantity_each");
            if (!(quantity instanceof Long q)) {
                continue;
            }
            long each = q.longValue();
            if (bucket.equals(movement.get("to_bucket"))) {
                total += each;
            }
            if (bucket.equals(movement.get("from_bucket"))) {
                total -= each;
            }
        }
        return total;
    }

    /** All movements in append order. */
    public List<Map<String, Object>> exportMovements() {
        return new ArrayList<>(movements);
    }
}
