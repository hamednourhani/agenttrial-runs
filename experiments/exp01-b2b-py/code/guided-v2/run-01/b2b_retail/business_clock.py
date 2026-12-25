"""Deterministic, monotonic business clock: the single source of "today".

The clock is a per-instance, in-memory ISO date that starts unset. ``set_clock``
seeds it or moves it forward (it never moves backwards), ``advance_clock`` moves
it forward and expires every reservation the clock overtook, and every operation
that needs "today" — ``ttl_days`` expiry dates and the defaulting ``as_of_date``
of lot and ATP queries — asks this module instead of the wall clock.

This class is the authoritative owner of the clock's rules: monotonic movement,
``expires_at = clock + ttl_days`` and "explicit date, else the clock date".
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .errors import DomainError
from .validation import optional_int


class BusinessClock:
    """Per-instance monotonic ISO-date clock; starts unset."""

    def __init__(self) -> None:
        self._now: str | None = None

    def now(self) -> str | None:
        """Return the current business date, or ``None`` while the clock is unset."""
        return self._now

    def require_now(self) -> str:
        """Return the current business date, rejecting an unset clock."""
        if self._now is None:
            raise DomainError(
                "INVALID_STATE",
                "The business clock is not set; call 'set_clock' first.",
            )
        return self._now

    def set_to(self, now: str) -> str:
        """Set the clock to ``now``; an already set clock may only move forward."""
        current = self._now
        if current is not None and now < current:
            raise DomainError(
                "VALIDATION",
                f"The business clock cannot move backwards from "
                f"'{current}' to '{now}'.",
            )
        self._now = now
        return now

    def advance_to(self, target: str) -> str:
        """Move an already set clock to ``target``, which may not be earlier."""
        self.require_now()
        return self.set_to(target)

    def expires_at(self, ttl_days: int) -> str:
        """Return the ISO date ``ttl_days`` after the current business date."""
        base = date.fromisoformat(self.require_now())
        return (base + timedelta(days=ttl_days)).isoformat()

    def date_or_clock(self, explicit: str | None) -> str | None:
        """Return ``explicit``, or the current business date while ``explicit`` is unset."""
        return self._now if explicit is None else explicit

    def as_of_date(self, explicit: str | None) -> str:
        """Return ``explicit`` or the current business date, rejecting when both are unset."""
        resolved = self.date_or_clock(explicit)
        if resolved is None:
            raise DomainError(
                "VALIDATION",
                "'as_of_date' must be provided while the business clock is unset.",
            )
        return resolved


def parse_ttl_days(request: dict[str, Any]) -> int | None:
    """Return the optional ``ttl_days`` field; absent or ``None`` means "never expires"."""
    return optional_int(request, "ttl_days", minimum=1)


def ttl_expires_at(clock: BusinessClock, ttl_days: int | None) -> str | None:
    """Return the expiry date of a reservation with ``ttl_days``, or ``None``."""
    return None if ttl_days is None else clock.expires_at(ttl_days)
