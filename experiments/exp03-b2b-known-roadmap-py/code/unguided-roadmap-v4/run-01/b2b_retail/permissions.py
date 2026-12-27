"""Cross-cutting actor validation and authorization policy.

Every mutating operation accepts an optional ``actor`` field.  When omitted or
``None`` the actor defaults to ``SYSTEM`` which, like ``ADMIN``, is allowed on
every operation.  ``STORE``, ``SUPPLIER`` and ``WMS`` actors get a narrow set
of permitted operations, with ``STORE`` and ``SUPPLIER`` additionally pinned to
the store / supplier that owns the targeted resource.
"""

from .errors import DomainError

ACTOR_TYPES = ("STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM")

# Read-only operations never require an actor (but a supplied actor must still
# be well-formed).
READ_ONLY_OPS = frozenset(
    {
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
    }
)

# Operations restricted to ADMIN / SYSTEM actors.
ADMIN_OPS = frozenset({"set_supplier_credit", "ack_outbox"})

# STORE actor operations whose target store comes straight from the request.
_STORE_REQUEST_OPS = frozenset(
    {
        "submit_po",
        "reserve_fefo_po",
        "create_rma",
        "report_store_consumption",
    }
)

# STORE actor operations whose target store comes from the referenced PO.
_STORE_PO_OPS = frozenset(
    {
        "cancel_po",
        "amend_po",
        "ingest_store_receipt",
    }
)

STORE_OPS = _STORE_REQUEST_OPS | _STORE_PO_OPS

# SUPPLIER actor operations whose target supplier comes from the request.
_SUPPLIER_REQUEST_OPS = frozenset(
    {
        "create_supplier_po",
        "vmi_replenish",
    }
)

# SUPPLIER actor operations whose target supplier comes from the SPO.
_SUPPLIER_SPO_OPS = frozenset(
    {
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
    }
)

SUPPLIER_OPS = _SUPPLIER_REQUEST_OPS | _SUPPLIER_SPO_OPS

WMS_OPS = frozenset(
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


def _forbidden(actor_type, actor_id, op):
    return DomainError(
        "FORBIDDEN",
        f"actor {actor_type}:{actor_id} is not permitted to perform {op}",
    )


def _request_id(request, key):
    value = request.get(key)
    if not isinstance(value, str) or value.strip() == "":
        raise DomainError(
            "VALIDATION_ERROR", f"{key} must be a non-empty string"
        )
    return value.strip()


def parse_actor(request):
    """Return ``(actor_type, actor_id)`` for a request.

    Missing / ``None`` actor defaults to ``SYSTEM``.  Malformed actors or
    unknown actor types are rejected.
    """
    actor = request.get("actor")
    if actor is None:
        return ("SYSTEM", "SYSTEM")
    if not isinstance(actor, dict):
        raise DomainError("VALIDATION_ERROR", "actor must be an object")
    actor_type = actor.get("type")
    if not isinstance(actor_type, str) or actor_type not in ACTOR_TYPES:
        raise DomainError(
            "VALIDATION_ERROR",
            f"actor.type must be one of {', '.join(ACTOR_TYPES)}",
        )
    actor_id = actor.get("id")
    if not isinstance(actor_id, str) or actor_id.strip() == "":
        raise DomainError(
            "VALIDATION_ERROR", "actor.id must be a non-empty string"
        )
    return (actor_type, actor_id.strip())


class Authorizer:
    """Enforces the actor permission matrix before any handler runs."""

    def __init__(self, orders, receiving):
        self.orders = orders
        self.receiving = receiving

    # ------------------------------------------------------------------
    # target resolution
    # ------------------------------------------------------------------
    def _store_from_request(self, request):
        return _request_id(request, "store_id")

    def _store_from_po(self, request):
        po_id = _request_id(request, "po_id")
        po = self.orders.pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", f"unknown po_id: {po_id}")
        return po["store_id"]

    def _supplier_from_request(self, request):
        return _request_id(request, "supplier_id")

    def _supplier_from_spo(self, request):
        spo_id = _request_id(request, "spo_id")
        spo = self.receiving.supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        return spo["supplier_id"]

    # ------------------------------------------------------------------
    # policy
    # ------------------------------------------------------------------
    def check(self, op, request):
        actor_type, actor_id = parse_actor(request)
        if op in READ_ONLY_OPS:
            return
        if actor_type in ("SYSTEM", "ADMIN"):
            return

        if op in ADMIN_OPS:
            raise _forbidden(actor_type, actor_id, op)

        if actor_type == "WMS":
            if op not in WMS_OPS:
                raise _forbidden(actor_type, actor_id, op)
            return

        if actor_type == "STORE":
            if op not in STORE_OPS:
                raise _forbidden(actor_type, actor_id, op)
            if op in _STORE_REQUEST_OPS:
                target = self._store_from_request(request)
            else:
                target = self._store_from_po(request)
            if target != actor_id:
                raise _forbidden(actor_type, actor_id, op)
            return

        if actor_type == "SUPPLIER":
            if op not in SUPPLIER_OPS:
                raise _forbidden(actor_type, actor_id, op)
            if op in _SUPPLIER_REQUEST_OPS:
                target = self._supplier_from_request(request)
            else:
                target = self._supplier_from_spo(request)
            if target != actor_id:
                raise _forbidden(actor_type, actor_id, op)
            return

        # Unreachable: actor types were validated above.
        raise _forbidden(actor_type, actor_id, op)
