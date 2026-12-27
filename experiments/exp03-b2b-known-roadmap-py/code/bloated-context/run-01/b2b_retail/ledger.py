"""Append-only double-entry stock ledger.

Balances are always derived from the immutable movement list so history stays
the single source of truth.

Module Attributes:
    EXTERNAL_VENDOR (str): Source bucket for inbound supplier stock.
    OUTBOUND_CONSUMED (str): Sink bucket for consumed stock.
    IN_TRANSIT (str): Bucket holding dispatched stock.
    IN_TRANSIT_INTER_DC (str): Bucket holding stock in transit between two DCs.
    LOSS_UNSELLABLE (str): Sink bucket for damaged and short store receipts.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from b2b_retail.responses import DomainError

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"


def dc_available_bucket(dc_id: str) -> str:
    """Build the available-stock bucket name for a distribution center.

    Args:
        dc_id (str): Distribution center identifier.

    Returns:
        str: Bucket name formatted as ``DC:<dc_id>:AVAILABLE``.

    Raises:
        None.
    """
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved_bucket(dc_id: str) -> str:
    """Build the reserved-stock bucket name for a distribution center.

    Args:
        dc_id (str): Distribution center identifier.

    Returns:
        str: Bucket name formatted as ``DC:<dc_id>:RESERVED``.

    Raises:
        None.
    """
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id: str) -> str:
    """Build the quarantine bucket name for a distribution center.

    Args:
        dc_id (str): Distribution center identifier.

    Returns:
        str: Bucket name formatted as ``DC:<dc_id>:QUARANTINE``.

    Raises:
        None.
    """
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id: str) -> str:
    """Build the inbound dock bucket name for a distribution center.

    The inbound dock holds supplier deliveries that were cross-docked straight
    to a staged store PO without ever touching available DC stock.

    Args:
        dc_id (str): Distribution center identifier.

    Returns:
        str: Bucket name formatted as ``DC:<dc_id>:INBOUND_DOCK``.

    Raises:
        None.
    """
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id: str) -> str:
    """Build the outbound staging bucket name for a distribution center.

    Staged stock is committed to a ``STAGED`` store PO but is not part of the
    available-to-promise pool.

    Args:
        dc_id (str): Distribution center identifier.

    Returns:
        str: Bucket name formatted as ``DC:<dc_id>:OUTBOUND_STAGING``.

    Raises:
        None.
    """
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand_bucket(store_id: str) -> str:
    """Build the on-hand stock bucket name for a retail store.

    Args:
        store_id (str): Store identifier.

    Returns:
        str: Bucket name formatted as ``STORE:<store_id>:ON_HAND``.

    Raises:
        None.
    """
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id: str) -> str:
    """Build the vendor credit bucket name for a supplier.

    Args:
        supplier_id (str): Supplier identifier.

    Returns:
        str: Bucket name formatted as ``VENDOR_CREDIT:<supplier_id>``.

    Raises:
        None.
    """
    return f"VENDOR_CREDIT:{supplier_id}"


@dataclass(frozen=True)
class Movement:
    """Immutable stock movement between two buckets for one SKU."""

    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int

    def to_record(self) -> dict[str, Any]:
        """Render the movement as the public dictionary shape.

        Args:
            None.

        Returns:
            dict[str, Any]: Movement fields in API order.

        Raises:
            None.
        """
        return {
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
        }


@dataclass(frozen=True)
class Transfer:
    """Immutable internal transfer that needs a system generated id."""

    base_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int


@dataclass(frozen=True)
class BucketStock:
    """Immutable reference to the stock of one SKU inside one bucket."""

    bucket: str
    sku_id: str


class Ledger:
    """Stores immutable stock movements and derives bucket balances."""

    def __init__(self) -> None:
        """Create an empty ledger.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._movements: list[dict[str, Any]] = []
        self._ids: set[str] = set()

    def has_movement(self, movement_id: str) -> bool:
        """Report whether a movement identifier is already recorded.

        Args:
            movement_id (str): Movement identifier to look up.

        Returns:
            bool: ``True`` when the identifier exists in the ledger.

        Raises:
            None.
        """
        return movement_id in self._ids

    def post_movement(self, movement: Movement) -> dict[str, Any]:
        """Append a caller identified movement to the ledger.

        Args:
            movement (Movement): Validated movement to record.

        Returns:
            dict[str, Any]: Copy of the appended movement record.

        Raises:
            DomainError: If the movement identifier already exists.
        """
        if movement.movement_id in self._ids:
            raise DomainError("DUPLICATE_ID", f"Movement already exists: {movement.movement_id}")
        return self._append(movement.movement_id, movement.to_record())

    def post_transfer(self, transfer: Transfer) -> dict[str, Any]:
        """Append a system identified transfer to the ledger.

        Args:
            transfer (Transfer): Transfer to record with a generated identifier.

        Returns:
            dict[str, Any]: Copy of the appended movement record.

        Raises:
            None.
        """
        movement_id = self._generate_id(transfer.base_id)
        movement = Movement(
            movement_id=movement_id,
            from_bucket=transfer.from_bucket,
            to_bucket=transfer.to_bucket,
            sku_id=transfer.sku_id,
            quantity_each=transfer.quantity_each,
        )
        return self._append(movement_id, movement.to_record())

    def balance(self, bucket: str, sku_id: str) -> int:
        """Compute the balance of a bucket for one SKU from the movements.

        Args:
            bucket (str): Bucket name to inspect.
            sku_id (str): SKU identifier to inspect.

        Returns:
            int: Current integral balance, zero when nothing touched it.

        Raises:
            None.
        """
        total = 0
        for movement in self._movements:
            if movement["sku_id"] != sku_id:
                continue
            if movement["to_bucket"] == bucket:
                total += movement["quantity_each"]
            if movement["from_bucket"] == bucket:
                total -= movement["quantity_each"]
        return total

    def require_balance(self, stock: BucketStock, needed: int) -> None:
        """Ensure a bucket holds enough stock for an outgoing movement.

        Args:
            stock (BucketStock): Bucket and SKU whose balance is inspected.
            needed (int): Integral quantity that must be available.

        Returns:
            None.

        Raises:
            DomainError: If the available balance is smaller than ``needed``.
        """
        available = self.balance(stock.bucket, stock.sku_id)
        if available < needed:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"Bucket {stock.bucket} holds {available} each of {stock.sku_id}, needs {needed}.",
            )

    def export_movements(self) -> list[dict[str, Any]]:
        """Return a copy of all movements in append order.

        Args:
            None.

        Returns:
            list[dict[str, Any]]: Movements ordered oldest first.

        Raises:
            None.
        """
        return copy.deepcopy(self._movements)

    def _append(self, movement_id: str, record: dict[str, Any]) -> dict[str, Any]:
        """Store a movement record and register its identifier.

        Args:
            movement_id (str): Unique identifier of the movement.
            record (dict[str, Any]): Movement record to append.

        Returns:
            dict[str, Any]: Copy of the stored record.

        Raises:
            None.
        """
        self._movements.append(copy.deepcopy(record))
        self._ids.add(movement_id)
        return copy.deepcopy(record)

    def _generate_id(self, base_id: str) -> str:
        """Derive a movement identifier guaranteed to be unused.

        Args:
            base_id (str): Preferred identifier for the movement.

        Returns:
            str: The base identifier or a suffixed variant that is free.

        Raises:
            None.
        """
        candidate = base_id
        suffix = 1
        while candidate in self._ids:
            suffix += 1
            candidate = f"{base_id}#{suffix}"
        return candidate
