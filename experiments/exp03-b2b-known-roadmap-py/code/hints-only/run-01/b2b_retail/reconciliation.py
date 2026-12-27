"""Ledger reconciliation, balance drift handling and projection rebuilds.

Materialized balances may drift away from the append-only ledger (for example
through operational bugs simulated via ``inject_balance_drift``).  Reconciling
a (dc, sku) pair compares both views; a divergence freezes the pair so that no
further PO reservations can touch it until the projection is rebuilt from the
ledger.
"""

from .constants import dc_available_bucket, dc_reserved_bucket
from .errors import ApiError, VALIDATION_ERROR
from .validation import require_non_empty_str, require_strict_int


class FreezeRegistry:
    """Tracks frozen ``(dc_id, sku_id)`` pairs (one instance per system)."""

    def __init__(self):
        self._frozen = set()

    def freeze(self, dc_id, sku_id):
        self._frozen.add((dc_id, sku_id))

    def unfreeze(self, dc_id, sku_id):
        self._frozen.discard((dc_id, sku_id))

    def is_frozen(self, dc_id, sku_id):
        return (dc_id, sku_id) in self._frozen

    def any_frozen(self, dc_id, sku_ids):
        return any((dc_id, sku_id) in self._frozen for sku_id in sku_ids)


class ReconciliationEngine:
    def __init__(self, master, ledger, freeze_registry):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry

    # ------------------------------------------------------------ operations
    def inject_balance_drift(self, request):
        bucket = require_non_empty_str(request, "bucket")
        sku_id = require_non_empty_str(request, "sku_id")
        delta_each = require_strict_int(request, "delta_each")
        if delta_each == 0:
            raise ApiError(VALIDATION_ERROR, "delta_each must be non-zero")
        self._master.require_sku(sku_id)
        materialized = self._ledger.adjust_materialized(bucket, sku_id, delta_each)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": materialized,
        }

    def reconcile_sku(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        self._master.require_dc(dc_id)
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
            self._freeze.freeze(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": self._freeze.is_frozen(dc_id, sku_id),
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def rebuild_projection(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_each = self._ledger.replayed_balance(available_bucket, sku_id)
        reserved_each = self._ledger.replayed_balance(reserved_bucket, sku_id)
        self._ledger.set_materialized(available_bucket, sku_id, available_each)
        self._ledger.set_materialized(reserved_bucket, sku_id, reserved_each)
        self._freeze.unfreeze(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }
