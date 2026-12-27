"""Cross-cutting actor permission enforcement for mutating operations.

Every mutating operation accepts an optional ``actor`` field of the shape
``{"type": "STORE" | "SUPPLIER" | "WMS" | "ADMIN" | "SYSTEM", "id": str}``.
An absent/``None`` actor defaults to ``SYSTEM`` (full access). Authorization
is proven by the routing layer *before* the owning handler runs, so an
unauthorized or malformed actor never leaves state, credit, or ledger side
effects.
"""

from .errors import DomainError

ACTOR_STORE = "STORE"
ACTOR_SUPPLIER = "SUPPLIER"
ACTOR_WMS = "WMS"
ACTOR_ADMIN = "ADMIN"
ACTOR_SYSTEM = "SYSTEM"
VALID_ACTOR_TYPES = (
    ACTOR_STORE,
    ACTOR_SUPPLIER,
    ACTOR_WMS,
    ACTOR_ADMIN,
    ACTOR_SYSTEM,
)

# --- Operation permission sets ----------------------------------------------
# Store-scoped operations (additionally require actor.id == target store_id).
STORE_ALLOWED_OPS = frozenset(
    {
        "submit_po",
        "reserve_fefo_po",
        "cancel_po",
        "amend_po",
        "ingest_store_receipt",
        "create_rma",
        "report_store_consumption",
    }
)

# Supplier-scoped operations (additionally require actor.id == supplier_id).
SUPPLIER_ALLOWED_OPS = frozenset(
    {
        "create_supplier_po",
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
        "vmi_replenish",
    }
)

# Warehouse-management operations (no entity id scoping).
WMS_ALLOWED_OPS = frozenset(
    {
        "ingest_wms_dispatch",
        "ingest_store_receipt",
        "stock_in",
        "stock_out",
        "receive_lot",
        "quarantine_expired_lots",
        "initiate_dc_transfer",
        "complete_dc_transfer",
    }
)

# Everything else that mutates requires ADMIN or SYSTEM.
ADMIN_ONLY_OPS = frozenset(
    {
        "register_supplier",
        "register_dc",
        "register_store",
        "register_sku",
        "register_vendor_pack",
        "set_sku_order_rules",
        "set_store_dc_affinity",
        "inject_balance_drift",
        "reconcile_sku",
        "rebuild_projection",
        "record_store_discrepancy_receipt",
        "dispose_rma",
        "allocate_fair_share",
        "release_allocation",
        "set_clock",
        "advance_clock",
        "set_vmi_config",
        "set_supplier_credit",
        "ack_outbox",
    }
)

MUTATING_OPS = (
    STORE_ALLOWED_OPS
    | SUPPLIER_ALLOWED_OPS
    | WMS_ALLOWED_OPS
    | ADMIN_ONLY_OPS
)

# Ops whose target store id lives directly in the request.
_STORE_REQUEST_FIELD_OPS = frozenset(
    {
        "submit_po",
        "reserve_fefo_po",
        "create_rma",
        "report_store_consumption",
    }
)

# Ops whose target supplier id lives directly in the request.
_SUPPLIER_REQUEST_FIELD_OPS = frozenset(
    {
        "create_supplier_po",
        "vmi_replenish",
    }
)


def _forbidden(actor_type, actor_id, op):
    return DomainError(
        "FORBIDDEN",
        f"actor {actor_type}:{actor_id} is not permitted to perform {op}",
    )


def _request_str(request, key):
    """Stripped non-empty string field from *request*, or ``None``."""
    value = request.get(key)
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def parse_actor(request):
    """Return ``(actor_type, actor_id)``; absent/``None`` defaults to SYSTEM."""
    if "actor" not in request or request["actor"] is None:
        return ACTOR_SYSTEM, None
    raw = request["actor"]
    if not isinstance(raw, dict):
        raise DomainError(
            "INVALID_ARGUMENT",
            "actor must be a dict with 'type' and non-empty string 'id'",
        )
    actor_type = raw.get("type")
    if not isinstance(actor_type, str) or actor_type.strip() not in VALID_ACTOR_TYPES:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"actor.type must be one of {list(VALID_ACTOR_TYPES)}",
        )
    actor_id = raw.get("id")
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise DomainError(
            "INVALID_ARGUMENT", "actor.id must be a non-empty string"
        )
    return actor_type.strip(), actor_id.strip()


def _store_target(state, op, request):
    """Resolve the store id an op targets (``None`` when unresolvable)."""
    if op in _STORE_REQUEST_FIELD_OPS:
        return _request_str(request, "store_id")
    po_id = _request_str(request, "po_id")
    if po_id is None:
        return None
    po = state.pos.get(po_id)
    if not isinstance(po, dict):
        return None
    return po.get("store_id")


def _supplier_target(state, op, request):
    """Resolve the supplier id an op targets (``None`` when unresolvable)."""
    if op in _SUPPLIER_REQUEST_FIELD_OPS:
        return _request_str(request, "supplier_id")
    spo_id = _request_str(request, "spo_id")
    if spo_id is not None:
        spo = state.supplier_pos.get(spo_id)
        if isinstance(spo, dict) and isinstance(spo.get("supplier_id"), str):
            return spo["supplier_id"]
        # Unknown SPO: defer to the request field (handler reports NOT_FOUND).
    return _request_str(request, "supplier_id")


def authorize(state, op, request):
    """Raise unless the request's actor may perform mutating *op*.

    The actor shape is always validated; read-only operations impose no
    permission restriction beyond that. Must be called before the handler so
    no state, credit, or ledger mutation can occur for a rejected caller.
    """
    actor_type, actor_id = parse_actor(request)
    if op not in MUTATING_OPS:
        return
    if actor_type in (ACTOR_SYSTEM, ACTOR_ADMIN):
        return

    if actor_type == ACTOR_WMS:
        if op in WMS_ALLOWED_OPS:
            return
        raise _forbidden(actor_type, actor_id, op)

    if actor_type == ACTOR_STORE:
        if op not in STORE_ALLOWED_OPS:
            raise _forbidden(actor_type, actor_id, op)
        target = _store_target(state, op, request)
        if target is not None and target == actor_id:
            return
        raise _forbidden(actor_type, actor_id, op)

    # actor_type == ACTOR_SUPPLIER
    if op not in SUPPLIER_ALLOWED_OPS:
        raise _forbidden(actor_type, actor_id, op)
    target = _supplier_target(state, op, request)
    if target is not None and target == actor_id:
        return
    raise _forbidden(actor_type, actor_id, op)
