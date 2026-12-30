import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Inbound supplier receiving: upstream supplier POs plus DC dock receiving (GRNs)
 * that credit DC available stock from EXTERNAL_VENDOR.
 */
public final class ReceivingModule {

    private static final String CREATED = "CREATED";
    private static final String ACKNOWLEDGED = "ACKNOWLEDGED";
    private static final String PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED";
    private static final String RECEIVED = "RECEIVED";

    /** Package-visible so cross-docking can settle receipts against the same SPO registry. */
    static final class SupplierPo {
        final String spoId;
        final String supplierId;
        final String dcId;
        final String skuId;
        final long orderedEach;
        long receivedEach;
        String status = CREATED;

        SupplierPo(String spoId, String supplierId, String dcId, String skuId, long orderedEach) {
            this.spoId = spoId;
            this.supplierId = supplierId;
            this.dcId = dcId;
            this.skuId = skuId;
            this.orderedEach = orderedEach;
        }

        Map<String, Object> snapshot() {
            return Json.obj(
                    "spo_id", spoId,
                    "supplier_id", supplierId,
                    "dc_id", dcId,
                    "sku_id", skuId,
                    "ordered_each", orderedEach,
                    "received_each", receivedEach,
                    "status", status);
        }
    }

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final OutboxModule outbox;
    private final Map<String, SupplierPo> supplierPos = new LinkedHashMap<>();
    private final Set<String> grnIds = new HashSet<>();

    public ReceivingModule(CatalogModule catalog, StockLedger ledger, OutboxModule outbox) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.outbox = outbox;
    }

    public Object createSupplierPo(Map<String, Object> body) {
        Req r = new Req(body);
        String spoId = r.nonEmptyString("spo_id");
        if (supplierPos.containsKey(spoId)) {
            throw ApiException.duplicate("supplier PO already exists: " + spoId);
        }
        String supplierId = r.nonEmptyString("supplier_id");
        String dcId = r.nonEmptyString("dc_id");
        String skuId = r.nonEmptyString("sku_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        catalog.requireSupplier(supplierId);
        catalog.requireDc(dcId);
        CatalogModule.Sku sku = catalog.requireSku(skuId);
        CatalogModule.SkuPack pack = catalog.resolvePack(sku, supplierId);
        long orderedEach = Units.toEach(unit, quantity, pack.unitsPerCase, pack.casesPerPallet);
        long moqEach = catalog.moqEach(sku, supplierId);
        if (orderedEach < moqEach) {
            throw ApiException.validation("ordered quantity " + orderedEach + " for sku " + skuId
                    + " from supplier " + supplierId + " is below MOQ " + moqEach);
        }
        if (orderedEach % pack.unitsPerCase != 0L) {
            throw ApiException.validation("ordered quantity " + orderedEach + " for sku " + skuId
                    + " from supplier " + supplierId + " must be a whole number of cases of "
                    + pack.unitsPerCase);
        }
        SupplierPo spo = new SupplierPo(spoId, supplierId, dcId, skuId, orderedEach);
        supplierPos.put(spoId, spo);
        return spo.snapshot();
    }

    public Object acknowledgeSupplierPo(Map<String, Object> body) {
        Req r = new Req(body);
        String spoId = r.nonEmptyString("spo_id");
        SupplierPo spo = requireSupplierPo(spoId);
        if (!CREATED.equals(spo.status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "supplier PO " + spoId + " cannot be acknowledged from status " + spo.status);
        }
        spo.status = ACKNOWLEDGED;
        return spo.snapshot();
    }

    public Object receiveSupplierGoods(Map<String, Object> body) {
        Req r = new Req(body);
        String grnId = r.nonEmptyString("grn_id");
        if (grnIds.contains(grnId)) {
            throw ApiException.duplicate("GRN already recorded: " + grnId);
        }
        String spoId = r.nonEmptyString("spo_id");
        long quantity = r.positiveInteger("quantity");
        String unit = Units.requireUnit(r.raw("unit"), "'unit'");
        SupplierPo spo = requireSupplierPo(spoId);
        if (!ACKNOWLEDGED.equals(spo.status) && !PARTIALLY_RECEIVED.equals(spo.status)) {
            throw new ApiException(ApiException.INVALID_STATE,
                    "supplier PO " + spoId + " cannot be received from status " + spo.status);
        }
        CatalogModule.Sku sku = catalog.requireSku(spo.skuId);
        CatalogModule.SkuPack pack = catalog.resolvePack(sku, spo.supplierId);
        long quantityEach = Units.toEach(unit, quantity, pack.unitsPerCase, pack.casesPerPallet);
        long remaining = spo.orderedEach - spo.receivedEach;
        if (quantityEach > remaining) {
            throw new ApiException(ApiException.OVER_RECEIPT,
                    "receipt of " + quantityEach + " exceeds remaining " + remaining
                            + " for supplier PO " + spoId);
        }

        // All checks passed: apply atomically.
        ledger.record(ledger.nextAutoMovementId(), StockLedger.EXTERNAL_VENDOR,
                StockLedger.dcAvailable(spo.dcId), spo.skuId, quantityEach);
        spo.receivedEach += quantityEach;
        spo.status = spo.receivedEach == spo.orderedEach ? RECEIVED : PARTIALLY_RECEIVED;
        grnIds.add(grnId);
        // Supplier goods receipts carry no store and no monetary amount.
        outbox.append(OutboxModule.SPO_RECEIVED, spoId, null, spo.dcId, spo.skuId, quantityEach, 0L);

        return Json.obj(
                "grn_id", grnId,
                "spo_id", spoId,
                "dc_id", spo.dcId,
                "sku_id", spo.skuId,
                "received_each", quantityEach,
                "total_received_each", spo.receivedEach,
                "status", spo.status);
    }

    /** Supplier id of a registered supplier PO, or null when the SPO does not exist. */
    public String supplierIdOfSpo(String spoId) {
        if (spoId == null) {
            return null;
        }
        SupplierPo spo = supplierPos.get(spoId);
        return spo == null ? null : spo.supplierId;
    }

    /** True when a GRN id is already used by any receiving path (shared uniqueness). */
    boolean grnExists(String grnId) {
        return grnIds.contains(grnId);
    }

    /** Claims a GRN id for a successful receipt performed by another receiving path. */
    void recordGrn(String grnId) {
        grnIds.add(grnId);
    }

    /** Mutable supplier PO for cross-dock settlement (callers validate before mutating). */
    SupplierPo supplierPoForUpdate(String spoId) {
        return requireSupplierPo(spoId);
    }

    /** Read-only snapshots of every supplier PO, for cross-echelon availability queries. */
    public List<Map<String, Object>> supplierPoSnapshots() {
        List<Map<String, Object>> snapshots = new ArrayList<>();
        for (SupplierPo spo : supplierPos.values()) {
            snapshots.add(spo.snapshot());
        }
        return snapshots;
    }

    private SupplierPo requireSupplierPo(String spoId) {
        SupplierPo spo = supplierPos.get(spoId);
        if (spo == null) {
            throw ApiException.notFound("supplier PO not found: " + spoId);
        }
        return spo;
    }
}
