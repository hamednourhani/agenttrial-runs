import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Append-only, gap-free event outbox for state- and money-changing transitions, plus the
 * read-side settlement summary derived from those events per store.
 *
 * Every successful transition appends exactly one event with the next sequential
 * {@code seq} (1, 2, 3, ...); failed calls and idempotent replays append nothing.
 */
public final class OutboxModule {

    public static final String PO_RESERVED = "PO_RESERVED";
    public static final String PO_STAGED = "PO_STAGED";
    public static final String PO_CANCELLED = "PO_CANCELLED";
    public static final String PO_AMENDED = "PO_AMENDED";
    public static final String PO_EXPIRED = "PO_EXPIRED";
    public static final String PO_DISPATCHED = "PO_DISPATCHED";
    public static final String GOODS_RECEIVED = "GOODS_RECEIVED";
    public static final String DISCREPANCY_RECORDED = "DISCREPANCY_RECORDED";
    public static final String RMA_CREATED = "RMA_CREATED";
    public static final String RMA_DISPOSED = "RMA_DISPOSED";
    public static final String SPO_RECEIVED = "SPO_RECEIVED";

    private static final long DEFAULT_LIMIT = 100L;

    /** One immutable outbox event. */
    private record Event(long seq, String eventType, String entityId, String storeId, String dcId,
                         String skuId, long quantityEach, long amount) {

        Map<String, Object> snapshot() {
            return Json.obj(
                    "seq", seq,
                    "event_type", eventType,
                    "entity_id", entityId,
                    "store_id", storeId,
                    "dc_id", dcId,
                    "sku_id", skuId,
                    "quantity_each", quantityEach,
                    "amount", amount);
        }
    }

    private final CatalogModule catalog;
    private final List<Event> events = new ArrayList<>();
    private long ackedSeq = 0L;

    public OutboxModule(CatalogModule catalog) {
        this.catalog = catalog;
    }

    // ---------------------------------------------------------------- appending

    /**
     * Appends one event and returns its {@code seq}. Callers invoke this only after every
     * validation and state change of the transition succeeded, so failures emit nothing.
     */
    public long append(String eventType, String entityId, String storeId, String dcId, String skuId,
                       long quantityEach, long amount) {
        long seq = events.size() + 1L;
        events.add(new Event(seq, eventType, entityId, storeId, dcId, skuId, quantityEach, amount));
        return seq;
    }

    /** String value of an optional identifier field, or null when it is absent. */
    public static String textOf(Object value) {
        return value instanceof String s ? s : null;
    }

    /** The sku_id of a PO when all of its lines carry the same SKU, otherwise null. */
    public static String singleSkuOfPo(Map<String, Object> po) {
        String only = null;
        for (Map<String, Object> line : PurchasingModule.linesOf(po)) {
            Object skuId = line.get("sku_id");
            if (!(skuId instanceof String s)) {
                continue;
            }
            if (only == null) {
                only = s;
            } else if (!only.equals(s)) {
                return null;
            }
        }
        return only;
    }

    /** The single SKU of a quantity map, or null when it spans more than one SKU. */
    public static String singleSkuOf(java.util.Collection<String> skuIds) {
        String only = null;
        for (String skuId : skuIds) {
            if (skuId == null) {
                continue;
            }
            if (only == null) {
                only = skuId;
            } else if (!only.equals(skuId)) {
                return null;
            }
        }
        return only;
    }

    // --------------------------------------------------------------- operations

    public Object getOutbox(Map<String, Object> body) {
        Req r = new Req(body);
        Long afterSeq = r.optionalIntegral("after_seq", 0);
        Long limit = r.optionalIntegral("limit", 1);
        long after = afterSeq == null ? 0L : afterSeq.longValue();
        long cap = limit == null ? DEFAULT_LIMIT : limit.longValue();

        List<Object> page = new ArrayList<>();
        for (Event event : events) {
            if (event.seq() <= after) {
                continue;
            }
            if (page.size() >= cap) {
                break;
            }
            page.add(event.snapshot());
        }
        return Json.obj(
                "events", page,
                "last_seq", lastSeq(),
                "acked_seq", ackedSeq);
    }

    public Object ackOutbox(Map<String, Object> body) {
        Req r = new Req(body);
        long seq = Req.strictLong(r.raw("seq"), "'seq'");
        long lastSeq = lastSeq();
        if (seq < ackedSeq || seq > lastSeq) {
            throw ApiException.validation("'seq' must satisfy acked_seq (" + ackedSeq
                    + ") <= seq <= last_seq (" + lastSeq + ")");
        }
        ackedSeq = seq;
        return Json.obj("acked_seq", ackedSeq);
    }

    public Object getSettlement(Map<String, Object> body) {
        Req r = new Req(body);
        String storeId = r.nonEmptyString("store_id");
        catalog.requireStore(storeId);

        long dispatchedCost = 0L;
        long rmaCredits = 0L;
        long discrepancyCredits = 0L;
        for (Event event : events) {
            if (!storeId.equals(event.storeId())) {
                continue;
            }
            switch (event.eventType()) {
                case PO_DISPATCHED -> dispatchedCost += event.amount();
                case RMA_DISPOSED -> rmaCredits += event.amount();
                case DISCREPANCY_RECORDED -> discrepancyCredits += event.amount();
                default -> {
                    // Other event types do not participate in the settlement summary.
                }
            }
        }
        return Json.obj(
                "store_id", storeId,
                "dispatched_cost", dispatchedCost,
                "rma_credits", rmaCredits,
                "discrepancy_credits", discrepancyCredits,
                "net_payable", dispatchedCost - rmaCredits - discrepancyCredits);
    }

    // ---------------------------------------------------------------- internals

    public long lastSeq() {
        return events.size();
    }

    public long ackedSeq() {
        return ackedSeq;
    }
}
