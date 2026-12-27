"""Actor resolution and per-operation authorization policy.

Every mutating operation accepts an optional ``actor`` field. A missing or
``None`` actor behaves as ``SYSTEM`` (full backward compatibility), while a
malformed actor or unknown actor type is rejected before any handler runs. This
module owns the single permission table mapping each operation to the actor
types allowed to call it and to the principal a scoped actor must match, so
authorization always happens before any state, credit, or ledger mutation.

Module Attributes:
    ACTOR_TYPES (tuple[str, ...]): Accepted actor type names.
    PERMISSION_RULES (dict[str, OpPermission]): Allowed actor types and scope
        of every mutating operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from b2b_retail.lookups import require_po, require_supplier_po
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str

ACTOR_TYPES = ("STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM")

_SYSTEM = "SYSTEM"
_ADMIN = "ADMIN"
_STORE = "STORE"
_SUPPLIER = "SUPPLIER"
_WMS = "WMS"

_INVALID_ACTOR = "INVALID_ACTOR"
_PERMISSION_DENIED = "PERMISSION_DENIED"

_ADMIN_ONLY_OPS = (
    "register_supplier", "register_dc", "register_store", "register_sku",
    "register_vendor_pack", "set_sku_order_rules", "set_store_dc_affinity",
    "allocate_fair_share", "release_allocation", "inject_balance_drift",
    "reconcile_sku", "rebuild_projection", "dispose_rma", "set_clock",
    "advance_clock", "set_vmi_config", "record_store_discrepancy_receipt",
    "set_supplier_credit", "ack_outbox",
)
_STORE_SCOPED_OPS = (
    "submit_po", "reserve_fefo_po", "cancel_po", "amend_po", "create_rma",
    "report_store_consumption",
)
_SUPPLIER_SCOPED_OPS = (
    "create_supplier_po", "acknowledge_supplier_po", "receive_supplier_goods",
    "receive_cross_dock", "vmi_replenish",
)
_WMS_ALLOWED_OPS = (
    "ingest_wms_dispatch", "stock_in", "stock_out", "receive_lot",
    "quarantine_expired_lots", "initiate_dc_transfer", "complete_dc_transfer",
)
_PO_TARGET_OPS = frozenset({"cancel_po", "amend_po", "ingest_store_receipt"})
_SPO_TARGET_OPS = frozenset(
    {"acknowledge_supplier_po", "receive_supplier_goods", "receive_cross_dock"}
)
_READ_ONLY_OPS = frozenset(
    {
        "convert_uom", "get_entity", "get_balance", "export_ledger", "get_po",
        "get_clock", "get_transfer", "get_atp", "get_cross_dock_atp",
        "get_supplier_credit", "get_outbox", "get_settlement",
    }
)


@dataclass(frozen=True)
class OpPermission:
    """Actor types allowed to call one operation plus its scoped role.

    Attributes:
        allowed_types (frozenset[str]): Actor types permitted on the operation.
        scoped_role (str | None): Actor type whose ``id`` must match the target
            principal, or ``None`` when no scoping applies.
    """

    allowed_types: frozenset[str]
    scoped_role: str | None = None


_ADMIN_ONLY = OpPermission(frozenset({_SYSTEM, _ADMIN}))
_STORE_SCOPED = OpPermission(frozenset({_SYSTEM, _ADMIN, _STORE}), _STORE)
_STORE_OR_WMS = OpPermission(frozenset({_SYSTEM, _ADMIN, _STORE, _WMS}), _STORE)
_SUPPLIER_SCOPED = OpPermission(frozenset({_SYSTEM, _ADMIN, _SUPPLIER}), _SUPPLIER)
_WMS_ALLOWED = OpPermission(frozenset({_SYSTEM, _ADMIN, _WMS}))

PERMISSION_RULES: dict[str, OpPermission] = {
    **{op: _ADMIN_ONLY for op in _ADMIN_ONLY_OPS},
    **{op: _STORE_SCOPED for op in _STORE_SCOPED_OPS},
    "ingest_store_receipt": _STORE_OR_WMS,
    **{op: _SUPPLIER_SCOPED for op in _SUPPLIER_SCOPED_OPS},
    **{op: _WMS_ALLOWED for op in _WMS_ALLOWED_OPS},
}


@dataclass(frozen=True)
class Actor:
    """Resolved acting principal of one request."""

    type: str
    id: str


def resolve_actor(request: dict[str, Any]) -> Actor:
    """Resolve and validate the optional ``actor`` field of a request.

    Args:
        request (dict[str, Any]): Raw request that may carry ``actor``.

    Returns:
        Actor: Validated actor; a missing or ``None`` actor is ``SYSTEM``.

    Raises:
        DomainError: If ``actor`` is not a dict, its ``type`` is unknown, or
            its ``id`` is not a non-empty string.
    """
    raw_actor = request.get("actor")
    if raw_actor is None:
        return Actor(_SYSTEM, _SYSTEM)
    if not isinstance(raw_actor, dict):
        raise DomainError(_INVALID_ACTOR, "actor must be an object with type and id.")
    actor_type = raw_actor.get("type")
    if not isinstance(actor_type, str) or actor_type not in ACTOR_TYPES:
        raise DomainError(
            _INVALID_ACTOR,
            f"actor.type must be one of: {', '.join(ACTOR_TYPES)}.",
        )
    actor_id = raw_actor.get("id")
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise DomainError(_INVALID_ACTOR, "actor.id must be a non-empty string.")
    return Actor(actor_type, actor_id)


def authorize(state: SystemState, op: str, request: dict[str, Any]) -> None:
    """Reject a request whose actor may not perform the operation.

    Args:
        state (SystemState): Owning system state for scoped target lookups.
        op (str): Operation name being dispatched.
        request (dict[str, Any]): Raw request carrying the optional actor.

    Returns:
        None.

    Raises:
        DomainError: If the actor is malformed, its type may not perform the
            operation, or a scoped actor targets another principal.
    """
    actor = resolve_actor(request)
    if op in _READ_ONLY_OPS:
        return
    rule = PERMISSION_RULES.get(op)
    if rule is None:
        raise DomainError(_PERMISSION_DENIED, f"Operation {op} is not permitted.")
    if actor.type not in rule.allowed_types:
        raise DomainError(
            _PERMISSION_DENIED,
            f"Actor type {actor.type} may not perform {op}.",
        )
    _require_scope(state, op, request, actor, rule)


def guard(
    state: SystemState,
    op: str,
    handler: Callable[[dict[str, Any]], dict[str, Any]],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Wrap one operation handler with its authorization check.

    Args:
        state (SystemState): Owning system state for scoped target lookups.
        op (str): Operation name the handler is registered under.
        handler (Callable[[dict[str, Any]], dict[str, Any]]): Business handler.

    Returns:
        Callable[[dict[str, Any]], dict[str, Any]]: Handler that authorizes
        before delegating, so a rejected actor causes zero side effects.

    Raises:
        None.
    """
    def guarded(request: dict[str, Any]) -> dict[str, Any]:
        authorize(state, op, request)
        return handler(request)

    return guarded


def _require_scope(
    state: SystemState,
    op: str,
    request: dict[str, Any],
    actor: Actor,
    rule: OpPermission,
) -> None:
    """Reject a scoped actor that is not acting for the target principal.

    Args:
        state (SystemState): Owning system state for scoped target lookups.
        op (str): Operation name being dispatched.
        request (dict[str, Any]): Raw request holding the target identifiers.
        actor (Actor): Validated actor of the request.
        rule (OpPermission): Permission rule of the operation.

    Returns:
        None.

    Raises:
        DomainError: If the actor identifier differs from the target.
    """
    if rule.scoped_role is None or actor.type != rule.scoped_role:
        return
    target = _target_id(state, op, request, rule.scoped_role)
    if target != actor.id:
        raise DomainError(
            _PERMISSION_DENIED,
            f"Actor {actor.id} may not act for {rule.scoped_role.lower()} {target}.",
        )


def _target_id(
    state: SystemState,
    op: str,
    request: dict[str, Any],
    role: str,
) -> str:
    """Resolve the principal a scoped actor must match.

    Args:
        state (SystemState): Owning system state for stored record lookups.
        op (str): Operation name being dispatched.
        request (dict[str, Any]): Raw request holding identifier fields.
        role (str): Scoped role, either ``STORE`` or ``SUPPLIER``.

    Returns:
        str: Target store or supplier identifier.

    Raises:
        DomainError: If the identifier is invalid or the referenced record does
            not exist.
    """
    if role == _STORE:
        if op in _PO_TARGET_OPS:
            po_id = require_non_empty_str(request.get("po_id"), "po_id")
            return require_po(state, po_id)["store_id"]
        return require_non_empty_str(request.get("store_id"), "store_id")
    if op in _SPO_TARGET_OPS:
        return require_supplier_po(state, request)["supplier_id"]
    return require_non_empty_str(request.get("supplier_id"), "supplier_id")
