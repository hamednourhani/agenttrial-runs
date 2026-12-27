"""Append-only double-entry stock ledger.

Every movement is immutable once appended; balances are always derived from
the full movement history (kept in an index for fast lookup).  All quantities
are integral EACH values (``type(v) is int``).
"""

from copy import deepcopy

from .constants import EXTERNAL_VENDOR, OUTBOUND_CONSUMED, dc_available_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    VALIDATION_ERROR,
)
from .master_data import units_to_each
from .validation import require_non_empty_str, require_strict_int, require_unit


class StockLedger:
    """Pure append-only movement log with derived per-(bucket, sku) balances."""

    def __init__(self):
        self._movements = []
        self._movement_ids = set()
        self._balances = {}
        self._replayed = {}

    # --------------------------------------------------------------- reads
    def has_movement(self, movement_id):
        return movement_id in self._movement_ids

    def balance(self, bucket, sku_id):
        return self._balances.get((bucket, sku_id), 0)

    def replayed_balance(self, bucket, sku_id):
        """Balance derived purely from the append-only movement history."""
        return self._replayed.get((bucket, sku_id), 0)

    # ------------------------------------------------- materialized (drift)
    def adjust_materialized(self, bucket, sku_id, delta):
        """Shift materialized balance without appending any movement (drift)."""
        new_value = self.balance(bucket, sku_id) + delta
        self._balances[(bucket, sku_id)] = new_value
        return new_value

    def set_materialized(self, bucket, sku_id, value):
        """Overwrite materialized balance (used by projection rebuilds)."""
        self._balances[(bucket, sku_id)] = value
        return value

    def unique_movement_id(self, base):
        if base not in self._movement_ids:
            return base
        suffix = 1
        while "{}-{}".format(base, suffix) in self._movement_ids:
            suffix += 1
        return "{}-{}".format(base, suffix)

    def export_movements(self):
        return deepcopy(self._movements)

    # -------------------------------------------------------------- writes
    def record(self, movement_id, from_bucket, to_bucket, sku_id, quantity_each):
        """Append one immutable movement, enforcing ledger invariants."""
        if not isinstance(movement_id, str) or not movement_id.strip():
            raise ApiError(VALIDATION_ERROR, "movement_id must be a non-empty string")
        if movement_id in self._movement_ids:
            raise ApiError(DUPLICATE_ID, "movement already exists: {}".format(movement_id))
        if type(quantity_each) is not int or quantity_each <= 0:
            raise ApiError(VALIDATION_ERROR, "quantity_each must be a positive integer")
        # EXTERNAL_VENDOR is the infinite source; every other bucket must have
        # enough on hand so that no balance can ever go negative.
        if from_bucket != EXTERNAL_VENDOR:
            available = self.balance(from_bucket, sku_id)
            if available < quantity_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient stock in {} for sku {} (have {}, need {})".format(
                        from_bucket, sku_id, available, quantity_each
                    ),
                )
        movement = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self._movements.append(movement)
        self._movement_ids.add(movement_id)
        self._balances[(from_bucket, sku_id)] = self.balance(from_bucket, sku_id) - quantity_each
        self._balances[(to_bucket, sku_id)] = self.balance(to_bucket, sku_id) + quantity_each
        self._replayed[(from_bucket, sku_id)] = (
            self.replayed_balance(from_bucket, sku_id) - quantity_each
        )
        self._replayed[(to_bucket, sku_id)] = (
            self.replayed_balance(to_bucket, sku_id) + quantity_each
        )
        return deepcopy(movement)


class LedgerService:
    """Request-level ledger operations bound to master data."""

    def __init__(self, master):
        self._master = master
        self._ledger = StockLedger()

    # ------------------------------------------------ internal ledger access
    def record(self, movement_id, from_bucket, to_bucket, sku_id, quantity_each):
        return self._ledger.record(movement_id, from_bucket, to_bucket, sku_id, quantity_each)

    def balance(self, bucket, sku_id):
        return self._ledger.balance(bucket, sku_id)

    def replayed_balance(self, bucket, sku_id):
        return self._ledger.replayed_balance(bucket, sku_id)

    def adjust_materialized(self, bucket, sku_id, delta):
        return self._ledger.adjust_materialized(bucket, sku_id, delta)

    def set_materialized(self, bucket, sku_id, value):
        return self._ledger.set_materialized(bucket, sku_id, value)

    def has_movement(self, movement_id):
        return self._ledger.has_movement(movement_id)

    def unique_movement_id(self, base):
        return self._ledger.unique_movement_id(base)

    # ---------------------------------------------------------- operations
    def _prepare_move(self, request):
        movement_id = require_non_empty_str(request, "movement_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        unit = require_unit(request, "unit")
        quantity = require_strict_int(request, "quantity", minimum=1)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        quantity_each = units_to_each(sku, quantity, unit)
        if self.has_movement(movement_id):
            raise ApiError(DUPLICATE_ID, "movement already exists: {}".format(movement_id))
        return movement_id, dc_id, sku_id, quantity_each

    def stock_in(self, request):
        movement_id, dc_id, sku_id, quantity_each = self._prepare_move(request)
        to_bucket = dc_available_bucket(dc_id)
        self.record(movement_id, EXTERNAL_VENDOR, to_bucket, sku_id, quantity_each)
        return {
            "movement_id": movement_id,
            "from_bucket": EXTERNAL_VENDOR,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def stock_out(self, request):
        movement_id, dc_id, sku_id, quantity_each = self._prepare_move(request)
        from_bucket = dc_available_bucket(dc_id)
        # record() enforces the non-negative balance invariant atomically.
        self.record(movement_id, from_bucket, OUTBOUND_CONSUMED, sku_id, quantity_each)
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": OUTBOUND_CONSUMED,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def get_balance(self, request):
        bucket = require_non_empty_str(request, "bucket")
        sku_id = require_non_empty_str(request, "sku_id")
        self._master.require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self.balance(bucket, sku_id),
        }

    def export_ledger(self, request):
        return {"movements": self._ledger.export_movements()}
