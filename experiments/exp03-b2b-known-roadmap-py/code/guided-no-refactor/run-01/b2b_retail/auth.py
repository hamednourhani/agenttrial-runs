"""Cross-cutting actor permission policy for every mutating operation.

Each mutating operation accepts an optional `"actor"` request field. Absent or `None`
defaults to `SYSTEM` (full backward compatibility). The actor is validated and
authorized before the owning handler runs, so a rejected call leaves zero ledger,
credit, or state side effects.

Permission table (single source of truth):

- `SYSTEM` / `ADMIN`: every mutating operation.
- `STORE`: `submit_po`, `reserve_fefo_po`, `cancel_po`, `amend_po`,
  `ingest_store_receipt`, `create_rma`, `report_store_consumption` — only when
  `actor.id` is the target `store_id` (or the target PO's `store_id`).
- `SUPPLIER`: `create_supplier_po`, `acknowledge_supplier_po`, `receive_supplier_goods`,
  `receive_cross_dock`, `vmi_replenish` — only when `actor.id` matches the request's or
  supplier PO's `supplier_id`.
- `WMS`: `ingest_wms_dispatch`, `ingest_store_receipt`, `stock_in`, `stock_out`,
  `receive_lot`, `quarantine_expired_lots`, `initiate_dc_transfer`,
  `complete_dc_transfer`.
- Anything else (including `ack_outbox`) is `ADMIN`/`SYSTEM` only (default deny).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .contract import DomainError, Handler
from .inbound import InboundService
from .purchase_orders import PurchaseOrderBook

ACTOR_STORE = "STORE"
ACTOR_SUPPLIER = "SUPPLIER"
ACTOR_WMS = "WMS"
ACTOR_ADMIN = "ADMIN"
ACTOR_SYSTEM = "SYSTEM"

ACTOR_TYPES: tuple[str, ...] = (
    ACTOR_STORE,
    ACTOR_SUPPLIER,
    ACTOR_WMS,
    ACTOR_ADMIN,
    ACTOR_SYSTEM,
)

INVALID_ACTOR = "INVALID_ACTOR"
UNAUTHORIZED = "UNAUTHORIZED"

# Read-only operations ignore the `actor` field entirely (no validation, no restriction).
READ_ONLY_OPS: frozenset[str] = frozenset(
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

# STORE operations whose target store comes from the request's own `store_id`.
STORE_REQUEST_OPS: frozenset[str] = frozenset(
    {"submit_po", "reserve_fefo_po", "create_rma", "report_store_consumption"}
)

# STORE operations whose target store is the `store_id` of the PO named by `po_id`.
STORE_PO_OPS: frozenset[str] = frozenset(
    {"cancel_po", "amend_po", "ingest_store_receipt"}
)

# SUPPLIER operations whose target supplier comes from the request's `supplier_id`.
SUPPLIER_REQUEST_OPS: frozenset[str] = frozenset({"create_supplier_po", "vmi_replenish"})

# SUPPLIER operations whose target supplier may also come from the referenced supplier PO.
SUPPLIER_PO_OPS: frozenset[str] = frozenset(
    {"acknowledge_supplier_po", "receive_supplier_goods", "receive_cross_dock"}
)

WMS_OPS: frozenset[str] = frozenset(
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


@dataclass(frozen=True)
class Actor:
    """A validated caller identity."""

    type: str
    id: str


def _text_or_none(value: Any) -> str | None:
    """Return `value` when it is a non-empty string, else None."""
    if isinstance(value, str) and value.strip():
        return value
    return None


def parse_actor(request: Mapping[str, Any]) -> Actor:
    """Validate the optional `actor` field; absent or None means `SYSTEM`."""
    raw = request.get("actor")
    if raw is None:
        return Actor(type=ACTOR_SYSTEM, id="")
    if not isinstance(raw, dict):
        raise DomainError(INVALID_ACTOR, "'actor' must be a dict.")
    actor_type = raw.get("type")
    if not isinstance(actor_type, str) or actor_type not in ACTOR_TYPES:
        raise DomainError(
            INVALID_ACTOR, f"'actor.type' must be one of {', '.join(ACTOR_TYPES)}."
        )
    actor_id = raw.get("id")
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise DomainError(INVALID_ACTOR, "'actor.id' must be a non-empty string.")
    return Actor(type=actor_type, id=actor_id)


class Authorizer:
    """Applies the actor permission policy ahead of every mutating handler."""

    def __init__(self, orders: PurchaseOrderBook, inbound: InboundService) -> None:
        self._orders = orders
        self._inbound = inbound

    def guard(self, op: str, handler: Handler) -> Handler:
        """Wrap `handler` so the actor is authorized before any mutation happens."""

        def guarded(request: dict[str, Any]) -> dict[str, Any]:
            self.enforce(op, request)
            return handler(request)

        return guarded

    def enforce(self, op: str, request: Mapping[str, Any]) -> None:
        """Reject the request unless its actor is permitted to perform `op`."""
        if op in READ_ONLY_OPS:
            return
        actor = parse_actor(request)
        if actor.type in (ACTOR_SYSTEM, ACTOR_ADMIN):
            return
        if actor.type == ACTOR_STORE:
            self._enforce_store(op, actor, request)
            return
        if actor.type == ACTOR_SUPPLIER:
            self._enforce_supplier(op, actor, request)
            return
        if op not in WMS_OPS:
            raise self._denied(op, actor)
        # WMS actors carry no target-scoping constraint.

    # --- per-type checks -------------------------------------------------

    def _enforce_store(self, op: str, actor: Actor, request: Mapping[str, Any]) -> None:
        if op not in STORE_REQUEST_OPS and op not in STORE_PO_OPS:
            raise self._denied(op, actor)
        if op in STORE_PO_OPS:
            target_store_id = self._store_of_po(request)
        else:
            target_store_id = _text_or_none(request.get("store_id"))
        if target_store_id is None or actor.id != target_store_id:
            raise self._denied(op, actor)

    def _enforce_supplier(self, op: str, actor: Actor, request: Mapping[str, Any]) -> None:
        if op not in SUPPLIER_REQUEST_OPS and op not in SUPPLIER_PO_OPS:
            raise self._denied(op, actor)
        candidates: list[str] = []
        request_supplier_id = _text_or_none(request.get("supplier_id"))
        if request_supplier_id is not None:
            candidates.append(request_supplier_id)
        if op in SUPPLIER_PO_OPS:
            spo_supplier_id = self._supplier_of_spo(request)
            if spo_supplier_id is not None:
                candidates.append(spo_supplier_id)
        if actor.id not in candidates:
            raise self._denied(op, actor)

    # --- read-only target resolution -------------------------------------

    def _store_of_po(self, request: Mapping[str, Any]) -> str | None:
        """The `store_id` of the PO named in the request (None when it cannot be resolved)."""
        po_id = _text_or_none(request.get("po_id"))
        if po_id is None or not self._orders.exists(po_id):
            return None
        return self._orders.get(po_id).store_id

    def _supplier_of_spo(self, request: Mapping[str, Any]) -> str | None:
        """The `supplier_id` of the supplier PO named in the request (None when unresolvable)."""
        spo_id = _text_or_none(request.get("spo_id"))
        if spo_id is None:
            return None
        try:
            order = self._inbound.require_supplier_po(spo_id)
        except DomainError:
            return None
        return order.supplier_id

    @staticmethod
    def _denied(op: str, actor: Actor) -> DomainError:
        return DomainError(
            UNAUTHORIZED,
            f"Actor '{actor.type}:{actor.id}' is not permitted to perform '{op}'.",
        )
