"""Parent/child structure rules of split purchase orders.

A ``SPLIT`` root owns its ``-A`` / ``-B`` children and mirrors their fate, so
every status roll-up rule derived from child statuses lives here and is called
by both cancellation and clock expiry.

Module Attributes:
    SPLIT_ROOT_STATUS (str): Status of a root whose children are still open.
    PARTIAL_ROOT_STATUS (str): Status of a root with mixed child fates.
    CANCELLED_STATUS (str): Status of a cancelled PO.
    EXPIRED_STATUS (str): Status of a PO expired by the business clock.
    OPEN_ROOT_STATUSES (tuple[str, ...]): Root statuses that still roll up.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.state import SystemState

SPLIT_ROOT_STATUS = "SPLIT"
PARTIAL_ROOT_STATUS = "PARTIALLY_CANCELLED"
CANCELLED_STATUS = "CANCELLED"
EXPIRED_STATUS = "EXPIRED"
OPEN_ROOT_STATUSES = (SPLIT_ROOT_STATUS, PARTIAL_ROOT_STATUS)


def parent_root_of(state: SystemState, po_id: str) -> dict[str, Any] | None:
    """Find the split root that owns a child purchase order.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Child purchase order identifier to look up.

    Returns:
        dict[str, Any] | None: Stored root dictionary, or ``None`` when the PO
        is not a child of any split root.

    Raises:
        None.
    """
    for po in state.list_pos():
        if po_id in po.get("children", ()):
            return po
    return None


def refresh_root_after_child_change(state: SystemState, po_id: str) -> None:
    """Re-derive the status of the open split root owning a changed child.

    Roots that already reached a final status (for example ``CANCELLED``) are
    left untouched.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Child purchase order identifier whose status changed.

    Returns:
        None.

    Raises:
        None.
    """
    root = parent_root_of(state, po_id)
    if root is None or root["status"] not in OPEN_ROOT_STATUSES:
        return
    state.set_po_status(root["po_id"], _root_status(state, root["children"]))


def _root_status(state: SystemState, child_ids: tuple[str, ...]) -> str:
    """Derive the roll-up status of a root from its children's statuses.

    All children expired yields ``EXPIRED``, all children cancelled yields
    ``CANCELLED``, and every other mixture stays ``PARTIALLY_CANCELLED``.

    Args:
        state (SystemState): Owning system state.
        child_ids (tuple[str, ...]): Child purchase order identifiers.

    Returns:
        str: Rolled-up root status.

    Raises:
        None.
    """
    statuses = [
        (state.get_po(child_id) or {}).get("status") for child_id in child_ids
    ]
    if statuses and all(status == EXPIRED_STATUS for status in statuses):
        return EXPIRED_STATUS
    if statuses and all(status == CANCELLED_STATUS for status in statuses):
        return CANCELLED_STATUS
    return PARTIAL_ROOT_STATUS
