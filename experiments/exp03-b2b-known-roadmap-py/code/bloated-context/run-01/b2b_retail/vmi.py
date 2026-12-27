"""Vendor-managed inventory configuration, consumption, and cap math.

Holds the per-``(supplier_id, store_id, sku_id)`` VMI configuration and the
daily store consumption reports used to cap replenishment. The trailing
consumption window and the replenishment cap formula live here so the
replenishment operation only orchestrates validation and mutation.

Module Attributes:
    WINDOW_DAYS (int): Length of the trailing consumption window in days.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

WINDOW_DAYS = 7


@dataclass(frozen=True)
class VmiConfig:
    """Immutable VMI configuration of one supplier, store, and SKU triple.

    Attributes:
        supplier_id (str): Supplier owning the replenishment plan.
        store_id (str): Store whose consumption caps the replenishment.
        sku_id (str): SKU being replenished.
        dc_id (str): Distribution center the replenishment reserves from.
        cover_days (int): Days of trailing consumption to cover.
        unit_price (int): Integral unit price charged to the store.
    """

    supplier_id: str
    store_id: str
    sku_id: str
    dc_id: str
    cover_days: int
    unit_price: int

    def to_dict(self) -> dict[str, Any]:
        """Render the configuration as the public payload dictionary.

        Args:
            None.

        Returns:
            dict[str, Any]: Configuration fields in API order.

        Raises:
            None.
        """
        return {
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "dc_id": self.dc_id,
            "cover_days": self.cover_days,
            "unit_price": self.unit_price,
        }


def window_start(as_of_date: str, days: int = WINDOW_DAYS) -> str:
    """Compute the first day of an inclusive trailing window.

    Args:
        as_of_date (str): Validated ``YYYY-MM-DD`` last day of the window.
        days (int): Integral number of days the window spans.

    Returns:
        str: ``YYYY-MM-DD`` first day of the inclusive window.

    Raises:
        None.
    """
    start = date.fromisoformat(as_of_date) - timedelta(days=days - 1)
    return start.isoformat()


def max_replenish_each(trailing_each: int, cover_days: int) -> int:
    """Compute the replenishment cap of a trailing consumption total.

    Args:
        trailing_each (int): Trailing seven-day consumed quantity in EACH.
        cover_days (int): Days of consumption the replenishment must cover.

    Returns:
        int: ``(trailing_each * cover_days) // 7``.

    Raises:
        None.
    """
    return (trailing_each * cover_days) // WINDOW_DAYS


class VmiRepository:
    """Per-system VMI configurations and daily store consumption totals."""

    def __init__(self) -> None:
        """Create an empty configuration and consumption store.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._configs: dict[tuple[str, str, str], VmiConfig] = {}
        self._consumption: dict[tuple[str, str, str], int] = {}

    def save_config(self, config: VmiConfig) -> None:
        """Store a configuration, replacing any prior config for the triple.

        Args:
            config (VmiConfig): Immutable configuration to store.

        Returns:
            None.

        Raises:
            None.
        """
        key = (config.supplier_id, config.store_id, config.sku_id)
        self._configs[key] = config

    def get_config(
        self,
        supplier_id: str,
        store_id: str,
        sku_id: str,
    ) -> VmiConfig | None:
        """Fetch the configuration of one supplier, store, and SKU triple.

        Args:
            supplier_id (str): Supplier identifier.
            store_id (str): Store identifier.
            sku_id (str): SKU identifier.

        Returns:
            VmiConfig | None: Matching configuration, or ``None`` when absent.

        Raises:
            None.
        """
        return self._configs.get((supplier_id, store_id, sku_id))

    def add_consumption(
        self,
        store_id: str,
        sku_id: str,
        day: str,
        quantity_each: int,
    ) -> int:
        """Accumulate daily consumption and report the day total.

        Args:
            store_id (str): Store identifier.
            sku_id (str): SKU identifier.
            day (str): Validated ``YYYY-MM-DD`` consumption day.
            quantity_each (int): Integral consumed quantity to add.

        Returns:
            int: Accumulated consumption of the store, SKU, and day.

        Raises:
            None.
        """
        key = (store_id, sku_id, day)
        total = self._consumption.get(key, 0) + quantity_each
        self._consumption[key] = total
        return total

    def trailing_consumption(self, store_id: str, sku_id: str, as_of_date: str) -> int:
        """Sum consumption of a store and SKU over the trailing seven days.

        Args:
            store_id (str): Store identifier.
            sku_id (str): SKU identifier.
            as_of_date (str): Validated last day of the inclusive window.

        Returns:
            int: Total consumed EACH across ``[as_of_date - 6 days, as_of_date]``.

        Raises:
            None.
        """
        start = window_start(as_of_date)
        return sum(
            quantity
            for (cons_store, cons_sku, day), quantity in self._consumption.items()
            if cons_store == store_id and cons_sku == sku_id and start <= day <= as_of_date
        )
