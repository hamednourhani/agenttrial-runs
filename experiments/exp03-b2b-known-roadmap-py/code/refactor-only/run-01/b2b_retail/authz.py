"""Cross-cutting actor permission enforcement for mutating operations.

Every request may carry an optional ``actor`` describing who is calling.
``ADMIN`` and ``SYSTEM`` (the default when no actor is supplied) may perform
every operation; the other actor types are limited to the operations they own,
and — where a record belongs to someone — to their own records only.

Authorization runs before the operation's handler, so a rejected call can never
leave a ledger, credit or state side effect behind.
"""

from .validation import DomainError, require_dict, require_non_empty_str

ACTOR_STORE = "STORE"
ACTOR_SUPPLIER = "SUPPLIER"
ACTOR_WMS = "WMS"
ACTOR_ADMIN = "ADMIN"
ACTOR_SYSTEM = "SYSTEM"

ACTOR_TYPES = (ACTOR_STORE, ACTOR_SUPPLIER, ACTOR_WMS, ACTOR_ADMIN, ACTOR_SYSTEM)
# Actor types that may perform every mutating operation.
UNRESTRICTED_ACTORS = (ACTOR_ADMIN, ACTOR_SYSTEM)

# How a scoped operation's target id is found: straight from a request field,
# or from the record the request names.
_FIELD = "field"
_PO_STORE = "po_store"
_SPO_SUPPLIER = "spo_supplier"

# STORE operations: only for the store the request (or its PO) targets.
_STORE_OPS = {
    "submit_po": ("store_id", _FIELD),
    "reserve_fefo_po": ("store_id", _FIELD),
    "create_rma": ("store_id", _FIELD),
    "report_store_consumption": ("store_id", _FIELD),
    "cancel_po": ("po_id", _PO_STORE),
    "amend_po": ("po_id", _PO_STORE),
    "ingest_store_receipt": ("po_id", _PO_STORE),
}

# SUPPLIER operations: only for the supplier the request (or its SPO) targets.
_SUPPLIER_OPS = {
    "create_supplier_po": ("supplier_id", _FIELD),
    "vmi_replenish": ("supplier_id", _FIELD),
    "acknowledge_supplier_po": ("spo_id", _SPO_SUPPLIER),
    "receive_supplier_goods": ("spo_id", _SPO_SUPPLIER),
    "receive_cross_dock": ("spo_id", _SPO_SUPPLIER),
}

# WMS acts on physical stock, so no per-record ownership rule applies: every
# permitted operation maps to a missing target rule (``None``).
_WMS_OPS = frozenset(
    (
        "ingest_wms_dispatch",
        "ingest_store_receipt",
        "stock_in",
        "stock_out",
        "receive_lot",
        "quarantine_expired_lots",
        "initiate_dc_transfer",
        "complete_dc_transfer",
    )
)

_SCOPED_OPS = {
    ACTOR_STORE: _STORE_OPS,
    ACTOR_SUPPLIER: _SUPPLIER_OPS,
    ACTOR_WMS: {op: None for op in _WMS_OPS},
}

# Mutating operations reserved for ADMIN/SYSTEM.
_ADMIN_OPS = frozenset(
    (
        "register_supplier",
        "register_dc",
        "register_store",
        "register_sku",
        "register_vendor_pack",
        "set_sku_order_rules",
        "set_store_dc_affinity",
        "set_supplier_credit",
        "allocate_fair_share",
        "release_allocation",
        "inject_balance_drift",
        "reconcile_sku",
        "rebuild_projection",
        "dispose_rma",
        "set_clock",
        "advance_clock",
        "set_vmi_config",
        "record_store_discrepancy_receipt",
        "ack_outbox",
    )
)

# Query operations: any actor may call them, so only the actor shape is checked.
_READ_OPS = frozenset(
    (
        "convert_uom",
        "get_entity",
        "get_balance",
        "export_ledger",
        "get_po",
        "get_transfer",
        "get_atp",
        "get_cross_dock_atp",
        "get_clock",
        "get_supplier_credit",
        "get_outbox",
        "get_settlement",
    )
)


def parse_actor(request):
    """Return the acting principal; an omitted or ``None`` actor means SYSTEM."""
    raw = request.get("actor")
    if raw is None:
        return {"type": ACTOR_SYSTEM, "id": ACTOR_SYSTEM}
    actor = require_dict(raw, "actor")
    actor_type = actor.get("type")
    if actor_type not in ACTOR_TYPES:
        raise DomainError(
            "INVALID_ACTOR",
            f"actor type must be one of: {', '.join(ACTOR_TYPES)}",
        )
    actor_id = require_non_empty_str(actor.get("id"), "actor.id")
    return {"type": actor_type, "id": actor_id}


def _as_id(value):
    """Normalize a request/target identifier the way handlers do."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _denied(actor, op):
    return DomainError(
        "PERMISSION_DENIED",
        f"actor type '{actor['type']}' is not permitted to perform '{op}'",
    )


class Authorizer:
    """Enforces actor permissions ahead of every mutating operation."""

    def __init__(self, po_store_id, spo_supplier_id):
        # Resolvers mapping a PO / supplier PO id to the id that owns it.
        self._po_store_id = po_store_id
        self._spo_supplier_id = spo_supplier_id

    def authorize(self, op, request):
        """Validate the actor and enforce its permission for ``op``."""
        actor = parse_actor(request)
        if op in _READ_OPS or actor["type"] in UNRESTRICTED_ACTORS:
            return actor
        permitted = _SCOPED_OPS[actor["type"]]
        if op not in permitted:
            raise _denied(actor, op)
        rule = permitted[op]
        if rule is None or self._owns_target(rule, request, actor["id"]):
            return actor
        raise _denied(actor, op)

    def validate(self, ops):
        """Fail loudly when an operation has no (or several) classifications."""
        classified = set(_READ_OPS) | set(_ADMIN_OPS)
        for table in _SCOPED_OPS.values():
            classified |= set(table)
        unknown = sorted(set(ops) - classified)
        if unknown:
            raise ValueError(f"operations without an authorization rule: {unknown}")
        stale = sorted(classified - set(ops))
        if stale:
            raise ValueError(f"authorization rules for unknown operations: {stale}")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _owns_target(self, rule, request, actor_id):
        """Report whether ``actor_id`` owns the record the request targets."""
        field, kind = rule
        target_id = _as_id(request.get(field))
        if target_id is None:
            return False
        if kind == _FIELD:
            return target_id == actor_id
        resolver = self._po_store_id if kind == _PO_STORE else self._spo_supplier_id
        return resolver(target_id) == actor_id
