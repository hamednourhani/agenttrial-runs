import java.util.Map;

/** Stock ledger operations: stock_in, stock_out, get_balance, export_ledger. */
public final class LedgerModule {

    private final CatalogModule catalog;
    private final StockLedger ledger;

    public LedgerModule(CatalogModule catalog, StockLedger ledger) {
        this.catalog = catalog;
        this.ledger = ledger;
    }

    public Object stockIn(Map<String, Object> body) {
        Req r = new Req(body);
        String movementId = r.nonEmptyString("movement_id");
        String dcId = r.nonEmptyString("dc_id");
        String skuId = r.nonEmptyString("sku_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        catalog.requireDc(dcId);
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        ledger.requireUnusedMovementId(movementId);
        long quantityEach = sku.toEach(quantity, unit);
        String toBucket = StockLedger.dcAvailable(dcId);
        return ledger.record(movementId, StockLedger.EXTERNAL_VENDOR, toBucket, skuId, quantityEach);
    }

    public Object stockOut(Map<String, Object> body) {
        Req r = new Req(body);
        String movementId = r.nonEmptyString("movement_id");
        String dcId = r.nonEmptyString("dc_id");
        String skuId = r.nonEmptyString("sku_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        catalog.requireDc(dcId);
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        ledger.requireUnusedMovementId(movementId);
        long quantityEach = sku.toEach(quantity, unit);
        String fromBucket = StockLedger.dcAvailable(dcId);
        long available = ledger.balance(fromBucket, skuId);
        if (available < quantityEach) {
            throw new ApiException(ApiException.INSUFFICIENT_STOCK,
                    "insufficient available stock for sku " + skuId + " in DC " + dcId
                            + ": available=" + available + ", requested=" + quantityEach);
        }
        return ledger.record(movementId, fromBucket, StockLedger.OUTBOUND_CONSUMED, skuId, quantityEach);
    }

    public Object getBalance(Map<String, Object> body) {
        Req r = new Req(body);
        String bucket = r.nonEmptyString("bucket");
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireSku(skuId);
        return Json.obj("bucket", bucket, "sku_id", skuId, "quantity_each", ledger.balance(bucket, skuId));
    }

    public Object exportLedger(Map<String, Object> body) {
        return Json.obj("movements", ledger.exportMovements());
    }
}
