"""Append-only double-entry stock ledger."""

from .errors import DomainError
from .validation import require_positive_int, require_str, require_unit

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"


def dc_available(dc_id):
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved(dc_id):
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine(dc_id):
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock(dc_id):
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging(dc_id):
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand(store_id):
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit(supplier_id):
    return f"VENDOR_CREDIT:{supplier_id}"


class Ledger:
    """Immutable movement log with per-(bucket, sku) balances in EACH."""

    def __init__(self, master):
        self.master = master
        self.movements = []
        self.balances = {}
        self._movement_ids = set()
        self._seq = 0

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def has_movement(self, movement_id):
        return movement_id in self._movement_ids

    def next_movement_id(self, prefix):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._seq += 1
            candidate = f"{prefix}#{self._seq}"
            if candidate not in self._movement_ids:
                return candidate

    def balance(self, bucket, sku_id):
        return self.balances.get((bucket, sku_id), 0)

    def replay_balance(self, bucket, sku_id):
        """Recompute the balance for ``(bucket, sku_id)`` from the movement log."""
        total = 0
        for movement in self.movements:
            if movement["sku_id"] != sku_id:
                continue
            if movement["from_bucket"] == bucket:
                total -= movement["quantity_each"]
            if movement["to_bucket"] == bucket:
                total += movement["quantity_each"]
        return total

    def apply(self, movement_id, from_bucket, to_bucket, sku_id, quantity_each):
        """Append a movement and update balances. Internal callers validate first."""
        if movement_id in self._movement_ids:
            raise DomainError(
                "DUPLICATE", f"movement_id already exists: {movement_id}"
            )
        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self.movements.append(record)
        self._movement_ids.add(movement_id)
        self.balances[(from_bucket, sku_id)] = (
            self.balance(from_bucket, sku_id) - quantity_each
        )
        self.balances[(to_bucket, sku_id)] = (
            self.balance(to_bucket, sku_id) + quantity_each
        )
        return record

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def _validate_movement_request(self, request):
        movement_id = require_str(request, "movement_id")
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)
        if self.has_movement(movement_id):
            raise DomainError(
                "DUPLICATE", f"movement_id already exists: {movement_id}"
            )
        self.master.get_dc(dc_id)
        sku = self.master.get_sku(sku_id)
        quantity_each = self.master.to_each(sku, quantity, unit)
        return movement_id, dc_id, sku_id, quantity_each

    def stock_in(self, request):
        movement_id, dc_id, sku_id, quantity_each = self._validate_movement_request(
            request
        )
        from_bucket = EXTERNAL_VENDOR
        to_bucket = dc_available(dc_id)
        self.apply(movement_id, from_bucket, to_bucket, sku_id, quantity_each)
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def stock_out(self, request):
        movement_id, dc_id, sku_id, quantity_each = self._validate_movement_request(
            request
        )
        from_bucket = dc_available(dc_id)
        to_bucket = OUTBOUND_CONSUMED
        if self.balance(from_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {from_bucket} for {sku_id}",
            )
        self.apply(movement_id, from_bucket, to_bucket, sku_id, quantity_each)
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def get_balance(self, request):
        bucket = require_str(request, "bucket")
        sku_id = require_str(request, "sku_id")
        self.master.get_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self.balance(bucket, sku_id),
        }

    def export_ledger(self, request):
        return {"movements": [dict(m) for m in self.movements]}
