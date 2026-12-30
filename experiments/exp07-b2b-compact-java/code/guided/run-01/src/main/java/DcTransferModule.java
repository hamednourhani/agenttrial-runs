import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Inter-DC stock rebalancing transfers. Stock leaves the source DC available bucket
 * into the explicit {@code IN_TRANSIT_INTER_DC} bucket and only lands at the
 * destination DC available bucket once the transfer is completed.
 */
public final class DcTransferModule {

    private static final String STATUS_IN_TRANSIT = "IN_TRANSIT";
    private static final String STATUS_COMPLETED = "COMPLETED";

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final ReconciliationModule reconciliation;
    private final Map<String, Map<String, Object>> transfers = new LinkedHashMap<>();

    public DcTransferModule(CatalogModule catalog, StockLedger ledger, ReconciliationModule reconciliation) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.reconciliation = reconciliation;
    }

    public Object initiateDcTransfer(Map<String, Object> body) {
        Req r = new Req(body);
        String transferId = r.nonEmptyString("transfer_id");
        if (transfers.containsKey(transferId)) {
            throw ApiException.duplicate("transfer already exists: " + transferId);
        }
        String fromDcId = r.nonEmptyString("from_dc_id");
        catalog.requireDc(fromDcId);
        String toDcId = r.nonEmptyString("to_dc_id");
        catalog.requireDc(toDcId);
        if (fromDcId.equals(toDcId)) {
            throw ApiException.validation("'from_dc_id' and 'to_dc_id' must be distinct");
        }
        String skuId = r.nonEmptyString("sku_id");
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        long quantityEach = sku.toEach(quantity, unit);

        requireNotFrozen(fromDcId, skuId);
        requireNotFrozen(toDcId, skuId);

        String fromBucket = StockLedger.dcAvailable(fromDcId);
        long available = ledger.balance(fromBucket, skuId);
        if (available < quantityEach) {
            throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                    "insufficient available stock for sku " + skuId + " in DC " + fromDcId
                            + ": available=" + available + ", requested=" + quantityEach);
        }

        // All checks passed: apply atomically.
        ledger.record(ledger.nextAutoMovementId(), fromBucket, StockLedger.IN_TRANSIT_INTER_DC,
                skuId, quantityEach);
        Map<String, Object> transfer = Json.obj(
                "transfer_id", transferId,
                "from_dc_id", fromDcId,
                "to_dc_id", toDcId,
                "sku_id", skuId,
                "quantity_each", quantityEach,
                "status", STATUS_IN_TRANSIT);
        transfers.put(transferId, transfer);
        return transfer;
    }

    public Object completeDcTransfer(Map<String, Object> body) {
        Req r = new Req(body);
        String transferId = r.nonEmptyString("transfer_id");
        Map<String, Object> transfer = requireTransfer(transferId);
        Object statusValue = transfer.get("status");
        if (!STATUS_IN_TRANSIT.equals(statusValue)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "transfer " + transferId + " cannot be completed from status " + statusValue);
        }
        String toDcId = (String) transfer.get("to_dc_id");
        String skuId = (String) transfer.get("sku_id");
        requireNotFrozen(toDcId, skuId);

        long quantityEach = ((Long) transfer.get("quantity_each")).longValue();
        ledger.record(ledger.nextAutoMovementId(), StockLedger.IN_TRANSIT_INTER_DC,
                StockLedger.dcAvailable(toDcId), skuId, quantityEach);
        transfer.put("status", STATUS_COMPLETED);
        return transfer;
    }

    public Object getTransfer(Map<String, Object> body) {
        Req r = new Req(body);
        String transferId = r.nonEmptyString("transfer_id");
        return requireTransfer(transferId);
    }

    private Map<String, Object> requireTransfer(String transferId) {
        Map<String, Object> transfer = transfers.get(transferId);
        if (transfer == null) {
            throw ApiException.notFound("transfer not found: " + transferId);
        }
        return transfer;
    }

    /** Read-only snapshots of every inter-DC transfer, for cross-echelon availability queries. */
    public List<Map<String, Object>> transferSnapshots() {
        return new ArrayList<>(transfers.values());
    }

    private void requireNotFrozen(String dcId, String skuId) {
        if (reconciliation.isFrozen(dcId, skuId)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "sku " + skuId + " at DC " + dcId + " is frozen pending reconciliation");
        }
    }
}
