import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Cross-echelon Available-to-Promise query: a strictly read-only synthesis of DC ledger
 * balances, inbound supplier POs, in-transit inter-DC transfers, backordered POs and
 * lot-level expiry tracking.
 */
public final class AtpModule {

    private static final Set<String> INBOUND_STATUSES =
            Set.of("CREATED", "ACKNOWLEDGED", "PARTIALLY_RECEIVED");
    private static final String STATUS_IN_TRANSIT = "IN_TRANSIT";
    private static final String STATUS_BACKORDERED = "BACKORDERED";

    private final CatalogModule catalog;
    private final StockLedger ledger;
    private final LotModule lots;
    private final PurchasingModule purchasing;
    private final ReceivingModule receiving;
    private final DcTransferModule transfers;
    private final BusinessClock clock;

    public AtpModule(CatalogModule catalog, StockLedger ledger, LotModule lots, PurchasingModule purchasing,
                     ReceivingModule receiving, DcTransferModule transfers, BusinessClock clock) {
        this.catalog = catalog;
        this.ledger = ledger;
        this.lots = lots;
        this.purchasing = purchasing;
        this.receiving = receiving;
        this.transfers = transfers;
        this.clock = clock;
    }

    public Object getAtp(Map<String, Object> body) {
        Req r = new Req(body);
        String dcId = r.nonEmptyString("dc_id");
        catalog.requireDc(dcId);
        String skuId = r.nonEmptyString("sku_id");
        catalog.requireSku(skuId);
        // Explicit as_of_date wins; otherwise the business clock date applies when set, and
        // an unset clock keeps the legacy behaviour (no expiry filter).
        String asOfDate = null;
        if (r.raw("as_of_date") != null) {
            asOfDate = IsoDate.require(r.raw("as_of_date"), "'as_of_date'");
        } else if (clock.isSet()) {
            asOfDate = clock.now();
        }

        long ledgerAvailable = ledger.balance(StockLedger.dcAvailable(dcId), skuId);
        long reservedEach = ledger.balance(StockLedger.dcReserved(dcId), skuId);

        // Lot view: expired lots reduce available stock on as_of_date and are hidden.
        List<LotModule.Lot> tracked = new ArrayList<>(lots.lotsAt(dcId, skuId));
        tracked.sort(LotModule.FEFO_ORDER);
        long expiredAvailable = 0L;
        List<Object> lotLines = new ArrayList<>();
        for (LotModule.Lot lot : tracked) {
            if (lot.availableEach <= 0L) {
                continue;
            }
            if (asOfDate != null && IsoDate.compare(lot.expiryDate, asOfDate) <= 0) {
                expiredAvailable += lot.availableEach;
                continue;
            }
            lotLines.add(Json.obj(
                    "lot_id", lot.lotId,
                    "expiry_date", lot.expiryDate,
                    "available_each", lot.availableEach));
        }
        long availableEach = ledgerAvailable - expiredAvailable;

        long inboundPoEach = inboundPoEach(dcId, skuId);
        long inTransitInEach = inTransitInEach(dcId, skuId);
        long backorderedEach = backorderedEach(dcId, skuId);
        long netAtpEach = availableEach + inboundPoEach + inTransitInEach - backorderedEach;

        return Json.obj(
                "dc_id", dcId,
                "sku_id", skuId,
                "available_each", availableEach,
                "reserved_each", reservedEach,
                "inbound_po_each", inboundPoEach,
                "in_transit_in_each", inTransitInEach,
                "backordered_each", backorderedEach,
                "net_atp_each", netAtpEach,
                "lots", lotLines);
    }

    // ------------------------------------------------------------- internals

    /**
     * Non-expired available Each on a date: the AVAILABLE ledger balance minus the stock
     * sitting in lots already expired on or before that date. Shared with cross-dock ATP.
     */
    long availableEachOn(String dcId, String skuId, String asOfDate) {
        long expired = 0L;
        for (LotModule.Lot lot : lots.lotsAt(dcId, skuId)) {
            if (lot.availableEach > 0L && IsoDate.compare(lot.expiryDate, asOfDate) <= 0) {
                expired += lot.availableEach;
            }
        }
        return ledger.balance(StockLedger.dcAvailable(dcId), skuId) - expired;
    }

    /** Open supplier-PO quantity still expected at this DC for this SKU. */
    long inboundPoEach(String dcId, String skuId) {
        long total = 0L;
        for (Map<String, Object> spo : receiving.supplierPoSnapshots()) {
            if (!dcId.equals(spo.get("dc_id")) || !skuId.equals(spo.get("sku_id"))) {
                continue;
            }
            Object status = spo.get("status");
            if (!(status instanceof String s) || !INBOUND_STATUSES.contains(s)) {
                continue;
            }
            total += asLong(spo.get("ordered_each")) - asLong(spo.get("received_each"));
        }
        return total;
    }

    /** Inter-DC transfers already on their way into this DC for this SKU. */
    long inTransitInEach(String dcId, String skuId) {
        long total = 0L;
        for (Map<String, Object> transfer : transfers.transferSnapshots()) {
            if (!STATUS_IN_TRANSIT.equals(transfer.get("status"))) {
                continue;
            }
            if (!dcId.equals(transfer.get("to_dc_id")) || !skuId.equals(transfer.get("sku_id"))) {
                continue;
            }
            total += asLong(transfer.get("quantity_each"));
        }
        return total;
    }

    /** Quantity promised to stores on backordered POs (root or child) at this DC. */
    long backorderedEach(String dcId, String skuId) {
        long total = 0L;
        for (Map<String, Object> po : purchasing.poSnapshots()) {
            if (!STATUS_BACKORDERED.equals(po.get("status")) || !dcId.equals(po.get("dc_id"))) {
                continue;
            }
            Object linesValue = po.get("lines");
            if (!(linesValue instanceof List<?> lines)) {
                continue;
            }
            for (Object lineValue : lines) {
                if (!(lineValue instanceof Map<?, ?> rawLine)) {
                    continue;
                }
                Map<String, Object> line = Req.asObject(rawLine, "PO line");
                if (!skuId.equals(line.get("sku_id"))) {
                    continue;
                }
                total += asLong(line.get("quantity_each"));
            }
        }
        return total;
    }

    private static long asLong(Object value) {
        return value instanceof Long l ? l.longValue() : 0L;
    }
}
