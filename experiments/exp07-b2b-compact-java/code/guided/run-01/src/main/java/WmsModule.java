import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * WMS dispatch notification ingestion. Moves reserved DC stock (or cross-docked stock
 * staged in DC:&lt;dc&gt;:OUTBOUND_STAGING) to IN_TRANSIT and is idempotent on both
 * event_id and idempotency_key (only successful events are cached).
 *
 * Also owns the shipment coordination state shared with store receipts: the shipment id
 * of a dispatched PO, and the shipment id of a receipt that arrived before its dispatch
 * (PO status RECEIPT_PENDING_DISPATCH). When a dispatch lands on such a PO it executes
 * both ledger legs (reserved -> in transit -> store on hand) atomically.
 */
public final class WmsModule {

    private final StockLedger ledger;
    private final PurchasingModule purchasing;
    private final OutboxModule outbox;
    private final Map<String, Map<String, Object>> byEventId = new HashMap<>();
    private final Map<String, Map<String, Object>> byIdempotencyKey = new HashMap<>();
    /** po_id -> shipment id recorded by the successful dispatch of that PO. */
    private final Map<String, String> dispatchedShipmentByPo = new HashMap<>();
    /** po_id -> shipment id of a store receipt waiting for its dispatch. */
    private final Map<String, String> pendingReceiptShipmentByPo = new HashMap<>();

    public WmsModule(StockLedger ledger, PurchasingModule purchasing, OutboxModule outbox) {
        this.ledger = ledger;
        this.purchasing = purchasing;
        this.outbox = outbox;
    }

    /** Records an out-of-order store receipt so the later dispatch can validate it. */
    public void registerPendingReceipt(String poId, String shipmentId) {
        pendingReceiptShipmentByPo.put(poId, shipmentId);
    }

    /** Shipment id recorded when the PO was dispatched, or null when it never was. */
    public String dispatchedShipmentId(String poId) {
        return dispatchedShipmentByPo.get(poId);
    }

    public Object ingestWmsDispatch(Map<String, Object> body) {
        Req r = new Req(body);
        String eventId = r.nonEmptyString("event_id");
        String idempotencyKey = r.nonEmptyString("idempotency_key");
        String poId = r.nonEmptyString("po_id");
        String shipmentId = r.nonEmptyString("shipment_id");

        Map<String, Object> cached = byEventId.get(eventId);
        if (cached != null) {
            return cached;
        }
        cached = byIdempotencyKey.get(idempotencyKey);
        if (cached != null) {
            return cached;
        }

        Map<String, Object> po = purchasing.requirePo(poId);
        Object statusValue = po.get("status");
        String status = statusValue instanceof String s ? s : String.valueOf(statusValue);
        if ("RESERVED".equals(status)) {
            String dcId = (String) po.get("dc_id");
            return dispatchFromSource(po, poId, eventId, idempotencyKey, shipmentId,
                    StockLedger.dcReserved(dcId));
        }
        if ("STAGED".equals(status)) {
            // Cross-docked POs ship straight out of the outbound staging bucket.
            String dcId = (String) po.get("dc_id");
            return dispatchFromSource(po, poId, eventId, idempotencyKey, shipmentId,
                    StockLedger.dcOutboundStaging(dcId));
        }
        if ("RECEIPT_PENDING_DISPATCH".equals(status)) {
            return completePendingReceipt(po, poId, eventId, idempotencyKey, shipmentId);
        }
        throw new ApiException(ApiException.INVALID_STATE,
                "PO " + poId + " cannot be dispatched from status " + status);
    }

    /**
     * Normal order: RESERVED/STAGED -> DISPATCHED, moving each line from its source bucket
     * (reserved stock or cross-dock outbound staging) into IN_TRANSIT.
     */
    private Map<String, Object> dispatchFromSource(Map<String, Object> po, String poId, String eventId,
                                                   String idempotencyKey, String shipmentId,
                                                   String sourceBucket) {
        String dcId = (String) po.get("dc_id");
        @SuppressWarnings("unchecked")
        List<Object> lines = (List<Object>) po.get("lines");

        long totalDispatched = 0;
        for (Object lineObj : lines) {
            Map<String, Object> line = Req.asObject(lineObj, "PO line");
            String skuId = (String) line.get("sku_id");
            Object quantityValue = line.get("quantity_each");
            long quantityEach = quantityValue instanceof Long l ? l.longValue() : 0L;
            ledger.record(ledger.nextAutoMovementId(), sourceBucket, StockLedger.IN_TRANSIT,
                    skuId, quantityEach);
            totalDispatched += quantityEach;
        }
        po.put("status", "DISPATCHED");
        dispatchedShipmentByPo.put(poId, shipmentId);
        outbox.append(OutboxModule.PO_DISPATCHED, poId, OutboxModule.textOf(po.get("store_id")), dcId,
                OutboxModule.singleSkuOfPo(po), totalDispatched,
                PurchasingModule.longField(po, "total_cost"));

        Map<String, Object> data = Json.obj(
                "event_id", eventId,
                "idempotency_key", idempotencyKey,
                "po_id", poId,
                "shipment_id", shipmentId,
                "dc_id", dcId,
                "status", "DISPATCHED",
                "total_dispatched_each", totalDispatched);
        cache(eventId, idempotencyKey, data);
        return data;
    }

    /**
     * Out-of-order reconciliation: the store receipt already arrived, so the dispatch
     * performs both legs (reserved -> in transit, in transit -> store on hand) and the
     * PO lands in DELIVERED. The shipment id must match the pending receipt.
     */
    private Map<String, Object> completePendingReceipt(Map<String, Object> po, String poId, String eventId,
                                                       String idempotencyKey, String shipmentId) {
        String pendingShipment = pendingReceiptShipmentByPo.get(poId);
        if (pendingShipment == null || !pendingShipment.equals(shipmentId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "shipment_id " + shipmentId + " does not match the pending receipt shipment for PO "
                            + poId + (pendingShipment == null ? " (none)" : " (" + pendingShipment + ")"));
        }
        String dcId = (String) po.get("dc_id");
        String storeId = (String) po.get("store_id");
        String reservedBucket = StockLedger.dcReserved(dcId);
        String storeBucket = StockLedger.storeOnHand(storeId);
        @SuppressWarnings("unchecked")
        List<Object> lines = (List<Object>) po.get("lines");

        long totalDispatched = 0;
        for (Object lineObj : lines) {
            Map<String, Object> line = Req.asObject(lineObj, "PO line");
            String skuId = (String) line.get("sku_id");
            Object quantityValue = line.get("quantity_each");
            long quantityEach = quantityValue instanceof Long l ? l.longValue() : 0L;
            ledger.record(ledger.nextAutoMovementId(), reservedBucket, StockLedger.IN_TRANSIT,
                    skuId, quantityEach);
            ledger.record(ledger.nextAutoMovementId(), StockLedger.IN_TRANSIT, storeBucket,
                    skuId, quantityEach);
            totalDispatched += quantityEach;
        }
        po.put("status", "DELIVERED");
        pendingReceiptShipmentByPo.remove(poId);
        dispatchedShipmentByPo.put(poId, shipmentId);
        outbox.append(OutboxModule.PO_DISPATCHED, poId, storeId, dcId,
                OutboxModule.singleSkuOfPo(po), totalDispatched,
                PurchasingModule.longField(po, "total_cost"));

        Map<String, Object> data = Json.obj(
                "event_id", eventId,
                "idempotency_key", idempotencyKey,
                "po_id", poId,
                "shipment_id", shipmentId,
                "dc_id", dcId,
                "status", "DELIVERED",
                "total_dispatched_each", totalDispatched);
        cache(eventId, idempotencyKey, data);
        return data;
    }

    private void cache(String eventId, String idempotencyKey, Map<String, Object> data) {
        byEventId.put(eventId, data);
        byIdempotencyKey.put(idempotencyKey, data);
    }
}
