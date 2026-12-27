"""Outbox paging, acknowledgement, and the per-store settlement read model.

``get_outbox`` reads a gap-free page of recorded events, ``ack_outbox`` moves
the acknowledgement cursor of the consumer, and ``get_settlement`` folds the
events of one registered store into its settlement summary. All three are thin
adapters: the event log and the settlement math live in ``outbox.py``.

Module Attributes:
    DEFAULT_AFTER_SEQ (int): Cursor used when ``after_seq`` is omitted.
    DEFAULT_PAGE_LIMIT (int): Page size used when ``limit`` is omitted.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.lookups import require_entity
from b2b_retail.outbox import EventOutbox, PageWindow, summarize_settlement
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_int

DEFAULT_AFTER_SEQ = 0
DEFAULT_PAGE_LIMIT = 100


def get_outbox(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Read one page of outbox events following a sequence cursor.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the optional ``after_seq``
            and ``limit`` fields.

    Returns:
        dict[str, Any]: Page of events plus the outbox sequence cursors.

    Raises:
        DomainError: If ``after_seq`` or ``limit`` is not a strict int in range.
    """
    window = _parse_window(request)
    events = state.outbox.page(window)
    return {
        "events": [event.to_dict() for event in events],
        "last_seq": state.outbox.last_seq(),
        "acked_seq": state.outbox.acked_seq(),
    }


def ack_outbox(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Acknowledge every outbox event up to a sequence number.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the ``seq`` to acknowledge.

    Returns:
        dict[str, Any]: The new acknowledgement cursor.

    Raises:
        DomainError: If ``seq`` is not a strict int within the stored range.
    """
    seq = require_int(request.get("seq"), "seq")
    _require_acknowledgeable(state.outbox, seq)
    state.outbox.acknowledge(seq)
    return {"acked_seq": state.outbox.acked_seq()}


def get_settlement(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Derive the settlement summary of one registered store.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the ``store_id``.

    Returns:
        dict[str, Any]: Dispatched cost, RMA and discrepancy credits, and the
        resulting net payable.

    Raises:
        DomainError: If ``store_id`` is invalid or the store is unknown.
    """
    store = require_entity(state, request, "store")
    summary = summarize_settlement(store["store_id"], state.outbox.events())
    return summary.to_dict()


def _parse_window(request: dict[str, Any]) -> PageWindow:
    """Validate the optional paging fields into an immutable window.

    An omitted field takes its default; a present field must be a strict int,
    so ``None``, booleans, floats, and strings are rejected.

    Args:
        request (dict[str, Any]): Raw ``get_outbox`` request.

    Returns:
        PageWindow: Validated exclusive cursor and page size.

    Raises:
        DomainError: If a supplied cursor or limit is not a strict int in range.
    """
    after_seq = request["after_seq"] if "after_seq" in request else DEFAULT_AFTER_SEQ
    limit = request["limit"] if "limit" in request else DEFAULT_PAGE_LIMIT
    return PageWindow(
        after_seq=require_int(after_seq, "after_seq", 0),
        limit=require_int(limit, "limit", 1),
    )


def _require_acknowledgeable(outbox: EventOutbox, seq: int) -> None:
    """Reject an acknowledgement outside the stored cursor range.

    Args:
        outbox (EventOutbox): Outbox holding the current cursors.
        seq (int): Validated sequence number to acknowledge.

    Returns:
        None.

    Raises:
        DomainError: If ``seq`` is behind the acknowledged cursor or beyond the
            last recorded event.
    """
    acked = outbox.acked_seq()
    last = outbox.last_seq()
    if seq < acked or seq > last:
        raise DomainError(
            "VALIDATION_ERROR",
            f"seq must be between acked_seq {acked} and last_seq {last}.",
        )
