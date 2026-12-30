import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Store receipt ingestion, idempotent on both event_id and idempotency_key (only
 * successful receipts are cached).
 *
 * Normal order (PO already DISPATCHED): moves IN_TRANSIT -> STORE:<store>:ON_HAND and
 * the PO becomes DELIVERED. Out of order (PO still RESERVED): no ledger movement is
 * appended (IN_TRANSIT must never go negative); the receipt is recorded as pending and
 * the PO becomes RECEIPT_PENDING_DISPATCH, to be completed by the later WMS dispatch.
 */
public final class StoreReceiptModule {

    private final StockLedger ledger;
    private final PurchasingModule purchasing;
    private final WmsModule wms;
    private final OutboxModule outbox;
    private final Map<String, Map<String, Object>> byEventId = new HashMap<>();
    private final Map<String, Map<String, Object>> byIdempotencyKey = new HashMap<>();

    public StoreReceiptModule(StockLedger ledger, PurchasingModule purchasing, WmsModule wms,
                              OutboxModule outbox) {
        this.ledger = ledger;
        this.purchasing = purchasing;
        this.wms = wms;
        this.outbox = outbox;
    }

    public Object ingestStoreReceipt(Map<String, Object> body) {
        Req r = new Req(body);
        String eventId = r.nonEmptyString("event_id");
        String idempotencyKey = r.nonEmptyString("idempotency_key");
        String poId = r.nonEmptyString("po_id");
        String shipmentId = r.nonEmptyString("shipment_id");

        // Idempotency first: replays return the original data with zero ledger effect.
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
        String storeId = (String) po.get("store_id");
        @SuppressWarnings("unchecked")
        List<Object> lines = (List<Object>) po.get("lines");

        if ("DISPATCHED".equals(status)) {
            String dispatchedShipment = wms.dispatchedShipmentId(poId);
            if (dispatchedShipment == null || !dispatchedShipment.equals(shipmentId)) {
                throw new ApiException(ApiException.INVALID_STATE,
                        "shipment_id " + shipmentId + " does not match the dispatched shipment for PO "
                                + poId + (dispatchedShipment == null ? " (none)" : " (" + dispatchedShipment + ")"));
            }
            String storeBucket = StockLedger.storeOnHand(storeId);
            long totalReceived = 0L;
            for (Object lineObj : lines) {
                Map<String, Object> line = Req.asObject(lineObj, "PO line");
                String skuId = (String) line.get("sku_id");
                Object quantityValue = line.get("quantity_each");
                long quantityEach = quantityValue instanceof Long l ? l.longValue() : 0L;
                if (quantityEach > 0L) {
                    ledger.record(ledger.nextAutoMovementId(), StockLedger.IN_TRANSIT, storeBucket,
                            skuId, quantityEach);
                }
                totalReceived += quantityEach;
            }
            po.put("status", "DELIVERED");
            outbox.append(OutboxModule.GOODS_RECEIVED, poId, storeId,
                    OutboxModule.textOf(po.get("dc_id")), OutboxModule.singleSkuOfPo(po), totalReceived,
                    PurchasingModule.longField(po, "total_cost"));

            Map<String, Object> data = Json.obj(
                    "event_id", eventId,
                    "idempotency_key", idempotencyKey,
                    "po_id", poId,
                    "shipment_id", shipmentId,
                    "store_id", storeId,
                    "status", "DELIVERED",
                    "total_received_each", totalReceived,
                    "anomaly", null);
            cache(eventId, idempotencyKey, data);
            return data;
        }

        if ("RESERVED".equals(status)) {
            // Out of order: nothing may leave IN_TRANSIT until the dispatch adds to it.
            wms.registerPendingReceipt(poId, shipmentId);
            po.put("status", "RECEIPT_PENDING_DISPATCH");
            long totalExpected = PurchasingModule.totalLineEach(po);

            Map<String, Object> data = Json.obj(
                    "event_id", eventId,
                    "idempotency_key", idempotencyKey,
                    "po_id", poId,
                    "shipment_id", shipmentId,
                    "store_id", storeId,
                    "status", "RECEIPT_PENDING_DISPATCH",
                    "total_received_each", totalExpected,
                    "anomaly", "OUT_OF_ORDER_RECEIPT");
            cache(eventId, idempotencyKey, data);
            return data;
        }

        throw new ApiException(ApiException.INVALID_STATE,
                "PO " + poId + " cannot be received from status " + status);
    }

    private void cache(String eventId, String idempotencyKey, Map<String, Object> data) {
        byEventId.put(eventId, data);
        byIdempotencyKey.put(idempotencyKey, data);
    }
}
