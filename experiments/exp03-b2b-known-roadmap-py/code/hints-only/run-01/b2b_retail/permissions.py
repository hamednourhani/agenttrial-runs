"""Cross-cutting actor authorization for every mutating operation.

Every mutating request may carry an optional ``"actor"`` object::

    {"type": "STORE" | "SUPPLIER" | "WMS" | "ADMIN" | "SYSTEM", "id": str}

When ``actor`` is absent (or ``None``) the caller is treated as ``SYSTEM``,
which preserves full backward compatibility.  Authorization is evaluated
*before* the routed handler runs, so a rejected request can never touch the
ledger, store credit or any other piece of state.

The rules are declarative per operation:

* ``ADMIN`` / ``SYSTEM``: permitted everywhere.
* ``STORE``: only store-scoped operations, and only when ``actor.id`` matches
  the target store (either the request's ``store_id`` or the target PO's
  ``store_id``).
* ``SUPPLIER``: only supplier-scoped operations, and only when ``actor.id``
  matches the request's or supplier PO's ``supplier_id``.
* ``WMS``: only the warehouse-execution operations (no id matching).
* Read-only operations are never authorization-checked.
"""

from .errors import ApiError, FORBIDDEN, VALIDATION_ERROR
from .validation import check_non_empty_str

#: Actor types understood by the permission layer.
ACTOR_TYPES = ("STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM")

#: Default actor used when the request carries no (or a ``None``) actor.
DEFAULT_ACTOR = {"type": "SYSTEM", "id": "SYSTEM"}

#: Privileged actor types permitted on every operation.
PRIVILEGED_TYPES = ("SYSTEM", "ADMIN")

#: Read-only operations: no mutation, therefore no actor check.
READ_OPS = frozenset(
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

#: Operations a ``STORE`` actor may invoke (when the store matches).
STORE_OPS = frozenset(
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

#: Store ops whose target store is carried directly in the request.
STORE_REQUEST_OPS = frozenset(
    {
        "submit_po",
        "reserve_fefo_po",
        "create_rma",
        "report_store_consumption",
    }
)

#: Store ops whose target store is the ``store_id`` of the referenced PO.
STORE_PO_OPS = frozenset({"cancel_po", "amend_po", "ingest_store_receipt"})

#: Operations a ``SUPPLIER`` actor may invoke (when the supplier matches).
SUPPLIER_OPS = frozenset(
    {
        "create_supplier_po",
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
        "vmi_replenish",
    }
)

#: Supplier ops whose target supplier is carried directly in the request.
SUPPLIER_REQUEST_OPS = frozenset({"create_supplier_po", "vmi_replenish"})

#: Supplier ops whose target supplier is the ``supplier_id`` of the SPO.
SUPPLIER_SPO_OPS = frozenset(
    {
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
    }
)

#: Operations a ``WMS`` actor may invoke.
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


def parse_actor(request):
    """Validate and normalize the optional ``actor`` field of ``request``."""
    raw = request.get("actor") if isinstance(request, dict) else None
    if raw is None:
        return dict(DEFAULT_ACTOR)
    if not isinstance(raw, dict):
        raise ApiError(VALIDATION_ERROR, "actor must be a dict (got {})".format(
            type(raw).__name__
        ))
    actor_type = raw.get("type")
    if not isinstance(actor_type, str) or actor_type not in ACTOR_TYPES:
        raise ApiError(
            VALIDATION_ERROR,
            "actor.type must be one of {}".format(list(ACTOR_TYPES)),
        )
    actor_id = raw.get("id")
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise ApiError(VALIDATION_ERROR, "actor.id must be a non-empty string")
    return {"type": actor_type, "id": actor_id}


def _forbidden(op, actor):
    return ApiError(
        FORBIDDEN,
        "actor {}:{} is not permitted to perform {}".format(
            actor["type"], actor["id"], op
        ),
    )


def _request_str(request, key):
    value = request.get(key)
    return check_non_empty_str(value, key)


class Authorizer:
    """Evaluates actor permissions against the system's live registries."""

    def __init__(self, replenishment, inbound):
        self._replenishment = replenishment
        self._inbound = inbound

    # ------------------------------------------------------------ entrypoint
    def authorize(self, op, request):
        """Raise :class:`ApiError` unless ``request``'s actor may run ``op``."""
        if op in READ_OPS:
            return
        actor = parse_actor(request)
        actor_type = actor["type"]
        if actor_type in PRIVILEGED_TYPES:
            return
        if actor_type == "STORE":
            if op not in STORE_OPS:
                raise _forbidden(op, actor)
            if actor["id"] != self._target_store_id(op, request):
                raise _forbidden(op, actor)
            return
        if actor_type == "SUPPLIER":
            if op not in SUPPLIER_OPS:
                raise _forbidden(op, actor)
            if actor["id"] != self._target_supplier_id(op, request):
                raise _forbidden(op, actor)
            return
        if actor_type == "WMS":
            if op not in WMS_OPS:
                raise _forbidden(op, actor)
            return
        raise _forbidden(op, actor)

    # -------------------------------------------------------- target lookup
    def _target_store_id(self, op, request):
        if op in STORE_REQUEST_OPS:
            return _request_str(request, "store_id")
        if op in STORE_PO_OPS:
            po_id = _request_str(request, "po_id")
            return self._replenishment.require_po(po_id)["store_id"]
        raise _forbidden(op, {"type": "STORE", "id": "?"})

    def _target_supplier_id(self, op, request):
        if op in SUPPLIER_REQUEST_OPS:
            return _request_str(request, "supplier_id")
        if op in SUPPLIER_SPO_OPS:
            spo_id = _request_str(request, "spo_id")
            return self._inbound.require_supplier_po(spo_id)["supplier_id"]
        raise _forbidden(op, {"type": "SUPPLIER", "id": "?"})


__all__ = [
    "ACTOR_TYPES",
    "Authorizer",
    "parse_actor",
    "READ_OPS",
    "STORE_OPS",
    "SUPPLIER_OPS",
    "WMS_OPS",
]
