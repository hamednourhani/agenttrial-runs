"""Ledger reconciliation: drift injection, divergence detection and rebuilds."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from b2b_retail.master_data import MasterData


class FreezeRegistry:
    """Owns the frozen `(dc_id, sku_id)` locations; one instance per system."""

    def __init__(self) -> None:
        self._frozen: set[tuple[str, str]] = set()

    def is_frozen(self, dc_id: str, sku_id: str) -> bool:
        """Report whether the location is currently blocked from trading."""
        return (dc_id, sku_id) in self._frozen

    def freeze(self, dc_id: str, sku_id: str) -> None:
        """Block further trading of `(dc_id, sku_id)` until it is rebuilt."""
        self._frozen.add((dc_id, sku_id))

    def unfreeze(self, dc_id: str, sku_id: str) -> None:
        """Lift the freeze on `(dc_id, sku_id)`; a no-op when it is not frozen."""
        self._frozen.discard((dc_id, sku_id))


@dataclass(frozen=True)
class DriftInjection:
    """A shape-validated `inject_balance_drift` request, before business rules."""

    bucket: str
    sku_id: str
    delta_each: int


@dataclass(frozen=True)
class BalanceDrift:
    """The materialized balance of one bucket after drift was injected into it."""

    bucket: str
    sku_id: str
    materialized_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket,
            "sku_id": self.sku_id,
            "materialized_each": self.materialized_each,
        }


@dataclass(frozen=True)
class BucketComparison:
    """Materialized versus ledger-replayed balances for one DC bucket of a SKU."""

    materialized_each: int
    replayed_each: int

    @property
    def diverges(self) -> bool:
        """Report whether the projection disagrees with the ledger replay."""
        return self.materialized_each != self.replayed_each


@dataclass(frozen=True)
class ReconciliationReport:
    """The immutable outcome of reconciling one SKU at one DC."""

    dc_id: str
    sku_id: str
    drift_detected: bool
    frozen: bool
    available: BucketComparison
    reserved: BucketComparison

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "drift_detected": self.drift_detected,
            "frozen": self.frozen,
            "available_materialized": self.available.materialized_each,
            "available_replayed": self.available.replayed_each,
            "reserved_materialized": self.reserved.materialized_each,
            "reserved_replayed": self.reserved.replayed_each,
        }


@dataclass(frozen=True)
class ProjectionRebuild:
    """The immutable outcome of rebuilding one SKU's DC projection from the ledger."""

    dc_id: str
    sku_id: str
    frozen: bool
    available_each: int
    reserved_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "frozen": self.frozen,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
        }


class ReconciliationService:
    """Simulates balance drift, detects it against the ledger and rebuilds projections."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._freezes = freezes

    def inject_drift(self, injection: DriftInjection) -> BalanceDrift:
        """Adjust one materialized balance only, leaving the ledger untouched."""
        self._master_data.require_sku(injection.sku_id)
        materialized_each = self._ledger.inject_drift(
            injection.bucket, injection.sku_id, injection.delta_each
        )
        return BalanceDrift(
            bucket=injection.bucket,
            sku_id=injection.sku_id,
            materialized_each=materialized_each,
        )

    def reconcile(self, dc_id: str, sku_id: str) -> ReconciliationReport:
        """Compare both DC buckets against the ledger and freeze on any divergence."""
        self._require_location(dc_id, sku_id)
        available = self._compare(dc_available_bucket(dc_id), sku_id)
        reserved = self._compare(dc_reserved_bucket(dc_id), sku_id)
        drift_detected = available.diverges or reserved.diverges
        if drift_detected:
            self._freezes.freeze(dc_id, sku_id)
        return ReconciliationReport(
            dc_id=dc_id,
            sku_id=sku_id,
            drift_detected=drift_detected,
            frozen=self._freezes.is_frozen(dc_id, sku_id),
            available=available,
            reserved=reserved,
        )

    def rebuild(self, dc_id: str, sku_id: str) -> ProjectionRebuild:
        """Restore both DC buckets from the ledger and lift any freeze."""
        self._require_location(dc_id, sku_id)
        available_each = self._ledger.rebuild_balance(
            dc_available_bucket(dc_id), sku_id
        )
        reserved_each = self._ledger.rebuild_balance(dc_reserved_bucket(dc_id), sku_id)
        self._freezes.unfreeze(dc_id, sku_id)
        return ProjectionRebuild(
            dc_id=dc_id,
            sku_id=sku_id,
            frozen=self._freezes.is_frozen(dc_id, sku_id),
            available_each=available_each,
            reserved_each=reserved_each,
        )

    def _require_location(self, dc_id: str, sku_id: str) -> None:
        """Fail unless both the distribution centre and the SKU are registered."""
        self._master_data.require_dc(dc_id)
        self._master_data.require_sku(sku_id)

    def _compare(self, bucket: str, sku_id: str) -> BucketComparison:
        """Compare one bucket's materialized balance with its ledger replay."""
        return BucketComparison(
            materialized_each=self._ledger.balance(bucket, sku_id),
            replayed_each=self._ledger.replayed_balance(bucket, sku_id),
        )
