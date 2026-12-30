import java.util.Map;
import java.util.Set;

/**
 * Cross-cutting actor parsing and authorization, enforced by the routing layer before any
 * domain handler runs so an unauthorized request never touches ledger, credit or stored
 * state. Read-only operations ignore the optional {@code actor} field entirely.
 */
public final class AuthModule {

    public static final String STORE = "STORE";
    public static final String SUPPLIER = "SUPPLIER";
    public static final String WMS = "WMS";
    public static final String ADMIN = "ADMIN";
    public static final String SYSTEM = "SYSTEM";

    private static final Set<String> ACTOR_TYPES = Set.of(STORE, SUPPLIER, WMS, ADMIN, SYSTEM);

    /** Operations that never mutate state and therefore never require authorization. */
    private static final Set<String> READ_ONLY_OPS = Set.of(
            "convert_uom", "get_entity", "get_balance", "export_ledger", "get_po",
            "get_atp", "get_cross_dock_atp", "get_transfer", "get_clock", "get_supplier_credit",
            "get_outbox", "get_settlement");

    /** Mutating operations a STORE actor may invoke (scoped to its own store). */
    private static final Set<String> STORE_OPS = Set.of(
            "submit_po", "reserve_fefo_po", "cancel_po", "amend_po",
            "ingest_store_receipt", "create_rma", "report_store_consumption");

    /** Mutating operations a SUPPLIER actor may invoke (scoped to its own supplier id). */
    private static final Set<String> SUPPLIER_OPS = Set.of(
            "create_supplier_po", "acknowledge_supplier_po", "receive_supplier_goods",
            "receive_cross_dock", "vmi_replenish");

    /** Mutating operations a WMS actor may invoke (no target scoping). */
    private static final Set<String> WMS_OPS = Set.of(
            "ingest_wms_dispatch", "ingest_store_receipt", "stock_in", "stock_out",
            "receive_lot", "quarantine_expired_lots", "initiate_dc_transfer", "complete_dc_transfer");

    /** STORE ops whose target store id lives directly in the request body. */
    private static final Set<String> STORE_REQUEST_SCOPED_OPS = Set.of(
            "submit_po", "reserve_fefo_po", "create_rma", "report_store_consumption");

    /** SUPPLIER ops whose target supplier id lives directly in the request body. */
    private static final Set<String> SUPPLIER_REQUEST_SCOPED_OPS = Set.of(
            "create_supplier_po", "vmi_replenish");

    /** A resolved actor: a known type plus a non-empty identifier. */
    public record Actor(String type, String id) {
    }

    private final PurchasingModule purchasing;
    private final ReceivingModule receiving;

    public AuthModule(PurchasingModule purchasing, ReceivingModule receiving) {
        this.purchasing = purchasing;
        this.receiving = receiving;
    }

    /**
     * Parses and validates the optional {@code actor} field. Absent or explicit JSON null
     * defaults to {@code SYSTEM} (full backward compatibility); any present non-null value
     * must be an object with a known {@code type} and a non-empty string {@code id}.
     */
    public Actor parseActor(Map<String, Object> body) {
        Object raw = body.get("actor");
        if (raw == null) {
            return new Actor(SYSTEM, SYSTEM);
        }
        if (!(raw instanceof Map<?, ?>)) {
            throw ApiException.validation("'actor' must be a JSON object");
        }
        Map<String, Object> actor = Req.asObject(raw, "'actor'");
        Object typeValue = actor.get("type");
        if (!(typeValue instanceof String typeString)) {
            throw ApiException.validation("'actor.type' must be a string");
        }
        if (!ACTOR_TYPES.contains(typeString)) {
            throw ApiException.validation("'actor.type' must be one of STORE, SUPPLIER, WMS, ADMIN, SYSTEM");
        }
        Object idValue = actor.get("id");
        if (!(idValue instanceof String idString)) {
            throw ApiException.validation("'actor.id' must be a string");
        }
        String id = idString.trim();
        if (id.isEmpty()) {
            throw ApiException.validation("'actor.id' must be a non-empty string");
        }
        return new Actor(typeString, id);
    }

    /**
     * Enforces the actor permission matrix for one request. Called before the owning
     * handler so rejections are atomic; read-only operations are passed through untouched.
     */
    public void enforce(String op, Map<String, Object> body) {
        if (READ_ONLY_OPS.contains(op)) {
            return;
        }
        Actor actor = parseActor(body);
        switch (actor.type()) {
            case SYSTEM, ADMIN -> {
                return;
            }
            case STORE -> {
                if (!STORE_OPS.contains(op)) {
                    throw forbidden(actor, op);
                }
                String targetStore = STORE_REQUEST_SCOPED_OPS.contains(op)
                        ? trimmedString(body, "store_id")
                        : purchasing.storeIdOfPo(trimmedString(body, "po_id"));
                // An unresolvable target is rejected by the handler itself (no side effects).
                if (targetStore != null && !targetStore.equals(actor.id())) {
                    throw forbidden(actor, op);
                }
            }
            case SUPPLIER -> {
                if (!SUPPLIER_OPS.contains(op)) {
                    throw forbidden(actor, op);
                }
                String targetSupplier = SUPPLIER_REQUEST_SCOPED_OPS.contains(op)
                        ? trimmedString(body, "supplier_id")
                        : receiving.supplierIdOfSpo(trimmedString(body, "spo_id"));
                if (targetSupplier != null && !targetSupplier.equals(actor.id())) {
                    throw forbidden(actor, op);
                }
            }
            case WMS -> {
                if (!WMS_OPS.contains(op)) {
                    throw forbidden(actor, op);
                }
            }
            default -> throw forbidden(actor, op);
        }
    }

    /** Trimmed non-empty string value of a request key, or null when absent/non-string. */
    private static String trimmedString(Map<String, Object> body, String key) {
        Object value = body.get(key);
        if (!(value instanceof String s)) {
            return null;
        }
        String trimmed = s.trim();
        return trimmed.isEmpty() ? null : trimmed;
    }

    private static ApiException forbidden(Actor actor, String op) {
        return new ApiException(ApiException.FORBIDDEN,
                "actor " + actor.type() + ":" + actor.id() + " is not permitted to perform " + op);
    }
}
