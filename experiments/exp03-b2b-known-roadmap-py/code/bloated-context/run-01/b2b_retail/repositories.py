"""Per-system repositories for transfers, allocations, and lot positions.

Record repositories store defensive copies so callers can never mutate stored
records, and the lot repository hands out immutable ``LotView`` snapshots. Each
instance is created inside a single ``SystemState``.

Module Attributes:
    ALLOCATION_ACTIVE (str): Status of an allocation still holding stock.
    ALLOCATION_RELEASED (str): Status of an allocation released explicitly.
    ALLOCATION_EXPIRED (str): Status of an allocation expired by the clock.
"""

from __future__ import annotations

import copy
from typing import Any

from b2b_retail.lots import Lot, LotSeed, LotView, fefo_key
from b2b_retail.responses import DomainError

ALLOCATION_ACTIVE = "ACTIVE"
ALLOCATION_RELEASED = "RELEASED"
ALLOCATION_EXPIRED = "EXPIRED"


class TransferRepository:
    """Stores inter-DC transfers keyed by ``transfer_id``."""

    def __init__(self) -> None:
        """Create an empty transfer repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._transfers: dict[str, dict[str, Any]] = {}

    def exists(self, transfer_id: str) -> bool:
        """Report whether a transfer identifier is already stored.

        Args:
            transfer_id (str): Transfer identifier to look up.

        Returns:
            bool: ``True`` when the identifier exists.

        Raises:
            None.
        """
        return transfer_id in self._transfers

    def save(self, transfer: dict[str, Any]) -> dict[str, Any]:
        """Store a new transfer record.

        Args:
            transfer (dict[str, Any]): Transfer dictionary including transfer_id.

        Returns:
            dict[str, Any]: Copy of the stored record.

        Raises:
            None.
        """
        self._transfers[transfer["transfer_id"]] = copy.deepcopy(transfer)
        return copy.deepcopy(transfer)

    def get(self, transfer_id: str) -> dict[str, Any] | None:
        """Fetch a stored transfer by identifier.

        Args:
            transfer_id (str): Transfer identifier to load.

        Returns:
            dict[str, Any] | None: Copy of the record when present.

        Raises:
            None.
        """
        transfer = self._transfers.get(transfer_id)
        return copy.deepcopy(transfer) if transfer is not None else None

    def list_all(self) -> list[dict[str, Any]]:
        """List every stored transfer in insertion order.

        Args:
            None.

        Returns:
            list[dict[str, Any]]: Defensive copies of all stored transfers.

        Raises:
            None.
        """
        return [copy.deepcopy(transfer) for transfer in self._transfers.values()]

    def set_status(self, transfer_id: str, status: str) -> dict[str, Any]:
        """Replace the status of a stored transfer.

        Args:
            transfer_id (str): Transfer identifier to update.
            status (str): New transfer status value.

        Returns:
            dict[str, Any]: Copy of the updated transfer record.

        Raises:
            DomainError: If the transfer does not exist.
        """
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError("NOT_FOUND", f"Unknown transfer: {transfer_id}")
        transfer["status"] = status
        return copy.deepcopy(transfer)


class AllocationRepository:
    """Stores fair-share allocation results keyed by ``allocation_id``."""

    def __init__(self) -> None:
        """Create an empty allocation repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._allocations: dict[str, dict[str, Any]] = {}

    def exists(self, allocation_id: str) -> bool:
        """Report whether an allocation identifier is already stored.

        Args:
            allocation_id (str): Allocation identifier to look up.

        Returns:
            bool: ``True`` when the identifier exists.

        Raises:
            None.
        """
        return allocation_id in self._allocations

    def save(
        self,
        allocation: dict[str, Any],
        expires_at: str | None = None,
    ) -> None:
        """Store the result payload of one active fair-share allocation.

        Args:
            allocation (dict[str, Any]): Payload including ``allocation_id``.
            expires_at (str | None): Optional expiry ``YYYY-MM-DD`` date.

        Returns:
            None.

        Raises:
            None.
        """
        record = copy.deepcopy(allocation)
        record["status"] = ALLOCATION_ACTIVE
        record["expires_at"] = expires_at
        self._allocations[record["allocation_id"]] = record

    def get(self, allocation_id: str) -> dict[str, Any] | None:
        """Fetch a stored allocation payload by identifier.

        Args:
            allocation_id (str): Allocation identifier to load.

        Returns:
            dict[str, Any] | None: Copy of the payload when present.

        Raises:
            None.
        """
        allocation = self._allocations.get(allocation_id)
        return copy.deepcopy(allocation) if allocation is not None else None

    def list_all(self) -> list[dict[str, Any]]:
        """List every stored allocation record in insertion order.

        Args:
            None.

        Returns:
            list[dict[str, Any]]: Defensive copies of all stored records.

        Raises:
            None.
        """
        return [copy.deepcopy(allocation) for allocation in self._allocations.values()]

    def set_status(self, allocation_id: str, status: str) -> dict[str, Any]:
        """Replace the status of a stored allocation record.

        Args:
            allocation_id (str): Allocation identifier to update.
            status (str): New allocation status value.

        Returns:
            dict[str, Any]: Copy of the updated record.

        Raises:
            DomainError: If the allocation does not exist.
        """
        allocation = self._allocations.get(allocation_id)
        if allocation is None:
            raise DomainError("NOT_FOUND", f"Unknown allocation: {allocation_id}")
        allocation["status"] = status
        return copy.deepcopy(allocation)


class LotRepository:
    """Stores lot positions per system, keyed by ``lot_id``."""

    def __init__(self) -> None:
        """Create an empty lot repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._lots: dict[str, Lot] = {}

    def exists(self, lot_id: str) -> bool:
        """Report whether a lot identifier is already stored.

        Args:
            lot_id (str): Lot identifier to look up.

        Returns:
            bool: ``True`` when the identifier exists.

        Raises:
            None.
        """
        return lot_id in self._lots

    def register(self, seed: LotSeed) -> LotView:
        """Store a new lot position.

        Args:
            seed (LotSeed): Validated lot identity, expiry, and quantity.

        Returns:
            LotView: Snapshot of the newly stored lot.

        Raises:
            DomainError: If the lot identifier already exists.
        """
        if seed.lot_id in self._lots:
            raise DomainError("DUPLICATE_ID", f"lot already exists: {seed.lot_id}")
        lot = Lot(seed)
        self._lots[seed.lot_id] = lot
        return lot.view()

    def get(self, lot_id: str) -> LotView | None:
        """Fetch a snapshot of one stored lot.

        Args:
            lot_id (str): Lot identifier to load.

        Returns:
            LotView | None: Snapshot when present, otherwise ``None``.

        Raises:
            None.
        """
        lot = self._lots.get(lot_id)
        return lot.view() if lot is not None else None

    def views_at(self, dc_id: str, sku_id: str) -> tuple[LotView, ...]:
        """Fetch every lot snapshot of one DC and SKU position.

        Args:
            dc_id (str): Distribution center identifier.
            sku_id (str): SKU identifier.

        Returns:
            tuple[LotView, ...]: Snapshots ordered by ``(expiry_date, lot_id)``.

        Raises:
            None.
        """
        views = [
            view
            for view in (lot.view() for lot in self._lots.values())
            if view.dc_id == dc_id and view.sku_id == sku_id
        ]
        return tuple(sorted(views, key=fefo_key))

    def reserve(self, lot_id: str, quantity_each: int) -> None:
        """Take units from one lot's available counter into reserved.

        Args:
            lot_id (str): Lot identifier to consume.
            quantity_each (int): Integral quantity to reserve.

        Returns:
            None.

        Raises:
            DomainError: If the lot is unknown or holds too little stock.
        """
        self._require(lot_id).reserve(quantity_each)

    def release(self, lot_id: str, quantity_each: int) -> None:
        """Return reserved units of one lot to its available counter.

        Args:
            lot_id (str): Lot identifier to release.
            quantity_each (int): Integral quantity to release.

        Returns:
            None.

        Raises:
            DomainError: If the lot is unknown or reserves too little stock.
        """
        self._require(lot_id).release(quantity_each)

    def quarantine(self, lot_id: str) -> int:
        """Move every available unit of one lot into its expired counter.

        Args:
            lot_id (str): Lot identifier to quarantine.

        Returns:
            int: Integral quantity moved into the expired counter.

        Raises:
            DomainError: If the lot is unknown.
        """
        return self._require(lot_id).quarantine()

    def _require(self, lot_id: str) -> Lot:
        """Load a stored lot or reject the identifier.

        Args:
            lot_id (str): Lot identifier to load.

        Returns:
            Lot: The stored mutable lot entity.

        Raises:
            DomainError: If the lot identifier is unknown.
        """
        lot = self._lots.get(lot_id)
        if lot is None:
            raise DomainError("NOT_FOUND", f"Unknown lot: {lot_id}")
        return lot
