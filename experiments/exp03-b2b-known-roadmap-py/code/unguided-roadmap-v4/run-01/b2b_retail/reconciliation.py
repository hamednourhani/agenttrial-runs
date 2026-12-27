"""Ledger reconciliation, balance drift injection and projection rebuilds."""

from .errors import DomainError
from .ledger import dc_available, dc_reserved
from .validation import require_int, require_str


class ReconciliationService:
    """Detects materialized-vs-replayed drift and freezes affected locations."""

    def __init__(self, master, ledger):
        self.master = master
        self.ledger = ledger
        # Set of (dc_id, sku_id) pairs currently frozen due to detected drift.
        self.frozen = set()

    # ------------------------------------------------------------------
    # freeze helpers used by other domain modules
    # ------------------------------------------------------------------
    def is_frozen(self, dc_id, sku_id):
        return (dc_id, sku_id) in self.frozen

    def freeze(self, dc_id, sku_id):
        self.frozen.add((dc_id, sku_id))

    def unfreeze(self, dc_id, sku_id):
        self.frozen.discard((dc_id, sku_id))

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def inject_balance_drift(self, request):
        bucket = require_str(request, "bucket")
        sku_id = require_str(request, "sku_id")
        self.master.get_sku(sku_id)
        delta_each = require_int(request, "delta_each")
        if delta_each == 0:
            raise DomainError(
                "VALIDATION_ERROR", "delta_each must be a non-zero integer"
            )
        materialized = self.ledger.balance(bucket, sku_id) + delta_each
        # Only the materialized projection changes; the ledger stays untouched.
        self.ledger.balances[(bucket, sku_id)] = materialized
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": materialized,
        }

    def reconcile_sku(self, request):
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        self.master.get_dc(dc_id)
        self.master.get_sku(sku_id)

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        available_materialized = self.ledger.balance(available_bucket, sku_id)
        reserved_materialized = self.ledger.balance(reserved_bucket, sku_id)
        available_replayed = self.ledger.replay_balance(available_bucket, sku_id)
        reserved_replayed = self.ledger.replay_balance(reserved_bucket, sku_id)

        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        if drift_detected:
            self.freeze(dc_id, sku_id)

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": self.is_frozen(dc_id, sku_id),
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def rebuild_projection(self, request):
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        self.master.get_dc(dc_id)
        self.master.get_sku(sku_id)

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        available_each = self.ledger.replay_balance(available_bucket, sku_id)
        reserved_each = self.ledger.replay_balance(reserved_bucket, sku_id)
        self.ledger.balances[(available_bucket, sku_id)] = available_each
        self.ledger.balances[(reserved_bucket, sku_id)] = reserved_each
        self.unfreeze(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }
