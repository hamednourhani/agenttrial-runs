"""Cross-cutting actor permissions for every mutating operation.

`OPERATION_RULES` is the single source of truth for who may invoke what;
`Authorizer.guard` wraps each registered handler so the check always runs
before the handler can touch any state, credit, or ledger balance.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .contract import (
    ERROR_FORBIDDEN,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .validation import require_text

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
# Actor types permitted on every mutating operation.
PRIVILEGED_ACTOR_TYPES: tuple[str, ...] = (ACTOR_TYPE_ADMIN, ACTOR_TYPE_SYSTEM)

# How an operation resolves the id that a scoped actor must own.
TARGET_REQUEST_STORE = "request_store_id"
TARGET_REQUEST_SUPPLIER = "request_supplier_id"
TARGET_PO_STORE = "po_store_id"
TARGET_SPO_SUPPLIER = "spo_supplier_id"

# Operations that mutate nothing, so they are open to every caller.
PUBLIC_OPS: frozenset[str] = frozenset(
    {
        "convert_uom",
        "get_entity",
        "get_balance",
        "export_ledger",
        "get_po",
        "get_po_pricing",
        "get_transfer",
        "get_atp",
        "get_cross_dock_atp",
        "get_clock",
        "get_supplier_credit",
        "get_outbox",
        "get_settlement",
        "get_movement_meta",
        "get_balance_as_of",
        "trace_movement",
        "get_region_summary",
        "get_allocation_policy",
        "get_substitutable_atp",
        "get_lot_trace",
        "get_bin_balance",
        "get_dc_bins_summary",
        "query_pos",
        "query_movements",
        "inventory_summary",
        "get_system_stats",
        "export_ledger_paged",
        "get_state_digest",
    }
)


@dataclass(frozen=True)
class Actor:
    """The caller acting on a request."""

    type: str
    id: str

    @property
    def is_privileged(self) -> bool:
        """`ADMIN` and `SYSTEM` may invoke every mutating operation."""
        return self.type in PRIVILEGED_ACTOR_TYPES


# The actor used when a request omits `actor` (or sends `None`).
SYSTEM_ACTOR = Actor(type=ACTOR_TYPE_SYSTEM, id=ACTOR_TYPE_SYSTEM)


def parse_actor(request: Request) -> Actor:
    """Read the optional `actor` field; a missing or `None` value defaults to SYSTEM."""
    raw = request.get("actor")
    if raw is None:
        return SYSTEM_ACTOR
    if type(raw) is not dict:
        raise DomainError(
            ERROR_VALIDATION, "'actor' must be a dict with 'type' and 'id'."
        )
    actor_type = raw.get("type")
    if type(actor_type) is not str or actor_type not in ACTOR_TYPES:
        raise DomainError(
            ERROR_VALIDATION, f"'actor.type' must be one of {list(ACTOR_TYPES)}."
        )
    try:
        actor_id = require_text(raw.get("id"), "actor.id")
    except DomainError as exc:
        raise DomainError(ERROR_VALIDATION, exc.message) from exc
    return Actor(type=actor_type, id=actor_id)


@dataclass(frozen=True)
class Match:
    """A non-privileged actor type that must own the operation's resolved target id."""

    actor_type: str
    target: str


@dataclass(frozen=True)
class OperationRule:
    """Who may invoke one mutating operation.

    `ADMIN` and `SYSTEM` are always permitted; every other actor type must be
    listed in `actor_types`, and must additionally own the resolved target id
    when `match` names that actor type.
    """

    actor_types: tuple[str, ...] = ()
    match: Match | None = None


_ADMIN_ONLY = OperationRule()
_STORE_BY_REQUEST = OperationRule(
    (ACTOR_TYPE_STORE,), Match(ACTOR_TYPE_STORE, TARGET_REQUEST_STORE)
)
_STORE_BY_PO = OperationRule(
    (ACTOR_TYPE_STORE,), Match(ACTOR_TYPE_STORE, TARGET_PO_STORE)
)
_SUPPLIER_BY_REQUEST = OperationRule(
    (ACTOR_TYPE_SUPPLIER,), Match(ACTOR_TYPE_SUPPLIER, TARGET_REQUEST_SUPPLIER)
)
_SUPPLIER_BY_SPO = OperationRule(
    (ACTOR_TYPE_SUPPLIER,), Match(ACTOR_TYPE_SUPPLIER, TARGET_SPO_SUPPLIER)
)
_WMS_ONLY = OperationRule((ACTOR_TYPE_WMS,))
_WMS_OR_STORE_BY_PO = OperationRule(
    (ACTOR_TYPE_WMS, ACTOR_TYPE_STORE), Match(ACTOR_TYPE_STORE, TARGET_PO_STORE)
)

OPERATION_RULES: Mapping[str, OperationRule] = MappingProxyType(
    {
        # --- ADMIN / SYSTEM only -----------------------------------------
        "register_supplier": _ADMIN_ONLY,
        "register_dc": _ADMIN_ONLY,
        "register_store": _ADMIN_ONLY,
        "register_sku": _ADMIN_ONLY,
        "register_vendor_pack": _ADMIN_ONLY,
        "register_bin": _ADMIN_ONLY,
        "set_sku_order_rules": _ADMIN_ONLY,
        "set_supplier_credit": _ADMIN_ONLY,
        "set_store_dc_affinity": _ADMIN_ONLY,
        "set_store_region": _ADMIN_ONLY,
        "set_store_currency": _ADMIN_ONLY,
        "set_fx_rate": _ADMIN_ONLY,
        "register_price_list": _ADMIN_ONLY,
        "set_vmi_config": _ADMIN_ONLY,
        "set_replenishment_policy": _ADMIN_ONLY,
        "set_supplier_lead_time": _ADMIN_ONLY,
        "run_replenishment": _ADMIN_ONLY,
        "set_allocation_policy": _ADMIN_ONLY,
        "set_clock": _ADMIN_ONLY,
        "advance_clock": _ADMIN_ONLY,
        "inject_balance_drift": _ADMIN_ONLY,
        "reconcile_sku": _ADMIN_ONLY,
        "rebuild_projection": _ADMIN_ONLY,
        "allocate_fair_share": _ADMIN_ONLY,
        "release_allocation": _ADMIN_ONLY,
        "dispose_rma": _ADMIN_ONLY,
        "record_store_discrepancy_receipt": _ADMIN_ONLY,
        "ack_outbox": _ADMIN_ONLY,
        "submit_batch": _ADMIN_ONLY,
        "discontinue_sku": _ADMIN_ONLY,
        "set_substitution": _ADMIN_ONLY,
        "recall_lot": _ADMIN_ONLY,
        "create_checkpoint": _ADMIN_ONLY,
        "restore_checkpoint": _ADMIN_ONLY,
        # --- STORE, scoped to its own store --------------------------------
        "submit_po": _STORE_BY_REQUEST,
        "reserve_fefo_po": _STORE_BY_REQUEST,
        "place_order": _STORE_BY_REQUEST,
        "create_rma": _STORE_BY_REQUEST,
        "report_store_consumption": _STORE_BY_REQUEST,
        "cancel_po": _STORE_BY_PO,
        "amend_po": _STORE_BY_PO,
        "ingest_store_receipt": _WMS_OR_STORE_BY_PO,
        # --- WMS ------------------------------------------------------------
        "ingest_wms_dispatch": _WMS_ONLY,
        "stock_in": _WMS_ONLY,
        "stock_out": _WMS_ONLY,
        "receive_lot": _WMS_ONLY,
        "quarantine_expired_lots": _WMS_ONLY,
        "submit_cycle_count": _WMS_ONLY,
        "initiate_dc_transfer": _WMS_ONLY,
        "complete_dc_transfer": _WMS_ONLY,
        "initiate_region_transfer": _WMS_ONLY,
        "complete_region_transfer": _WMS_ONLY,
        "put_away": _WMS_ONLY,
        # --- SUPPLIER, scoped to its own supplier id -----------------------
        "create_supplier_po": _SUPPLIER_BY_REQUEST,
        "vmi_replenish": _SUPPLIER_BY_REQUEST,
        "acknowledge_supplier_po": _SUPPLIER_BY_SPO,
        "receive_supplier_goods": _SUPPLIER_BY_SPO,
        "receive_cross_dock": _SUPPLIER_BY_SPO,
    }
)


class Authorizer:
    """Single enforcement point for actor permissions on mutating operations."""

    def __init__(
        self,
        *,
        po_store_id: Callable[[str], str],
        spo_supplier_id: Callable[[str], str],
    ) -> None:
        self._targets: Mapping[str, Callable[[Request], str]] = MappingProxyType(
            {
                TARGET_REQUEST_STORE: lambda request: require_text(
                    request.get("store_id"), "store_id"
                ),
                TARGET_REQUEST_SUPPLIER: lambda request: require_text(
                    request.get("supplier_id"), "supplier_id"
                ),
                TARGET_PO_STORE: lambda request: po_store_id(
                    require_text(request.get("po_id"), "po_id")
                ),
                TARGET_SPO_SUPPLIER: lambda request: spo_supplier_id(
                    require_text(request.get("spo_id"), "spo_id")
                ),
            }
        )

    def guard(self, op: str, handler: Handler) -> Handler:
        """Wrap `handler` with `op`'s permission rule; read-only ops pass through."""
        if op in PUBLIC_OPS:
            return handler
        rule = OPERATION_RULES[op]

        def guarded(request: Request) -> dict[str, Any]:
            self._require_permitted(op, rule, parse_actor(request), request)
            return handler(request)

        return guarded

    def _require_permitted(
        self, op: str, rule: OperationRule, actor: Actor, request: Request
    ) -> None:
        if actor.is_privileged:
            return
        if actor.type not in rule.actor_types:
            raise DomainError(
                ERROR_FORBIDDEN,
                f"Actor type '{actor.type}' is not permitted to perform '{op}'.",
            )
        if rule.match is None or actor.type != rule.match.actor_type:
            return
        target_id = self._targets[rule.match.target](request)
        if actor.id != target_id:
            raise DomainError(
                ERROR_FORBIDDEN,
                f"Actor '{actor.id}' is not permitted to perform '{op}' "
                f"on target '{target_id}'.",
            )
