"""Deterministic, monotonic business clock plus reservation TTL helpers.

The clock is a plain ISO calendar date (``YYYY-MM-DD``) owned by each system
instance.  It starts *unset*; operations that need a "today" (``ttl_days``,
optional ``as_of_date`` defaulting) require the clock to be set first.
"""

import datetime

from .errors import ApiError, INVALID_STATE, VALIDATION_ERROR
from .validation import optional_iso_date, require_iso_date


class BusinessClock:
    """Monotonic business date (one instance per system)."""

    def __init__(self):
        self._now = None

    # -------------------------------------------------------------- lookups
    def now(self):
        return self._now

    def is_set(self):
        return self._now is not None

    # ---------------------------------------------------------- transitions
    def set_date(self, value):
        self._now = value
        return value

    # ----------------------------------------------------------- operations
    def set_clock(self, request):
        now = require_iso_date(request, "now")
        current = self._now
        if current is not None and now < current:
            raise ApiError(
                VALIDATION_ERROR,
                "business clock cannot move backwards: {} < {}".format(now, current),
            )
        self._now = now
        return {"now": now}

    def get_clock(self, request):
        return {"now": self._now}


def add_days(start_iso, days):
    """Return ``start_iso + days`` as an ISO date string."""
    return (
        datetime.date.fromisoformat(start_iso) + datetime.timedelta(days=days)
    ).isoformat()


def resolve_ttl_days(request, clock):
    """Resolve an optional ``ttl_days`` request field into ``expires_at``.

    Returns ``None`` when ``ttl_days`` is absent / ``None`` (never expires).
    """
    value = request.get("ttl_days") if isinstance(request, dict) else None
    if value is None:
        return None
    if type(value) is not int:
        raise ApiError(
            VALIDATION_ERROR,
            "ttl_days must be an integer (got {})".format(type(value).__name__),
        )
    if value < 1:
        raise ApiError(VALIDATION_ERROR, "ttl_days must be >= 1")
    current = clock.now()
    if current is None:
        raise ApiError(
            INVALID_STATE, "business clock must be set before using ttl_days"
        )
    return add_days(current, value)


def resolve_as_of_date(request, clock, required=True):
    """Resolve an optional ``as_of_date``, defaulting to the business clock.

    An explicit ``as_of_date`` always wins.  When both are missing the call is
    rejected if ``required`` is true, otherwise ``None`` is returned.
    """
    explicit = optional_iso_date(request, "as_of_date")
    if explicit is not None:
        return explicit
    current = clock.now()
    if current is not None:
        return current
    if required:
        raise ApiError(
            VALIDATION_ERROR,
            "as_of_date is required when the business clock is unset",
        )
    return None
