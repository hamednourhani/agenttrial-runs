from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Sequence

from .contract import ERROR_FROZEN, DomainError, Handler, Request
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData
from .validation import require_non_zero_int, require_text


class FreezeRegistry:
    """Tracks `(dc_id, sku_id)` locations frozen because of detected balance drift."""

    def __init__(self) -> None:
        self._frozen: set[tuple[str, str]] = set()

    def freeze(self, dc_id: str, sku_id: str) -> None:
        self._frozen.add((dc_id, sku_id))

    def unfreeze(self, dc_id: str, sku_id: str) -> None:
        self._frozen.discard((dc_id, sku_id))

    def is_frozen(self, dc_id: str, sku_id: str) -> bool:
        return (dc_id, sku_id) in self._frozen

    def first_frozen(self, dc_id: str, sku_ids: Sequence[str]) -> str | None:
        """Return the first frozen SKU among `sku_ids` at `dc_id`, if any."""
        for sku_id in sku_ids:
            if (dc_id, sku_id) in self._frozen:
                return sku_id
        return None

    def require_unfrozen(self, dc_id: str, sku_ids: Sequence[str]) -> None:
        """Reject any operation touching a frozen `(dc_id, sku_id)` location."""
        frozen_sku = self.first_frozen(dc_id, sku_ids)
        if frozen_sku is not None:
            raise DomainError(
                ERROR_FROZEN,
                f"SKU '{frozen_sku}' is frozen at distribution center '{dc_id}'.",
            )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every frozen `(dc_id, sku_id)` location."""
        return {"frozen": copy.deepcopy(sorted(self._frozen))}

    def restore_state(self, snapshot: Any) -> None:
        """Replace the frozen set with a fresh copy of `snapshot`."""
        self._frozen = set(copy.deepcopy(snapshot["frozen"]))


@dataclass(frozen=True)
class LocationSnapshot:
    """Materialized versus replayed totals for one `(dc_id, sku_id)` location."""

    available_materialized: int
    available_replayed: int
    reserved_materialized: int
    reserved_replayed: int

    @property
    def drift_detected(self) -> bool:
        return (
            self.available_materialized != self.available_replayed
            or self.reserved_materialized != self.reserved_replayed
        )


class ReconciliationService:
    """Balance drift simulation, ledger reconciliation, and projection rebuilds."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes

    def inject_balance_drift(self, *, bucket: str, sku_id: str, delta_each: int) -> dict[str, Any]:
        sku = self._master.require_sku(sku_id)
        materialized = self._ledger.adjust_materialized(bucket, sku.sku_id, delta_each)
        return {"bucket": bucket, "sku_id": sku.sku_id, "materialized_each": materialized}

    def reconcile_sku(self, *, dc_id: str, sku_id: str) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        snapshot = self._snapshot(dc_id, sku.sku_id)
        if snapshot.drift_detected:
            self._freezes.freeze(dc_id, sku.sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "drift_detected": snapshot.drift_detected,
            "frozen": self._freezes.is_frozen(dc_id, sku.sku_id),
            "available_materialized": snapshot.available_materialized,
            "available_replayed": snapshot.available_replayed,
            "reserved_materialized": snapshot.reserved_materialized,
            "reserved_replayed": snapshot.reserved_replayed,
        }

    def rebuild_projection(self, *, dc_id: str, sku_id: str) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        available_each = self._ledger.restore_materialized(
            dc_available_bucket(dc_id), sku.sku_id
        )
        reserved_each = self._ledger.restore_materialized(
            dc_reserved_bucket(dc_id), sku.sku_id
        )
        self._freezes.unfreeze(dc_id, sku.sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }

    def _snapshot(self, dc_id: str, sku_id: str) -> LocationSnapshot:
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        return LocationSnapshot(
            available_materialized=self._ledger.balance(available_bucket, sku_id),
            available_replayed=self._ledger.replayed_balance(available_bucket, sku_id),
            reserved_materialized=self._ledger.balance(reserved_bucket, sku_id),
            reserved_replayed=self._ledger.replayed_balance(reserved_bucket, sku_id),
        )


# --- operation handlers ---------------------------------------------------


def _inject_balance_drift(service: ReconciliationService, request: Request) -> dict[str, Any]:
    return service.inject_balance_drift(
        bucket=require_text(request.get("bucket"), "bucket"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        delta_each=require_non_zero_int(request.get("delta_each"), "delta_each"),
    )


def _reconcile_sku(service: ReconciliationService, request: Request) -> dict[str, Any]:
    return service.reconcile_sku(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def _rebuild_projection(service: ReconciliationService, request: Request) -> dict[str, Any]:
    return service.rebuild_projection(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def handlers(service: ReconciliationService) -> dict[str, Handler]:
    return {
        "inject_balance_drift": lambda request: _inject_balance_drift(service, request),
        "reconcile_sku": lambda request: _reconcile_sku(service, request),
        "rebuild_projection": lambda request: _rebuild_projection(service, request),
    }
