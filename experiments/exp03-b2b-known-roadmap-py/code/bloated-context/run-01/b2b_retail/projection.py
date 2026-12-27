"""Materialized balance projection layered on top of the append-only ledger.

The ledger replay is always the authoritative truth. The projection adds an
explicit per ``(bucket, sku_id)`` drift offset so a simulated divergence can be
detected by reconciliation and repaired by a rebuild without ever mutating
ledger history.
"""

from __future__ import annotations

from b2b_retail.ledger import Ledger


class BalanceProjection:
    """Holds drift offsets applied on top of replayed ledger balances."""

    def __init__(self, ledger: Ledger) -> None:
        """Bind the projection to the ledger it materializes.

        Args:
            ledger (Ledger): Append-only ledger used for replay totals.

        Returns:
            None.

        Raises:
            None.
        """
        self._ledger = ledger
        self._drift: dict[tuple[str, str], int] = {}

    def replayed(self, bucket: str, sku_id: str) -> int:
        """Return the balance replayed from ledger movements only.

        Args:
            bucket (str): Bucket name to inspect.
            sku_id (str): SKU identifier to inspect.

        Returns:
            int: Integral replayed balance for the bucket and SKU.

        Raises:
            None.
        """
        return self._ledger.balance(bucket, sku_id)

    def materialized(self, bucket: str, sku_id: str) -> int:
        """Return the materialized balance, drift included.

        Args:
            bucket (str): Bucket name to inspect.
            sku_id (str): SKU identifier to inspect.

        Returns:
            int: Integral materialized balance for the bucket and SKU.

        Raises:
            None.
        """
        return self.replayed(bucket, sku_id) + self._drift.get((bucket, sku_id), 0)

    def inject_drift(self, bucket: str, sku_id: str, delta_each: int) -> int:
        """Apply a drift delta to the materialized balance only.

        Args:
            bucket (str): Bucket whose materialized balance drifts.
            sku_id (str): SKU whose materialized balance drifts.
            delta_each (int): Integral, non-zero delta in EACH.

        Returns:
            int: Materialized balance after the drift was applied.

        Raises:
            None.
        """
        key = (bucket, sku_id)
        self._drift[key] = self._drift.get(key, 0) + delta_each
        return self.materialized(bucket, sku_id)

    def rebuild(self, bucket: str, sku_id: str) -> int:
        """Discard drift so the materialized balance equals the ledger replay.

        Args:
            bucket (str): Bucket whose projection is rebuilt.
            sku_id (str): SKU whose projection is rebuilt.

        Returns:
            int: Rebuilt materialized balance, equal to the replayed balance.

        Raises:
            None.
        """
        self._drift.pop((bucket, sku_id), None)
        return self.materialized(bucket, sku_id)
