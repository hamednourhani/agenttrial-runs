"""Ledger drift simulation, reconciliation detection with location freezes, and projection rebuilds."""

from __future__ import annotations

from typing import Any, Iterable

from .contract import DomainError
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData
from .validation import require_non_empty_text, require_strict_int

LOCATION_FROZEN = "LOCATION_FROZEN"
INVALID_ARGUMENT = "INVALID_ARGUMENT"


class FreezeRegistry:
    """Tracks SKU-location pairs whose materialized projection is under suspicion."""

    def __init__(self) -> None:
        self._frozen: set[tuple[str, str]] = set()

    def freeze(self, dc_id: str, sku_id: str) -> None:
        self._frozen.add((dc_id, sku_id))

    def release(self, dc_id: str, sku_id: str) -> None:
        self._frozen.discard((dc_id, sku_id))

    def is_frozen(self, dc_id: str, sku_id: str) -> bool:
        return (dc_id, sku_id) in self._frozen

    def require_unfrozen(self, dc_id: str, sku_ids: Iterable[str]) -> None:
        """Reject the whole request when any SKU is frozen at `dc_id`."""
        for sku_id in sku_ids:
            if self.is_frozen(dc_id, sku_id):
                raise DomainError(
                    LOCATION_FROZEN,
                    f"Location (DC '{dc_id}', SKU '{sku_id}') is frozen pending reconciliation.",
                )


class ReconciliationService:
    """Operations comparing the materialized projection against the append-only ledger."""

    def __init__(self, master: MasterData, ledger: StockLedger, freezes: FreezeRegistry) -> None:
        self._master = master
        self._ledger = ledger
        self._freezes = freezes

    def inject_balance_drift(self, request: dict[str, Any]) -> dict[str, Any]:
        bucket = require_non_empty_text(request, "bucket")
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        delta_each = require_strict_int(request, "delta_each")
        if delta_each == 0:
            raise DomainError(INVALID_ARGUMENT, "'delta_each' must be a non-zero integer.")
        materialized = self._ledger.adjust_materialized(bucket, sku_id, delta_each)
        return {"bucket": bucket, "sku_id": sku_id, "materialized_each": materialized}

    def reconcile_sku(self, request: dict[str, Any]) -> dict[str, Any]:
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_materialized = self._ledger.balance(available_bucket, sku_id)
        available_replayed = self._ledger.replayed_balance(available_bucket, sku_id)
        reserved_materialized = self._ledger.balance(reserved_bucket, sku_id)
        reserved_replayed = self._ledger.replayed_balance(reserved_bucket, sku_id)
        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        if drift_detected:
            self._freezes.freeze(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": self._freezes.is_frozen(dc_id, sku_id),
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def rebuild_projection(self, request: dict[str, Any]) -> dict[str, Any]:
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_each = self._ledger.overwrite_materialized(
            available_bucket, sku_id, self._ledger.replayed_balance(available_bucket, sku_id)
        )
        reserved_each = self._ledger.overwrite_materialized(
            reserved_bucket, sku_id, self._ledger.replayed_balance(reserved_bucket, sku_id)
        )
        self._freezes.release(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }
