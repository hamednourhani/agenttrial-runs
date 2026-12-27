"""Business clock operations: initial set, read, and forward advance.

``set_clock`` establishes or moves the clock forward without touching any
reservation, while ``advance_clock`` moves it forward and expires every
reservation due on or before the new date. Both reject backwards movement with
zero side effects.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.expiry import apply, due
from b2b_retail.state import SystemState
from b2b_retail.validation import require_iso_date


def set_clock(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Set the initial business date or move the clock forward.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying ``now``.

    Returns:
        dict[str, Any]: Payload echoing the stored business date.

    Raises:
        DomainError: If ``now`` is not a valid ISO date or moves the clock
            backwards.
    """
    now = require_iso_date(request.get("now"), "now")
    state.clock.validate_forward(now)
    state.clock.commit(now)
    return {"now": now}


def get_clock(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Read the current business date.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request without required fields.

    Returns:
        dict[str, Any]: Payload holding the business date or ``None``.

    Raises:
        None.
    """
    return {"now": state.clock.now()}


def advance_clock(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Move the clock forward and expire every reservation due by then.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying ``to``.

    Returns:
        dict[str, Any]: New date plus expired identifiers and released totals.

    Raises:
        DomainError: If the clock is unset, ``to`` is not a valid ISO date, or
            ``to`` moves the clock backwards.
    """
    to = require_iso_date(request.get("to"), "to")
    state.clock.require_now()
    state.clock.validate_forward(to)
    candidates = due(state, to)
    expired_ids, released, refunded = apply(state, candidates)
    state.clock.commit(to)
    return {
        "now": to,
        "expired_ids": expired_ids,
        "released_each": released,
        "refunded_credit": refunded,
    }
