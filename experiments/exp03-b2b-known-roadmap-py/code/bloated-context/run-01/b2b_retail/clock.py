"""Deterministic, monotonic business clock and date derivations.

The clock is the single source of truth for "today" across the system: it is
only ever moved forward by ``set_clock`` / ``advance_clock``, and every
optional date input (``ttl_days``, ``as_of_date``) resolves through this module
so date handling stays identical across operations.

Module Attributes:
    CLOCK_NOT_SET (str): Error code raised when a date-relative request needs a
        business clock that was never set.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from b2b_retail.responses import DomainError
from b2b_retail.validation import require_int, require_iso_date

CLOCK_NOT_SET = "CLOCK_NOT_SET"


class BusinessClock:
    """Monotonic business date shared by every time-aware operation."""

    def __init__(self) -> None:
        """Create a clock that has not been set yet.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._now: str | None = None

    def now(self) -> str | None:
        """Read the current business date.

        Args:
            None.

        Returns:
            str | None: Current ``YYYY-MM-DD`` date, or ``None`` when unset.

        Raises:
            None.
        """
        return self._now

    def require_now(self) -> str:
        """Read the current business date or reject an unset clock.

        Args:
            None.

        Returns:
            str: Current ``YYYY-MM-DD`` business date.

        Raises:
            DomainError: If the business clock was never set.
        """
        if self._now is None:
            raise DomainError(CLOCK_NOT_SET, "The business clock is not set.")
        return self._now

    def validate_forward(self, target: str) -> None:
        """Reject a target date earlier than the current business date.

        Args:
            target (str): Validated ``YYYY-MM-DD`` date to move to.

        Returns:
            None.

        Raises:
            DomainError: If ``target`` moves a set clock backwards.
        """
        if self._now is not None and target < self._now:
            raise DomainError(
                "VALIDATION_ERROR",
                f"Cannot move the business clock backwards from {self._now} to {target}.",
            )

    def commit(self, target: str) -> None:
        """Store a validated business date as the current clock.

        Args:
            target (str): Validated ``YYYY-MM-DD`` date to store.

        Returns:
            None.

        Raises:
            None.
        """
        self._now = target


def resolve_ttl_expiry(clock: BusinessClock, request: dict[str, Any]) -> str | None:
    """Resolve the optional ``ttl_days`` of a reservation into an expiry date.

    Args:
        clock (BusinessClock): Owning business clock.
        request (dict[str, Any]): Request that may carry ``ttl_days``.

    Returns:
        str | None: Expiry ``YYYY-MM-DD`` date, or ``None`` when the reservation
        never expires (``ttl_days`` omitted or null).

    Raises:
        DomainError: If ``ttl_days`` is not a strict int of at least one, or the
            business clock is unset while a TTL was requested.
    """
    raw_ttl = request.get("ttl_days")
    if raw_ttl is None:
        return None
    ttl_days = require_int(raw_ttl, "ttl_days", 1)
    return date_after(clock.require_now(), ttl_days)


def date_after(now: str, days: int) -> str:
    """Shift an ISO date forward by a whole number of days.

    Args:
        now (str): Validated ``YYYY-MM-DD`` start date.
        days (int): Integral number of days to add.

    Returns:
        str: Resulting ``YYYY-MM-DD`` date.

    Raises:
        None.
    """
    return (date.fromisoformat(now) + timedelta(days=days)).isoformat()


def resolve_as_of_date(
    clock: BusinessClock,
    request: dict[str, Any],
    required: bool,
) -> str | None:
    """Resolve an optional ``as_of_date``, defaulting to the business clock.

    An explicit ``as_of_date`` always wins over the clock.

    Args:
        clock (BusinessClock): Owning business clock.
        request (dict[str, Any]): Request that may carry ``as_of_date``.
        required (bool): When ``True`` an unset clock and missing date reject
            the request instead of returning ``None``.

    Returns:
        str | None: Resolved ``YYYY-MM-DD`` date, or ``None`` when neither the
        request nor the clock provides one and the date is optional.

    Raises:
        DomainError: If the supplied date is invalid, or both the date and the
            business clock are unset while the date is required.
    """
    raw_as_of_date = request.get("as_of_date")
    if raw_as_of_date is not None:
        return require_iso_date(raw_as_of_date, "as_of_date")
    current = clock.now()
    if current is not None:
        return current
    if required:
        raise DomainError(
            CLOCK_NOT_SET,
            "as_of_date is required when the business clock is not set.",
        )
    return None
