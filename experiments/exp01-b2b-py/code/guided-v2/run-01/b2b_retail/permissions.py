"""Actor identities and the single per-operation authorization rule.

Every mutating operation carries an optional ``actor`` of the form
``{"type": "STORE" | "SUPPLIER" | "WMS" | "ADMIN" | "SYSTEM", "id": str}``.
An absent or ``None`` actor defaults to ``SYSTEM``, which (like ``ADMIN``) may
perform every mutating operation. ``STORE`` and ``SUPPLIER`` actors are scoped:
they may only act on the store / supplier they identify, so each such operation
declares how its target id is resolved from the request or from the stored
order it names. This module owns that policy table and the single check that
runs before any handler mutates state, credit or the ledger.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .errors import DomainError
from .purchase_orders import PurchaseOrderBook
from .supplier_receiving import SupplierPoBook
from .validation import require_non_empty_str, require_non_empty_text

ACTOR_STORE = "STORE"
ACTOR_SUPPLIER = "SUPPLIER"
ACTOR_WMS = "WMS"
ACTOR_ADMIN = "ADMIN"
ACTOR_SYSTEM = "SYSTEM"

#: Every actor type a request may name.
ACTOR_TYPES: tuple[str, ...] = (
    ACTOR_STORE,
    ACTOR_SUPPLIER,
    ACTOR_WMS,
    ACTOR_ADMIN,
    ACTOR_SYSTEM,
)

#: Actor types permitted to perform every mutating operation.
PRIVILEGED_ACTOR_TYPES: frozenset[str] = frozenset({ACTOR_ADMIN, ACTOR_SYSTEM})

#: Actor types that may only act on the store / supplier they identify.
SCOPED_ACTOR_TYPES: frozenset[str] = frozenset({ACTOR_STORE, ACTOR_SUPPLIER})

#: Resolves the id a ``STORE`` / ``SUPPLIER`` actor must carry for one request.
TargetResolver = Callable[[dict[str, Any]], str]


@dataclass(frozen=True)
class Actor:
    """Who is performing an operation; an omitted actor defaults to ``SYSTEM``."""

    type: str
    id: str


#: The actor of a request that did not provide one (full backward compatibility).
SYSTEM_ACTOR = Actor(type=ACTOR_SYSTEM, id=ACTOR_SYSTEM)


def parse_actor(request: dict[str, Any]) -> Actor:
    """Return the request's actor, defaulting an absent or ``None`` actor to ``SYSTEM``."""
    raw = request.get("actor")
    if raw is None:
        return SYSTEM_ACTOR
    if type(raw) is not dict:
        raise DomainError("VALIDATION", "'actor' must be an object.")
    actor_type = raw.get("type")
    if type(actor_type) is not str or actor_type not in ACTOR_TYPES:
        raise DomainError(
            "VALIDATION", f"'actor.type' must be one of {list(ACTOR_TYPES)}."
        )
    actor_id = require_non_empty_text(raw.get("id"), "actor.id")
    return Actor(type=actor_type, id=actor_id)


@dataclass(frozen=True)
class OperationPolicy:
    """Which actor types may perform one mutating operation, and on what target.

    ``allowed`` holds the non-privileged actor types (``SYSTEM`` and ``ADMIN``
    are always allowed). A ``STORE`` actor must carry the id returned by
    ``store_target`` (the request's store or the target PO's store); a
    ``SUPPLIER`` actor the id returned by ``supplier_target``.
    """

    allowed: frozenset[str] = frozenset()
    store_target: TargetResolver | None = None
    supplier_target: TargetResolver | None = None


# -- target resolvers ----------------------------------------------------


def _request_store_target(request: dict[str, Any]) -> str:
    """Return the ``store_id`` named by the request itself."""
    return require_non_empty_str(request, "store_id")


def _request_supplier_target(request: dict[str, Any]) -> str:
    """Return the ``supplier_id`` named by the request itself."""
    return require_non_empty_str(request, "supplier_id")


def _po_store_target(orders: PurchaseOrderBook) -> TargetResolver:
    """Return the targeting rule of an operation addressing a stored store PO."""

    def resolve(request: dict[str, Any]) -> str:
        return orders.get(require_non_empty_str(request, "po_id")).store_id

    return resolve


def _spo_supplier_target(supplier_orders: SupplierPoBook) -> TargetResolver:
    """Return the targeting rule of an operation addressing a stored supplier PO."""

    def resolve(request: dict[str, Any]) -> str:
        return supplier_orders.get(require_non_empty_str(request, "spo_id")).supplier_id

    return resolve


# -- the policy table ----------------------------------------------------

#: Mutating operations only ``ADMIN`` and ``SYSTEM`` may perform.
_ADMIN_ONLY_OPS: tuple[str, ...] = (
    "set_clock",
    "advance_clock",
    "register_supplier",
    "register_dc",
    "register_store",
    "register_sku",
    "register_vendor_pack",
    "register_bin",
    "set_store_dc_affinity",
    "set_store_region",
    "set_store_currency",
    "set_fx_rate",
    "register_price_list",
    "set_sku_order_rules",
    "discontinue_sku",
    "set_substitution",
    "set_vmi_config",
    "set_replenishment_policy",
    "set_supplier_lead_time",
    "run_replenishment",
    "set_allocation_policy",
    "set_supplier_credit",
    "inject_balance_drift",
    "reconcile_sku",
    "rebuild_projection",
    "allocate_fair_share",
    "release_allocation",
    "recall_lot",
    "dispose_rma",
    "record_store_discrepancy_receipt",
    "ack_outbox",
    "submit_batch",
    "create_checkpoint",
    "restore_checkpoint",
)

#: Mutating operations ``WMS`` may perform (unscoped: any WMS id qualifies).
_WMS_ONLY_OPS: tuple[str, ...] = (
    "stock_in",
    "stock_out",
    "ingest_wms_dispatch",
    "receive_lot",
    "put_away",
    "quarantine_expired_lots",
    "initiate_dc_transfer",
    "complete_dc_transfer",
    "initiate_region_transfer",
    "complete_region_transfer",
    "submit_cycle_count",
)

#: Store-scoped operations whose target store comes from the request itself.
_STORE_BY_REQUEST_OPS: tuple[str, ...] = (
    "submit_po",
    "reserve_fefo_po",
    "place_order",
    "create_rma",
    "report_store_consumption",
)

#: Store-scoped operations whose target store is the stored PO's store.
_STORE_BY_PO_OPS: tuple[str, ...] = ("cancel_po", "amend_po")

#: Supplier-scoped operations whose target supplier comes from the request.
_SUPPLIER_BY_REQUEST_OPS: tuple[str, ...] = ("create_supplier_po", "vmi_replenish")

#: Supplier-scoped operations whose target supplier is the stored SPO's supplier.
_SUPPLIER_BY_SPO_OPS: tuple[str, ...] = (
    "acknowledge_supplier_po",
    "receive_supplier_goods",
    "receive_cross_dock",
)


def build_policies(
    orders: PurchaseOrderBook, supplier_orders: SupplierPoBook
) -> dict[str, OperationPolicy]:
    """Return the authorization policy of every mutating operation.

    Read-only operations are intentionally absent: they neither mutate state
    nor accept an actor.
    """
    admin_only = OperationPolicy()
    wms_only = OperationPolicy(allowed=frozenset({ACTOR_WMS}))
    store_by_request = OperationPolicy(
        allowed=frozenset({ACTOR_STORE}), store_target=_request_store_target
    )
    store_by_po = OperationPolicy(
        allowed=frozenset({ACTOR_STORE}), store_target=_po_store_target(orders)
    )
    wms_or_store_by_po = OperationPolicy(
        allowed=frozenset({ACTOR_WMS, ACTOR_STORE}),
        store_target=_po_store_target(orders),
    )
    supplier_by_request = OperationPolicy(
        allowed=frozenset({ACTOR_SUPPLIER}),
        supplier_target=_request_supplier_target,
    )
    supplier_by_spo = OperationPolicy(
        allowed=frozenset({ACTOR_SUPPLIER}),
        supplier_target=_spo_supplier_target(supplier_orders),
    )
    policies: dict[str, OperationPolicy] = {}
    for op in _ADMIN_ONLY_OPS:
        policies[op] = admin_only
    for op in _WMS_ONLY_OPS:
        policies[op] = wms_only
    for op in _STORE_BY_REQUEST_OPS:
        policies[op] = store_by_request
    for op in _STORE_BY_PO_OPS:
        policies[op] = store_by_po
    for op in _SUPPLIER_BY_REQUEST_OPS:
        policies[op] = supplier_by_request
    for op in _SUPPLIER_BY_SPO_OPS:
        policies[op] = supplier_by_spo
    policies["ingest_store_receipt"] = wms_or_store_by_po
    return policies


class Authorizer:
    """Applies the policy of the requested operation before any handler runs."""

    def __init__(self, policies: Mapping[str, OperationPolicy]) -> None:
        self._policies: dict[str, OperationPolicy] = dict(policies)

    def authorize(self, op: str, request: dict[str, Any]) -> None:
        """Reject ``request`` unless its actor may perform ``op``.

        Operations without a policy are read-only and pass untouched.
        """
        policy = self._policies.get(op)
        if policy is None:
            return
        actor = parse_actor(request)
        if actor.type in PRIVILEGED_ACTOR_TYPES:
            return
        if actor.type not in policy.allowed:
            raise DomainError(
                "FORBIDDEN",
                f"Actor type '{actor.type}' may not perform '{op}'.",
            )
        if actor.type not in SCOPED_ACTOR_TYPES:
            return
        resolver = self._scope_resolver(policy, actor.type)
        if resolver is None:
            raise DomainError(
                "FORBIDDEN",
                f"Actor type '{actor.type}' may not perform '{op}'.",
            )
        target = resolver(request)
        if actor.id != target:
            raise DomainError(
                "FORBIDDEN",
                f"Actor '{actor.id}' may not perform '{op}' for '{target}'.",
            )

    @staticmethod
    def _scope_resolver(
        policy: OperationPolicy, actor_type: str
    ) -> TargetResolver | None:
        """Return the resolver of the id a scoped actor must carry."""
        if actor_type == ACTOR_STORE:
            return policy.store_target
        return policy.supplier_target
