"""Lot-level expiry tracking plus First-Expired-First-Out reservation policy.

Lots are the only lot-tracked stock: ``receive_lot`` creates a position,
FEFO reservation consumes eligible lots earliest-expiry-first, and quarantine
moves expired lot stock into ``LOSS:EXPIRED``. The policy helpers here are the
single authoritative place for expiry and FEFO ordering rules, and every
position lives in a per-system repository so no module-level state exists.

Module Attributes:
    LOSS_EXPIRED_BUCKET (str): Bucket receiving quarantined expired stock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.responses import DomainError

LOSS_EXPIRED_BUCKET = "LOSS:EXPIRED"


@dataclass(frozen=True)
class LotSeed:
    """Validated inputs creating one lot position."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int


@dataclass(frozen=True)
class LotTarget:
    """Immutable DC and SKU position that lot operations act upon."""

    dc_id: str
    sku_id: str


@dataclass(frozen=True)
class LotView:
    """Immutable snapshot of one lot position."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int

    def is_expired_on(self, as_of_date: str) -> bool:
        """Report whether the lot is already expired on a date.

        Args:
            as_of_date (str): Reference ``YYYY-MM-DD`` date.

        Returns:
            bool: ``True`` when ``expiry_date <= as_of_date``.

        Raises:
            None.
        """
        return self.expiry_date <= as_of_date

    def to_dict(self) -> dict[str, Any]:
        """Render the lot as the public lot position dictionary.

        Args:
            None.

        Returns:
            dict[str, Any]: Lot identity, expiry, and all three counters.

        Raises:
            None.
        """
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "expired_each": self.expired_each,
        }

    def to_atp_dict(self) -> dict[str, Any]:
        """Render the lot as the compact ATP availability entry.

        Args:
            None.

        Returns:
            dict[str, Any]: Lot identifier, expiry date, and available EACH.

        Raises:
            None.
        """
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
        }


@dataclass(frozen=True)
class LotAllocation:
    """Immutable quantity taken from one lot by a FEFO reservation."""

    lot_id: str
    expiry_date: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        """Render the allocation as the public lot allocation dictionary.

        Args:
            None.

        Returns:
            dict[str, Any]: Lot identifier, expiry date, and allocated EACH.

        Raises:
            None.
        """
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "quantity_each": self.quantity_each,
        }


def eligible_lots(
    lots: tuple[LotView, ...],
    as_of_date: str | None,
) -> tuple[LotView, ...]:
    """Select the lots eligible for consumption, earliest expiry first.

    Args:
        lots (tuple[LotView, ...]): Lot snapshots of one DC and SKU.
        as_of_date (str | None): Date to test expiry against, or ``None`` to
            treat every lot holding available stock as eligible.

    Returns:
        tuple[LotView, ...]: Non-empty eligible lots ordered by
        ``(expiry_date, lot_id)``.

    Raises:
        None.
    """
    return tuple(
        view
        for view in sorted(lots, key=fefo_key)
        if view.available_each > 0 and (as_of_date is None or not view.is_expired_on(as_of_date))
    )


def expired_available_each(lots: tuple[LotView, ...], as_of_date: str | None) -> int:
    """Sum the remaining available EACH held by expired lots.

    Args:
        lots (tuple[LotView, ...]): Lot snapshots of one DC and SKU.
        as_of_date (str | None): Date to test expiry against, or ``None`` when
            no expiry adjustment applies.

    Returns:
        int: Integral remaining available EACH of lots expired on the date.

    Raises:
        None.
    """
    if as_of_date is None:
        return 0
    return sum(view.available_each for view in lots if view.is_expired_on(as_of_date))


def plan_fefo(
    lots: tuple[LotView, ...],
    quantity_each: int,
) -> tuple[LotAllocation, ...] | None:
    """Plan a FEFO consumption across eligible lots.

    Args:
        lots (tuple[LotView, ...]): Eligible lot snapshots of one DC and SKU.
        quantity_each (int): Integral quantity that must be covered.

    Returns:
        tuple[LotAllocation, ...] | None: Earliest-expiry-first allocations, or
        ``None`` when the eligible lots cannot cover the quantity.

    Raises:
        None.
    """
    allocations: list[LotAllocation] = []
    remaining = quantity_each
    for view in sorted(lots, key=fefo_key):
        if remaining == 0:
            break
        taken = min(max(view.available_each, 0), remaining)
        if taken == 0:
            continue
        allocations.append(LotAllocation(view.lot_id, view.expiry_date, taken))
        remaining -= taken
    if remaining > 0:
        return None
    return tuple(allocations)


def fefo_key(view: LotView) -> tuple[str, str]:
    """Return the FEFO ordering key of a lot snapshot.

    Args:
        view (LotView): Lot snapshot to order.

    Returns:
        tuple[str, str]: ``(expiry_date, lot_id)`` ascending sort key.

    Raises:
        None.
    """
    return (view.expiry_date, view.lot_id)


class Lot:
    """Mutable lot position with private counters and explicit accessors."""

    def __init__(self, seed: LotSeed) -> None:
        """Create a lot holding only available stock.

        Args:
            seed (LotSeed): Validated lot identity, expiry, and quantity.

        Returns:
            None.

        Raises:
            None.
        """
        self._lot_id = seed.lot_id
        self._dc_id = seed.dc_id
        self._sku_id = seed.sku_id
        self._expiry_date = seed.expiry_date
        self._available_each = seed.available_each
        self._reserved_each = 0
        self._expired_each = 0

    def view(self) -> LotView:
        """Return an immutable snapshot of the current position.

        Args:
            None.

        Returns:
            LotView: Copy of every counter plus the lot identity.

        Raises:
            None.
        """
        return LotView(
            lot_id=self._lot_id,
            dc_id=self._dc_id,
            sku_id=self._sku_id,
            expiry_date=self._expiry_date,
            available_each=self._available_each,
            reserved_each=self._reserved_each,
            expired_each=self._expired_each,
        )

    def reserve(self, quantity_each: int) -> None:
        """Move available units of the lot into its reserved counter.

        Args:
            quantity_each (int): Integral quantity to reserve from the lot.

        Returns:
            None.

        Raises:
            DomainError: If the lot holds less available stock than requested.
        """
        if quantity_each > self._available_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"lot {self._lot_id} holds {self._available_each} each, needs {quantity_each}.",
            )
        self._available_each -= quantity_each
        self._reserved_each += quantity_each

    def release(self, quantity_each: int) -> None:
        """Move reserved units of the lot back into its available counter.

        Args:
            quantity_each (int): Integral quantity to release from the lot.

        Returns:
            None.

        Raises:
            DomainError: If the lot holds less reserved stock than requested.
        """
        if quantity_each > self._reserved_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"lot {self._lot_id} reserves {self._reserved_each} each, needs {quantity_each}.",
            )
        self._reserved_each -= quantity_each
        self._available_each += quantity_each

    def quarantine(self) -> int:
        """Move every remaining available unit into the expired counter.

        Args:
            None.

        Returns:
            int: Integral quantity moved into the expired counter.

        Raises:
            None.
        """
        moved = self._available_each
        self._available_each = 0
        self._expired_each += moved
        return moved

