"""Per-system repositories for store receipt bookkeeping.

``ShipmentRepository`` links purchase orders to their shipment identifiers for
both arrival orders: which shipment dispatched a PO and which shipment a
pending (out-of-order) receipt announced. ``DiscrepancyReceiptRepository``
keeps the identifiers of recorded discrepancy receipts so they stay unique.

Each instance lives on one ``SystemState``, so separate systems never share
receipt bookkeeping.
"""

from __future__ import annotations

import copy
from typing import Any


class ShipmentRepository:
    """Stores PO to shipment links for dispatched and pending-receipt POs."""

    def __init__(self) -> None:
        """Create an empty shipment link repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._dispatched: dict[str, str] = {}
        self._pending: dict[str, str] = {}

    def record_dispatch(self, po_id: str, shipment_id: str) -> None:
        """Remember the shipment that dispatched a purchase order.

        Args:
            po_id (str): Purchase order identifier.
            shipment_id (str): Shipment identifier reported by the WMS event.

        Returns:
            None.

        Raises:
            None.
        """
        self._dispatched[po_id] = shipment_id

    def dispatched_shipment(self, po_id: str) -> str | None:
        """Read the shipment that dispatched a purchase order.

        Args:
            po_id (str): Purchase order identifier.

        Returns:
            str | None: Dispatched shipment identifier, or ``None`` when unset.

        Raises:
            None.
        """
        return self._dispatched.get(po_id)

    def record_pending_receipt(self, po_id: str, shipment_id: str) -> None:
        """Remember the shipment announced by an out-of-order store receipt.

        Args:
            po_id (str): Purchase order identifier.
            shipment_id (str): Shipment identifier reported by the receipt.

        Returns:
            None.

        Raises:
            None.
        """
        self._pending[po_id] = shipment_id

    def pending_shipment(self, po_id: str) -> str | None:
        """Read the shipment announced by a pending store receipt.

        Args:
            po_id (str): Purchase order identifier.

        Returns:
            str | None: Pending shipment identifier, or ``None`` when unset.

        Raises:
            None.
        """
        return self._pending.get(po_id)

    def clear_pending(self, po_id: str) -> None:
        """Drop the pending receipt recorded for a purchase order.

        Args:
            po_id (str): Purchase order identifier.

        Returns:
            None.

        Raises:
            None.
        """
        self._pending.pop(po_id, None)


class DiscrepancyReceiptRepository:
    """Stores discrepancy receipts keyed by ``receipt_id``."""

    def __init__(self) -> None:
        """Create an empty discrepancy receipt repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._receipts: dict[str, dict[str, Any]] = {}

    def exists(self, receipt_id: str) -> bool:
        """Report whether a discrepancy receipt identifier was used.

        Args:
            receipt_id (str): Receipt identifier to look up.

        Returns:
            bool: ``True`` when the identifier already exists.

        Raises:
            None.
        """
        return receipt_id in self._receipts

    def save(self, receipt: dict[str, Any]) -> None:
        """Store a recorded discrepancy receipt.

        Args:
            receipt (dict[str, Any]): Receipt payload including ``receipt_id``.

        Returns:
            None.

        Raises:
            None.
        """
        self._receipts[receipt["receipt_id"]] = copy.deepcopy(receipt)
