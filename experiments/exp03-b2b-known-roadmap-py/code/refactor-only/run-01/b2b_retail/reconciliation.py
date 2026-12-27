"""Ledger reconciliation, balance drift simulation and SKU-location freezes."""

from .constants import dc_available_bucket, dc_reserved_bucket
from .validation import DomainError, require_int_field, require_str_field


def _require_delta_each(request):
    """Read ``delta_each`` and reject zero (a drift must actually shift stock)."""
    delta_each = require_int_field(request, "delta_each")
    if delta_each == 0:
        raise DomainError("INVALID_RANGE", "delta_each must be non-zero")
    return delta_each


def require_unfrozen(freezes, dc_id, sku_id):
    """Reject an operation touching a frozen ``(dc_id, sku_id)`` location."""
    if freezes.is_frozen(dc_id, sku_id):
        raise DomainError(
            "FROZEN_LOCATION",
            f"sku '{sku_id}' is frozen at dc '{dc_id}' pending reconciliation",
        )


class FreezeRegistry:
    """Tracks ``(dc_id, sku_id)`` locations frozen pending reconciliation."""

    def __init__(self):
        self._frozen = set()

    def freeze(self, dc_id, sku_id):
        self._frozen.add((dc_id, sku_id))

    def unfreeze(self, dc_id, sku_id):
        self._frozen.discard((dc_id, sku_id))

    def is_frozen(self, dc_id, sku_id):
        return (dc_id, sku_id) in self._frozen

    def any_frozen(self, dc_id, sku_ids):
        return any(self.is_frozen(dc_id, sku_id) for sku_id in sku_ids)


class ReconciliationService:
    """Detects materialized-vs-ledger drift and rebuilds projections."""

    def __init__(self, master_data, ledger, freezes):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes

    def inject_balance_drift(self, request):
        bucket = require_str_field(request, "bucket")
        sku_id = require_str_field(request, "sku_id")
        delta_each = _require_delta_each(request)
        self._master.require_sku(sku_id)
        materialized = self._ledger.adjust_balance(bucket, sku_id, delta_each)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": materialized,
        }

    def reconcile_sku(self, request):
        dc_id, sku_id = self._parse_location(request)
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        available_materialized = self._ledger.get_balance(available_bucket, sku_id)
        reserved_materialized = self._ledger.get_balance(reserved_bucket, sku_id)
        available_replayed = self._ledger.replay_balance(available_bucket, sku_id)
        reserved_replayed = self._ledger.replay_balance(reserved_bucket, sku_id)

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

    def rebuild_projection(self, request):
        dc_id, sku_id = self._parse_location(request)
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        available_each = self._ledger.set_balance(
            available_bucket,
            sku_id,
            self._ledger.replay_balance(available_bucket, sku_id),
        )
        reserved_each = self._ledger.set_balance(
            reserved_bucket,
            sku_id,
            self._ledger.replay_balance(reserved_bucket, sku_id),
        )
        self._freezes.unfreeze(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }

    def _parse_location(self, request):
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)
        return dc_id, sku_id
