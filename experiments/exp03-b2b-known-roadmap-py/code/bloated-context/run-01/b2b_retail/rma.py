"""Reverse logistics (RMA) value objects and their per-system repository.

An RMA captures store to DC reverse logistics: the units moved out of store
on-hand stock into DC quarantine, the credit recorded for those units, and the
disposition applied to them later.

Module Attributes:
    QUARANTINE_STATUS (str): Status of an RMA whose units still sit in quarantine.
    RESTOCKED_STATUS (str): Status of an RMA restocked into DC available stock.
    RETURNED_STATUS (str): Status of an RMA returned to its vendor.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from b2b_retail.responses import DomainError

QUARANTINE_STATUS = "IN_QUARANTINE"
RESTOCKED_STATUS = "RESTOCKED"
RETURNED_STATUS = "RETURNED_TO_VENDOR"


@dataclass(frozen=True)
class RmaRecord:
    """Immutable RMA record exposed by every RMA operation."""

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_credit: int
    reason: str
    status: str

    def to_dict(self) -> dict[str, Any]:
        """Render the RMA as the public dictionary shape.

        Args:
            None.

        Returns:
            dict[str, Any]: RMA fields in API order.

        Raises:
            None.
        """
        return {
            "rma_id": self.rma_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "total_credit": self.total_credit,
            "reason": self.reason,
            "status": self.status,
        }


class RmaRepository:
    """Stores RMA records per system, keyed by ``rma_id``."""

    def __init__(self) -> None:
        """Create an empty RMA repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._rmas: dict[str, dict[str, Any]] = {}

    def exists(self, rma_id: str) -> bool:
        """Report whether an RMA identifier is already stored.

        Args:
            rma_id (str): RMA identifier to look up.

        Returns:
            bool: ``True`` when the identifier exists.

        Raises:
            None.
        """
        return rma_id in self._rmas

    def save(self, record: RmaRecord) -> dict[str, Any]:
        """Store a newly created RMA record.

        Args:
            record (RmaRecord): Immutable RMA record to store.

        Returns:
            dict[str, Any]: Copy of the stored RMA dictionary.

        Raises:
            None.
        """
        self._rmas[record.rma_id] = record.to_dict()
        return record.to_dict()

    def get(self, rma_id: str) -> dict[str, Any] | None:
        """Fetch a stored RMA by identifier.

        Args:
            rma_id (str): RMA identifier to load.

        Returns:
            dict[str, Any] | None: Copy of the record when present.

        Raises:
            None.
        """
        rma = self._rmas.get(rma_id)
        return copy.deepcopy(rma) if rma is not None else None

    def set_status(self, rma_id: str, status: str) -> dict[str, Any]:
        """Replace the status of a stored RMA.

        Args:
            rma_id (str): RMA identifier to update.
            status (str): New RMA status value.

        Returns:
            dict[str, Any]: Copy of the updated RMA dictionary.

        Raises:
            DomainError: If the RMA does not exist.
        """
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise DomainError("NOT_FOUND", f"Unknown rma: {rma_id}")
        rma["status"] = status
        return copy.deepcopy(rma)
