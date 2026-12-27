"""Append-only double-entry stock ledger (all quantities strictly in Each)."""

from .errors import DomainError


class Ledger:
    """Immutable movement history plus derived per-(bucket, sku) balances."""

    def __init__(self):
        self._movements = []
        self._movement_ids = set()
        self._balances = {}

    def has_movement(self, movement_id):
        return movement_id in self._movement_ids

    def unique_movement_id(self, base):
        """Return *base* if unused, otherwise a deterministic unique variant."""
        if base not in self._movement_ids:
            return base
        suffix = 1
        while f"{base}#{suffix}" in self._movement_ids:
            suffix += 1
        return f"{base}#{suffix}"

    def balance(self, bucket, sku_id):
        return self._balances.get((bucket, sku_id), 0)

    def apply(self, movement_id, from_bucket, to_bucket, sku_id, quantity_each):
        """Append one movement and update derived balances atomically."""
        if self.has_movement(movement_id):
            raise DomainError("DUPLICATE_ID", f"movement_id already exists: {movement_id}")
        movement = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self._movements.append(movement)
        self._movement_ids.add(movement_id)
        self._adjust(from_bucket, sku_id, -quantity_each)
        self._adjust(to_bucket, sku_id, quantity_each)
        return dict(movement)

    def adjust_materialized(self, bucket, sku_id, delta):
        """Simulate drift: change the materialized balance only (no movement)."""
        self._adjust(bucket, sku_id, delta)
        return self.balance(bucket, sku_id)

    def set_materialized(self, bucket, sku_id, quantity_each):
        """Overwrite the materialized balance from an authoritative replay."""
        self._balances[(bucket, sku_id)] = quantity_each
        return quantity_each

    def replayed_balance(self, bucket, sku_id):
        """Balance derived purely from the append-only movement history."""
        total = 0
        for movement in self._movements:
            if movement["sku_id"] != sku_id:
                continue
            quantity_each = movement["quantity_each"]
            if movement["to_bucket"] == bucket:
                total += quantity_each
            if movement["from_bucket"] == bucket:
                total -= quantity_each
        return total

    def export(self):
        return [dict(movement) for movement in self._movements]

    def _adjust(self, bucket, sku_id, delta):
        key = (bucket, sku_id)
        self._balances[key] = self._balances.get(key, 0) + delta
