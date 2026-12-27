"""Deterministic, monotonic business clock expressed as ISO calendar dates.

The clock is the single source of truth for "today": it dates reservation TTLs
(`expires_at`) and supplies the default `as_of_date` for date-sensitive queries.
"""

from __future__ import annotations

from datetime import date, timedelta

from .contract import DomainError
from .validation import INVALID_ARGUMENT

CLOCK_NOT_SET = "CLOCK_NOT_SET"


def _as_date(iso_date: str) -> date:
    return date.fromisoformat(iso_date)


class BusinessClock:
    """Per-system monotonic business date (unset until `set` is called)."""

    def __init__(self) -> None:
        self._today: str | None = None

    def now(self) -> str | None:
        """The current business date, or None when the clock has never been set."""
        return self._today

    def set(self, iso_date: str) -> str:
        """Set the initial date or move it forward; moving backwards is rejected."""
        if self._today is not None and _as_date(iso_date) < _as_date(self._today):
            raise DomainError(
                INVALID_ARGUMENT,
                f"Business clock cannot move backwards from '{self._today}' to '{iso_date}'.",
            )
        self._today = iso_date
        return iso_date

    def expiry_for(self, ttl_days: int, *, label: str = "ttl_days") -> str:
        """The `expires_at` date of a reservation living `ttl_days` days from today."""
        if self._today is None:
            raise DomainError(
                CLOCK_NOT_SET,
                f"'{label}' requires the business clock to be set.",
            )
        return (_as_date(self._today) + timedelta(days=ttl_days)).isoformat()

    def resolve_as_of(self, explicit: str | None) -> str | None:
        """Explicit date wins; otherwise today, or None when the clock is unset."""
        return explicit if explicit is not None else self._today

    def require_as_of(self, explicit: str | None) -> str:
        """Explicit date wins; reject when neither it nor the business clock is available."""
        resolved = self.resolve_as_of(explicit)
        if resolved is None:
            raise DomainError(
                INVALID_ARGUMENT,
                "'as_of_date' is required when the business clock is unset.",
            )
        return resolved
