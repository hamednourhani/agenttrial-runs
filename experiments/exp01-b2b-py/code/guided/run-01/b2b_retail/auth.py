"""Cross-cutting actor authorization for every mutating operation.

Every mutating operation accepts an optional `actor` (`{"type", "id"}`). An
omitted or `None` actor is the `SYSTEM` actor, so existing callers keep full
access. `OP_POLICIES` is the single source of truth for who may run which
operation: `ADMIN` and `SYSTEM` may run everything, while `STORE`, `SUPPLIER`
and `WMS` actors are admitted only by the operations listed for them — and a
scoped actor must additionally match the store or supplier the request targets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from b2b_retail.errors import invalid_request, unauthorized
from b2b_retail.facade import Handler
from b2b_retail.inbound import SupplierPoBook
from b2b_retail.replenishment import PurchaseOrderBook
from b2b_retail.validation import require_choice, require_field, require_text

ACTOR_TYPE_STORE = "STORE"
ACTOR_TYPE_SUPPLIER = "SUPPLIER"
ACTOR_TYPE_WMS = "WMS"
ACTOR_TYPE_ADMIN = "ADMIN"
ACTOR_TYPE_SYSTEM = "SYSTEM"

ACTOR_TYPES: tuple[str, ...] = (
    ACTOR_TYPE_STORE,
    ACTOR_TYPE_SUPPLIER,
    ACTOR_TYPE_WMS,
    ACTOR_TYPE_ADMIN,
    ACTOR_TYPE_SYSTEM,
)

# Actor types that may run every mutating operation, without an identity match.
UNRESTRICTED_TYPES: frozenset[str] = frozenset(
    {ACTOR_TYPE_ADMIN, ACTOR_TYPE_SYSTEM}
)

# Where the identity a scoped actor has to match is read from.
SCOPE_STORE_REQUEST = "store_request"
SCOPE_PO_STORE = "po_store"
SCOPE_SUPPLIER_REQUEST = "supplier_request"
SCOPE_SPO_SUPPLIER = "spo_supplier"


@dataclass(frozen=True)
class Actor:
    """The actor making a request, once its shape has been validated."""

    type: str
    id: str


# The actor an omitted/`None` `actor` field stands for: full system access.
SYSTEM_ACTOR = Actor(type=ACTOR_TYPE_SYSTEM, id=ACTOR_TYPE_SYSTEM)


@dataclass(frozen=True)
class OpPolicy:
    """Who may run one mutating operation and which identity it must match.

    `allowed_types` are the non-unrestricted actor types the operation admits;
    any type outside it is rejected. `scoped_types` are the admitted types that
    must additionally carry the identity named by `scope`, so an unscoped type
    such as `WMS` is admitted without an identity match.
    """

    allowed_types: frozenset[str]
    scoped_types: frozenset[str] = frozenset()
    scope: str | None = None


# `register_*`, allocation, reconciliation, clock, RMA disposal and VMI config
# are administrative: no store, supplier or warehouse actor may run them.
ADMIN_ONLY = OpPolicy(allowed_types=frozenset())

# Warehouse operations carry no store or supplier identity to match.
WMS_ONLY = OpPolicy(allowed_types=frozenset({ACTOR_TYPE_WMS}))

STORE_SCOPED_REQUEST = OpPolicy(
    allowed_types=frozenset({ACTOR_TYPE_STORE}),
    scoped_types=frozenset({ACTOR_TYPE_STORE}),
    scope=SCOPE_STORE_REQUEST,
)
STORE_SCOPED_PO = OpPolicy(
    allowed_types=frozenset({ACTOR_TYPE_STORE}),
    scoped_types=frozenset({ACTOR_TYPE_STORE}),
    scope=SCOPE_PO_STORE,
)
STORE_ON_OWN_PO = OpPolicy(
    allowed_types=frozenset({ACTOR_TYPE_WMS, ACTOR_TYPE_STORE}),
    scoped_types=frozenset({ACTOR_TYPE_STORE}),
    scope=SCOPE_PO_STORE,
)
SUPPLIER_SCOPED_REQUEST = OpPolicy(
    allowed_types=frozenset({ACTOR_TYPE_SUPPLIER}),
    scoped_types=frozenset({ACTOR_TYPE_SUPPLIER}),
    scope=SCOPE_SUPPLIER_REQUEST,
)
SUPPLIER_SCOPED_SPO = OpPolicy(
    allowed_types=frozenset({ACTOR_TYPE_SUPPLIER}),
    scoped_types=frozenset({ACTOR_TYPE_SUPPLIER}),
    scope=SCOPE_SPO_SUPPLIER,
)

# Every mutating operation appears exactly once; an op absent from this table is
# a read and is never authorized.
OP_POLICIES: dict[str, OpPolicy] = {
    "register_supplier": ADMIN_ONLY,
    "register_dc": ADMIN_ONLY,
    "register_store": ADMIN_ONLY,
    "register_sku": ADMIN_ONLY,
    "register_vendor_pack": ADMIN_ONLY,
    "register_bin": ADMIN_ONLY,
    "set_store_dc_affinity": ADMIN_ONLY,
    "set_store_region": ADMIN_ONLY,
    "set_sku_order_rules": ADMIN_ONLY,
    "set_allocation_policy": ADMIN_ONLY,
    "set_clock": ADMIN_ONLY,
    "advance_clock": ADMIN_ONLY,
    "inject_balance_drift": ADMIN_ONLY,
    "reconcile_sku": ADMIN_ONLY,
    "rebuild_projection": ADMIN_ONLY,
    "allocate_fair_share": ADMIN_ONLY,
    "release_allocation": ADMIN_ONLY,
    "record_store_discrepancy_receipt": ADMIN_ONLY,
    "dispose_rma": ADMIN_ONLY,
    "set_vmi_config": ADMIN_ONLY,
    "set_replenishment_policy": ADMIN_ONLY,
    "set_supplier_lead_time": ADMIN_ONLY,
    "run_replenishment": ADMIN_ONLY,
    "set_supplier_credit": ADMIN_ONLY,
    "set_store_currency": ADMIN_ONLY,
    "set_fx_rate": ADMIN_ONLY,
    "register_price_list": ADMIN_ONLY,
    "ack_outbox": ADMIN_ONLY,
    "submit_batch": ADMIN_ONLY,
    "discontinue_sku": ADMIN_ONLY,
    "set_substitution": ADMIN_ONLY,
    "recall_lot": ADMIN_ONLY,
    "create_checkpoint": ADMIN_ONLY,
    "restore_checkpoint": ADMIN_ONLY,
    "stock_in": WMS_ONLY,
    "put_away": WMS_ONLY,
    "stock_out": WMS_ONLY,
    "initiate_dc_transfer": WMS_ONLY,
    "complete_dc_transfer": WMS_ONLY,
    "initiate_region_transfer": WMS_ONLY,
    "complete_region_transfer": WMS_ONLY,
    "receive_lot": WMS_ONLY,
    "quarantine_expired_lots": WMS_ONLY,
    "submit_cycle_count": WMS_ONLY,
    "ingest_wms_dispatch": WMS_ONLY,
    "submit_po": STORE_SCOPED_REQUEST,
    "place_order": STORE_SCOPED_REQUEST,
    "reserve_fefo_po": STORE_SCOPED_REQUEST,
    "create_rma": STORE_SCOPED_REQUEST,
    "report_store_consumption": STORE_SCOPED_REQUEST,
    "cancel_po": STORE_SCOPED_PO,
    "amend_po": STORE_SCOPED_PO,
    "ingest_store_receipt": STORE_ON_OWN_PO,
    "create_supplier_po": SUPPLIER_SCOPED_REQUEST,
    "vmi_replenish": SUPPLIER_SCOPED_REQUEST,
    "acknowledge_supplier_po": SUPPLIER_SCOPED_SPO,
    "receive_supplier_goods": SUPPLIER_SCOPED_SPO,
    "receive_cross_dock": SUPPLIER_SCOPED_SPO,
}


def parse_actor(request: dict[str, Any]) -> Actor:
    """Validate the optional `actor` field; an omitted or `None` one is SYSTEM."""
    raw = request.get("actor")
    if raw is None:
        return SYSTEM_ACTOR
    if not isinstance(raw, dict):
        raise invalid_request("actor must be a dict with 'type' and 'id'.")
    return Actor(
        type=require_choice(require_field(raw, "type"), "actor.type", ACTOR_TYPES),
        id=require_text(require_field(raw, "id"), "actor.id"),
    )


class Authorizer:
    """Enforces `OP_POLICIES` against the actor of every mutating request.

    Identity scopes are resolved through the books that own the records a request
    targets, so a store or supplier actor is matched against the authoritative
    store of a PO or supplier of a supplier PO rather than against a copy.
    """

    def __init__(
        self, *, orders: PurchaseOrderBook, supplier_orders: SupplierPoBook
    ) -> None:
        self._scope_resolvers: dict[str, Callable[[dict[str, Any]], str]] = {
            SCOPE_STORE_REQUEST: lambda request: _request_text(request, "store_id"),
            SCOPE_PO_STORE: lambda request: orders.require(
                _request_text(request, "po_id")
            ).store_id,
            SCOPE_SUPPLIER_REQUEST: lambda request: _request_text(
                request, "supplier_id"
            ),
            SCOPE_SPO_SUPPLIER: lambda request: supplier_orders.require(
                _request_text(request, "spo_id")
            ).supplier_id,
        }

    def guard_all(self, handlers: dict[str, Handler]) -> dict[str, Handler]:
        """Wrap every registered handler; read operations pass straight through."""
        unregistered = sorted(set(OP_POLICIES) - set(handlers))
        if unregistered:
            raise ValueError(
                f"Actor policies name unregistered ops: {', '.join(unregistered)}."
            )
        return {
            op: self.guard(op, handler) for op, handler in handlers.items()
        }

    def guard(self, op: str, handler: Handler) -> Handler:
        """Return `handler` behind this op's actor check (reads are returned as is)."""
        policy = OP_POLICIES.get(op)
        if policy is None:
            return handler

        def guarded(request: dict[str, Any]) -> dict[str, Any]:
            self.require(op, request, policy)
            return handler(request)

        return guarded

    def require(self, op: str, request: dict[str, Any], policy: OpPolicy) -> None:
        """Fail unless the request's actor may run `op`, before any mutation."""
        actor = parse_actor(request)
        if actor.type in UNRESTRICTED_TYPES:
            return
        if actor.type not in policy.allowed_types:
            raise unauthorized(actor.type, actor.id, op)
        if actor.type not in policy.scoped_types:
            return
        target_id = (
            None if policy.scope is None else self._target_id(policy.scope, request)
        )
        if target_id != actor.id:
            raise unauthorized(actor.type, actor.id, op)

    def _target_id(self, scope: str, request: dict[str, Any]) -> str:
        """Resolve the identity a scoped actor has to match."""
        return self._scope_resolvers[scope](request)


def _request_text(request: dict[str, Any], key: str) -> str:
    """Read the non-empty text field a request scope matches against."""
    return require_text(require_field(request, key), key)
