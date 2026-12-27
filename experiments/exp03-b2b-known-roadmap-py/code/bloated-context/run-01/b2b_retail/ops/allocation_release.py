"""Explicit release of a fair-share allocation reservation.

Releasing an active allocation returns every granted quantity from the DC
reserved bucket to DC available stock and closes the allocation, so a second
release, an unknown identifier, or an already expired allocation is rejected
with zero side effects.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.repositories import ALLOCATION_ACTIVE, ALLOCATION_RELEASED
from b2b_retail.reservation_release import (
    release_allocation_stock,
    require_releasable_allocation,
)
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str


def release_allocation(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Release an active fair-share allocation back to available stock.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying ``allocation_id``.

    Returns:
        dict[str, Any]: Release summary with the released quantity and status.

    Raises:
        DomainError: If the allocation is unknown, not active, or the reserved
            bucket cannot cover its grants.
    """
    allocation_id = require_non_empty_str(request.get("allocation_id"), "allocation_id")
    record = state.allocations.get(allocation_id)
    if record is None:
        raise DomainError("NOT_FOUND", f"Unknown allocation: {allocation_id}")
    _require_active(record)
    require_releasable_allocation(state, record)
    released = release_allocation_stock(state, record, "ALLOC_RELEASE")
    state.allocations.set_status(allocation_id, ALLOCATION_RELEASED)
    return {
        "allocation_id": allocation_id,
        "dc_id": record["dc_id"],
        "sku_id": record["sku_id"],
        "released_each": released,
        "status": ALLOCATION_RELEASED,
    }


def _require_active(record: dict[str, Any]) -> None:
    """Reject an allocation that is no longer holding reserved stock.

    Args:
        record (dict[str, Any]): Stored allocation record.

    Returns:
        None.

    Raises:
        DomainError: If the allocation status is not ``ACTIVE``.
    """
    status = record.get("status")
    if status != ALLOCATION_ACTIVE:
        raise DomainError(
            "INVALID_STATUS",
            f"allocation {record['allocation_id']} cannot be released from status {status}.",
        )
