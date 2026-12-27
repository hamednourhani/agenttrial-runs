"""Pre-dispatch purchase order cancellation with full release semantics.

A cancellation returns reserved or staged stock to DC available stock, restores
FEFO lot reservations, refunds the committed store credit, and closes the PO.
Split roots cancel every open child atomically: the whole cancellation is
rejected when any open child cannot be cancelled, so no partial release can
ever be observed.

Module Attributes:
    CANCELLABLE_STATUSES (tuple[str, ...]): Statuses that may be cancelled.
    CASCADE_ROOT_STATUSES (tuple[str, ...]): Root statuses that cascade.
    CHILD_CANCELLABLE_STATUSES (tuple[str, ...]): Statuses an open child needs.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.lookups import require_po
from b2b_retail.outbox import EventQuantum, PO_CANCELLED, record_po_event
from b2b_retail.po_hierarchy import (
    CANCELLED_STATUS,
    PARTIAL_ROOT_STATUS,
    SPLIT_ROOT_STATUS,
    refresh_root_after_child_change,
)
from b2b_retail.reservation_release import (
    BACKORDERED_STATUS,
    RESERVED_STATUS,
    STAGED_STATUS,
    release_po,
    require_releasable_po,
)
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str

CANCELLABLE_STATUSES = (
    RESERVED_STATUS,
    STAGED_STATUS,
    BACKORDERED_STATUS,
    SPLIT_ROOT_STATUS,
    PARTIAL_ROOT_STATUS,
)
CASCADE_ROOT_STATUSES = (SPLIT_ROOT_STATUS, PARTIAL_ROOT_STATUS)
CHILD_CANCELLABLE_STATUSES = (RESERVED_STATUS, STAGED_STATUS, BACKORDERED_STATUS)


def cancel_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Cancel a pre-dispatch PO and release all of its commitments.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying ``po_id`` and ``reason``.

    Returns:
        dict[str, Any]: Cancellation summary with released stock and credit.

    Raises:
        DomainError: If identifiers are invalid, the PO is unknown, the status
            cannot be cancelled, or a cascaded child blocks the cancel.
    """
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    require_non_empty_str(request.get("reason"), "reason")
    po = require_po(state, po_id)
    _require_cancellable(po)
    if po["status"] in CASCADE_ROOT_STATUSES:
        released, refunded = _cancel_root(state, po)
    else:
        released, refunded = _cancel_single(state, po)
        refresh_root_after_child_change(state, po["po_id"])
    return {
        "po_id": po["po_id"],
        "status": CANCELLED_STATUS,
        "released_each": released,
        "refunded_credit": refunded,
    }


def _require_cancellable(po: dict[str, Any]) -> None:
    """Reject a PO whose status cannot be cancelled.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the PO status is not cancellable, which also rejects a
            duplicate cancellation.
    """
    if po["status"] not in CANCELLABLE_STATUSES:
        raise DomainError(
            "INVALID_STATUS",
            f"po {po['po_id']} cannot be cancelled from status {po['status']}.",
        )


def _require_open_child_cancellable(po: dict[str, Any]) -> None:
    """Reject an open child PO whose status cannot be cancelled.

    Args:
        po (dict[str, Any]): Stored child purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the child status is not cancellable.
    """
    if po["status"] not in CHILD_CANCELLABLE_STATUSES:
        raise DomainError(
            "INVALID_STATUS",
            f"child po {po['po_id']} cannot be cancelled from status {po['status']}.",
        )


def _cancel_single(state: SystemState, po: dict[str, Any]) -> tuple[int, int]:
    """Release one PO, mark it cancelled, and record its outbox event.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored cancellable purchase order dictionary.

    Returns:
        tuple[int, int]: Released EACH quantity and refunded credit amount.

    Raises:
        DomainError: If the source bucket cannot cover the PO lines.
    """
    require_releasable_po(state, po)
    released, refunded = release_po(state, po, "CANCEL")
    state.set_po_status(po["po_id"], CANCELLED_STATUS)
    record_po_event(state, PO_CANCELLED, po, EventQuantum(released, refunded))
    return released, refunded


def _cancel_root(state: SystemState, root: dict[str, Any]) -> tuple[int, int]:
    """Cascade-cancel every open child of a split root atomically.

    Args:
        state (SystemState): Owning system state.
        root (dict[str, Any]): Stored ``SPLIT`` or ``PARTIALLY_CANCELLED`` root.

    Returns:
        tuple[int, int]: Totals released EACH and refunded credit of the
        children cancelled by this call.

    Raises:
        DomainError: If any open child cannot be cancelled or released.
    """
    children = [require_po(state, child_id) for child_id in root["children"]]
    pending = [child for child in children if child["status"] != CANCELLED_STATUS]
    for child in pending:
        _require_open_child_cancellable(child)
        require_releasable_po(state, child)
    released = 0
    refunded = 0
    for child in pending:
        child_released, child_refunded = _cancel_single(state, child)
        released += child_released
        refunded += child_refunded
    state.set_po_status(root["po_id"], CANCELLED_STATUS)
    return released, refunded
