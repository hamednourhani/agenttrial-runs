"""Supplier purchase order statuses and receiving rules.

``ops/inbound`` receives supplier goods into ``DC:<dc>:AVAILABLE`` while
``ops/cross_dock_ops`` receives them straight onto a staged store PO, so the
receivable statuses and the cumulative over-receipt rule live here once.

Module Attributes:
    CREATED_STATUS (str): Supplier PO status before acknowledgment.
    ACKNOWLEDGED_STATUS (str): Supplier PO status after acknowledgment.
    PARTIALLY_RECEIVED_STATUS (str): Supplier PO status after a partial receipt.
    RECEIVED_STATUS (str): Supplier PO status once fully received.
    RECEIVABLE_STATUSES (tuple[str, ...]): Statuses that accept another receipt.
    INBOUND_PO_STATUSES (tuple[str, ...]): Statuses whose stock is still inbound.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.responses import DomainError

CREATED_STATUS = "CREATED"
ACKNOWLEDGED_STATUS = "ACKNOWLEDGED"
PARTIALLY_RECEIVED_STATUS = "PARTIALLY_RECEIVED"
RECEIVED_STATUS = "RECEIVED"
RECEIVABLE_STATUSES = (ACKNOWLEDGED_STATUS, PARTIALLY_RECEIVED_STATUS)
INBOUND_PO_STATUSES = (CREATED_STATUS, ACKNOWLEDGED_STATUS, PARTIALLY_RECEIVED_STATUS)


@dataclass(frozen=True)
class SpoReceiptPlan:
    """Immutable outcome of receiving one quantity against a supplier PO."""

    total_received_each: int
    status: str


def require_receivable(spo: dict[str, Any]) -> None:
    """Reject a supplier PO whose status cannot accept another receipt.

    Args:
        spo (dict[str, Any]): Stored supplier PO dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the supplier PO status is not receivable.
    """
    if spo["status"] not in RECEIVABLE_STATUSES:
        raise DomainError(
            "INVALID_STATUS",
            f"Supplier po {spo['spo_id']} cannot receive goods from {spo['status']}.",
        )


def plan_receipt(spo: dict[str, Any], quantity_each: int) -> SpoReceiptPlan:
    """Compute the cumulative received quantity and status of one receipt.

    Args:
        spo (dict[str, Any]): Stored supplier PO dictionary.
        quantity_each (int): Integral quantity being received in EACH.

    Returns:
        SpoReceiptPlan: Cumulative received EACH and resulting supplier PO status.

    Raises:
        DomainError: If the receipt would exceed the ordered quantity.
    """
    total_received = spo["received_each"] + quantity_each
    if total_received > spo["ordered_each"]:
        raise DomainError(
            "OVER_RECEIPT",
            f"Supplier po {spo['spo_id']} ordered {spo['ordered_each']} each, "
            f"receiving would total {total_received}.",
        )
    status = RECEIVED_STATUS if total_received == spo["ordered_each"] else PARTIALLY_RECEIVED_STATUS
    return SpoReceiptPlan(total_received_each=total_received, status=status)
