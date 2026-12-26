"""Point-in-time (as-of) balance and movement-lineage audit queries.

Read-only: every query replays the append-only ledger's movements together with
their recorded business-time metadata (`occurred_at`, `cause_ref`), so nothing
here mutates state or the materialized projection.
"""

from __future__ import annotations

from typing import Any

from .contract import Handler, Request
from .dates import require_iso_date
from .ledger import Movement, StockLedger
from .master_data import MasterData
from .validation import require_text


class AuditService:
    """Audit views over recorded movements: metadata, as-of balances, lineage."""

    def __init__(self, *, ledger: StockLedger, master_data: MasterData) -> None:
        self._ledger = ledger
        self._master = master_data

    def get_movement_meta(self, *, movement_id: str) -> dict[str, Any]:
        """The movement's legacy fields plus its `occurred_at` and `cause_ref`."""
        return self._ledger.require_movement(movement_id).meta_dict()

    def get_balance_as_of(
        self, *, bucket: str, sku_id: str, as_of_date: str
    ) -> dict[str, Any]:
        """Business-time balance: replay movements dated on or before `as_of_date`."""
        sku = self._master.require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku.sku_id,
            "as_of_date": as_of_date,
            "quantity_each": self._ledger.replayed_balance(
                bucket, sku.sku_id, as_of_date=as_of_date
            ),
        }

    def trace_movement(self, *, movement_id: str) -> dict[str, Any]:
        """Movements sharing the target's `cause_ref.id`, up to and including it."""
        target = self._ledger.require_movement(movement_id)
        entity_id = target.cause_ref.id
        chain: list[dict[str, Any]] = []
        for movement in self._ledger.movements():
            if movement.cause_ref.id != entity_id:
                continue
            chain.append(_chain_entry(movement))
            if movement.movement_id == target.movement_id:
                break
        return {
            "movement_id": target.movement_id,
            "entity_id": entity_id,
            "chain": chain,
        }


def _chain_entry(movement: Movement) -> dict[str, Any]:
    """One movement as it appears in a lineage chain (its causing `op`, no cause id)."""
    return {
        "movement_id": movement.movement_id,
        "op": movement.cause_ref.op,
        "from_bucket": movement.from_bucket,
        "to_bucket": movement.to_bucket,
        "quantity_each": movement.quantity_each,
        "occurred_at": movement.occurred_at,
    }


# --- operation handlers ---------------------------------------------------


def _get_movement_meta(service: AuditService, request: Request) -> dict[str, Any]:
    return service.get_movement_meta(
        movement_id=require_text(request.get("movement_id"), "movement_id"),
    )


def _get_balance_as_of(service: AuditService, request: Request) -> dict[str, Any]:
    return service.get_balance_as_of(
        bucket=require_text(request.get("bucket"), "bucket"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        as_of_date=require_iso_date(request.get("as_of_date"), "as_of_date"),
    )


def _trace_movement(service: AuditService, request: Request) -> dict[str, Any]:
    return service.trace_movement(
        movement_id=require_text(request.get("movement_id"), "movement_id"),
    )


def handlers(service: AuditService) -> dict[str, Handler]:
    return {
        "get_movement_meta": lambda request: _get_movement_meta(service, request),
        "get_balance_as_of": lambda request: _get_balance_as_of(service, request),
        "trace_movement": lambda request: _trace_movement(service, request),
    }
