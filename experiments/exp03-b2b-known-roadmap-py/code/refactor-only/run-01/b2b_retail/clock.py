"""Deterministic, monotonic business clock and date-defaulting helpers.

The clock is a single ISO date (``YYYY-MM-DD``) owned by the system instance.
It may only ever move forward, and it supplies the default ``as_of_date`` and
the base date for reservation ``ttl_days`` expiry calculations.
"""

from datetime import date, timedelta

from .validation import (
    DomainError,
    optional_iso_date_field,
    require_int,
    require_iso_date,
)


class BusinessClock:
    """Monotonic business date holder (unset until :meth:`set_forward`)."""

    def __init__(self):
        self._now = None

    def now(self):
        """Current business date, or ``None`` while the clock is unset."""
        return self._now

    def require_now(self):
        """Current business date, failing while the clock is unset."""
        if self._now is None:
            raise DomainError(
                "CLOCK_NOT_SET", "the business clock has not been set"
            )
        return self._now

    def set_forward(self, value, name="now"):
        """Set the initial date or move the clock forward; reject regression."""
        require_iso_date(value, name)
        self._require_not_backwards(value, name)
        self._now = value
        return self._now

    def advance_to(self, value, name="to"):
        """Move an already-set clock forward; reject regression."""
        self.require_now()
        return self.set_forward(value, name)

    def _require_not_backwards(self, value, name):
        if self._now is not None and value < self._now:
            raise DomainError(
                "CLOCK_REGRESSION",
                f"{name} '{value}' is earlier than the current clock "
                f"'{self._now}'",
            )


def resolve_expiry(request, clock, minimum=1):
    """Return the ISO expiry implied by an optional ``ttl_days`` field.

    A missing key or ``None`` yields ``None`` (never expires).  Otherwise the
    value must be a strict int of at least ``minimum`` and the business clock
    must already be set.
    """
    value = request.get("ttl_days")
    if value is None:
        return None
    ttl_days = require_int(value, "ttl_days", minimum=minimum)
    base = date.fromisoformat(clock.require_now())
    return (base + timedelta(days=ttl_days)).isoformat()


def resolve_as_of_date(request, clock, required=True):
    """Resolve an optional ``as_of_date`` field against the business clock.

    An explicit date always wins.  When the clock is absent the legacy
    behaviour applies: fail when ``required`` (the caller needs a date), or
    return ``None`` (no expiry filtering) when it is not.
    """
    explicit = optional_iso_date_field(request, "as_of_date")
    if explicit is not None:
        return explicit
    current = clock.now()
    if current is None and required:
        raise DomainError(
            "MISSING_FIELD",
            "as_of_date is required when the business clock has not been set",
        )
    return current
