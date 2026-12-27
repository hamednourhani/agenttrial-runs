"""Ledger reconciliation operations: drift injection, detection, and rebuild.

Reconciliation compares the materialized projection against the replayed
append-only ledger. A divergence freezes the ``(dc_id, sku_id)`` pair so no
purchase order can reserve stock on a corrupted position until a rebuild.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.ledger import dc_available_bucket, dc_reserved_bucket
from b2b_retail.lookups import require_entity
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str, require_non_zero_int


@dataclass(frozen=True)
class BucketComparison:
    """Immutable materialized versus replayed facts for one bucket."""

    materialized: int
    replayed: int

    def diverges(self) -> bool:
        """Report whether the two balance views disagree.

        Args:
            None.

        Returns:
            bool: ``True`` when materialized and replayed balances differ.

        Raises:
            None.
        """
        return self.materialized != self.replayed


def inject_balance_drift(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Adjust only the materialized balance of one bucket and SKU.

    No ledger movement is appended, so the ledger replay stays untouched.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with bucket, sku_id, delta_each.

    Returns:
        dict[str, Any]: Bucket, SKU, and the new materialized balance.

    Raises:
        DomainError: If the bucket, SKU, or delta fails validation.
    """
    bucket = require_non_empty_str(request.get("bucket"), "bucket")
    sku = require_entity(state, request, "sku")
    delta_each = require_non_zero_int(request.get("delta_each"), "delta_each")
    materialized = state.projection.inject_drift(bucket, sku["sku_id"], delta_each)
    return {"bucket": bucket, "sku_id": sku["sku_id"], "materialized_each": materialized}


def reconcile_sku(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Compare materialized and replayed balances, freezing any divergence.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with dc_id and sku_id.

    Returns:
        dict[str, Any]: Drift flag, freeze flag, and both balance views.

    Raises:
        DomainError: If the DC or SKU identifier is unknown.
    """
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    dc_id, sku_id = dc["dc_id"], sku["sku_id"]
    available = _compare(state, dc_available_bucket(dc_id), sku_id)
    reserved = _compare(state, dc_reserved_bucket(dc_id), sku_id)
    drift_detected = available.diverges() or reserved.diverges()
    if drift_detected:
        state.freeze_pair(dc_id, sku_id)
    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "drift_detected": drift_detected,
        "frozen": state.is_frozen(dc_id, sku_id),
        "available_materialized": available.materialized,
        "available_replayed": available.replayed,
        "reserved_materialized": reserved.materialized,
        "reserved_replayed": reserved.replayed,
    }


def rebuild_projection(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Restore materialized balances from the ledger and lift any freeze.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with dc_id and sku_id.

    Returns:
        dict[str, Any]: Rebuilt available and reserved balances in EACH.

    Raises:
        DomainError: If the DC or SKU identifier is unknown.
    """
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    dc_id, sku_id = dc["dc_id"], sku["sku_id"]
    available_each = state.projection.rebuild(dc_available_bucket(dc_id), sku_id)
    reserved_each = state.projection.rebuild(dc_reserved_bucket(dc_id), sku_id)
    state.unfreeze_pair(dc_id, sku_id)
    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "frozen": False,
        "available_each": available_each,
        "reserved_each": reserved_each,
    }


def _compare(state: SystemState, bucket: str, sku_id: str) -> BucketComparison:
    """Capture the materialized and replayed balance of one bucket.

    Args:
        state (SystemState): Owning system state.
        bucket (str): Bucket name to compare.
        sku_id (str): SKU identifier to compare.

    Returns:
        BucketComparison: Immutable pair of materialized and replayed values.

    Raises:
        None.
    """
    return BucketComparison(
        materialized=state.projection.materialized(bucket, sku_id),
        replayed=state.projection.replayed(bucket, sku_id),
    )
