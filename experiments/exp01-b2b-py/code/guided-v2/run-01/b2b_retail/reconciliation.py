"""Ledger reconciliation: materialized-vs-replayed drift, SKU-location freezes, rebuild.

The append-only ledger is the source of truth. Reconciliation compares the
materialized balances of a DC's AVAILABLE and RESERVED buckets against the
totals replayed from the movement log; any divergence freezes the
``(dc_id, sku_id)`` pair until a projection rebuild restores the balances.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .errors import DomainError
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterDataCatalog
from .validation import require_non_empty_str

FREEZE_ERROR_CODE = "FROZEN"


@dataclass(frozen=True)
class SkuScope:
    """A validated, registered ``(dc_id, sku_id)`` pair."""

    dc_id: str
    sku_id: str


@dataclass(frozen=True)
class BucketComparison:
    """Materialized versus ledger-replayed EACH totals of one bucket."""

    materialized: int
    replayed: int

    @property
    def diverges(self) -> bool:
        """Return True when the materialized balance is out of sync with the log."""
        return self.materialized != self.replayed


@dataclass(frozen=True)
class ReconcileReport:
    """Outcome of reconciling one ``(dc_id, sku_id)`` pair."""

    scope: SkuScope
    available: BucketComparison
    reserved: BucketComparison
    frozen: bool

    @property
    def drift_detected(self) -> bool:
        """Return True when either DC bucket diverges from the ledger."""
        return self.available.diverges or self.reserved.diverges

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.scope.dc_id,
            "sku_id": self.scope.sku_id,
            "drift_detected": self.drift_detected,
            "frozen": self.frozen,
            "available_materialized": self.available.materialized,
            "available_replayed": self.available.replayed,
            "reserved_materialized": self.reserved.materialized,
            "reserved_replayed": self.reserved.replayed,
        }


@dataclass(frozen=True)
class RebuildReport:
    """Outcome of rebuilding one ``(dc_id, sku_id)`` pair from the ledger."""

    scope: SkuScope
    frozen: bool
    available_each: int
    reserved_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.scope.dc_id,
            "sku_id": self.scope.sku_id,
            "frozen": self.frozen,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
        }


class FreezeBook:
    """Per-instance registry of frozen ``(dc_id, sku_id)`` pairs.

    Freezing never touches balances; it only gates operations that would
    otherwise trade on the drifted projection (currently PO submission).
    """

    def __init__(self) -> None:
        self._frozen: set[tuple[str, str]] = set()

    def is_frozen(self, dc_id: str, sku_id: str) -> bool:
        return (dc_id, sku_id) in self._frozen

    def freeze(self, dc_id: str, sku_id: str) -> None:
        self._frozen.add((dc_id, sku_id))

    def unfreeze(self, dc_id: str, sku_id: str) -> None:
        self._frozen.discard((dc_id, sku_id))

    def assert_not_frozen(self, dc_id: str, sku_id: str) -> None:
        """Raise unless ``(dc_id, sku_id)`` is free to transact."""
        if self.is_frozen(dc_id, sku_id):
            raise DomainError(
                FREEZE_ERROR_CODE,
                f"DC '{dc_id}' / sku '{sku_id}' is frozen pending reconciliation.",
            )


class ReconciliationService:
    """Detects projection drift, freezes drifted pairs, and rebuilds projections."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        freezes: FreezeBook,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._freezes = freezes

    def parse_scope(self, request: dict[str, Any]) -> SkuScope:
        """Validate a request's ``dc_id``/``sku_id`` against the catalog."""
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        self._catalog.get_dc(dc_id)
        sku = self._catalog.get_sku(sku_id)
        return SkuScope(dc_id=dc_id, sku_id=sku.sku_id)

    def reconcile(self, scope: SkuScope) -> ReconcileReport:
        """Compare projections with the ledger and freeze the pair on any drift."""
        report = ReconcileReport(
            scope=scope,
            available=self._compare(dc_available_bucket(scope.dc_id), scope),
            reserved=self._compare(dc_reserved_bucket(scope.dc_id), scope),
            frozen=False,
        )
        if report.drift_detected:
            self._freezes.freeze(scope.dc_id, scope.sku_id)
        return replace(
            report, frozen=self._freezes.is_frozen(scope.dc_id, scope.sku_id)
        )

    def rebuild(self, scope: SkuScope) -> RebuildReport:
        """Restore both DC projections from the ledger and lift any freeze."""
        available_each = self._ledger.rebuild_materialized(
            dc_available_bucket(scope.dc_id), scope.sku_id
        )
        reserved_each = self._ledger.rebuild_materialized(
            dc_reserved_bucket(scope.dc_id), scope.sku_id
        )
        self._freezes.unfreeze(scope.dc_id, scope.sku_id)
        return RebuildReport(
            scope=scope,
            frozen=self._freezes.is_frozen(scope.dc_id, scope.sku_id),
            available_each=available_each,
            reserved_each=reserved_each,
        )

    def _compare(self, bucket: str, scope: SkuScope) -> BucketComparison:
        return BucketComparison(
            materialized=self._ledger.balance(bucket, scope.sku_id),
            replayed=self._ledger.replayed_balance(bucket, scope.sku_id),
        )
