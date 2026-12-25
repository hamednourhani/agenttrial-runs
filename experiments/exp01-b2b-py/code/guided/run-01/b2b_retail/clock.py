"""Deterministic, monotonic business clock and the shared as-of-date resolution.

The clock is one optional business date per system. It only moves forward, and
it is the single owner of every "what date is it?" answer: operations that take
an optional `as_of_date` fall back to it, and reservations that carry a
`ttl_days` resolve their `expires_at` from it. Nothing else in the library keeps
a date of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from b2b_retail.errors import invalid_request

if TYPE_CHECKING:  # `expiry` imports the clock's services, so only type-check here.
    from b2b_retail.expiry import ReservationExpiry
    from b2b_retail.ledger import MovementStamp


@dataclass(frozen=True)
class ClockReading:
    """The business clock as a caller observes it (`None` while unset)."""

    now: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"now": self.now}


@dataclass(frozen=True)
class ClockAdvance:
    """The outcome of moving the clock forward and expiring what is now due."""

    now: str
    expired_ids: tuple[str, ...]
    released_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "now": self.now,
            "expired_ids": list(self.expired_ids),
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
        }


class BusinessClock:
    """Owns the one business date of a system; one instance per system."""

    def __init__(self) -> None:
        self._now: str | None = None

    def now(self) -> str | None:
        """Return the current business date, or None while the clock is unset."""
        return self._now

    def require_now(self) -> str:
        """Return the current business date, or fail while the clock is unset."""
        if self._now is None:
            raise invalid_request(
                "The business clock is not set; call set_clock first."
            )
        return self._now

    def set(self, now: str) -> str:
        """Set the initial clock or move it forward; a backwards move rejects."""
        if self._now is not None and now < self._now:
            raise invalid_request(
                f"set_clock cannot move the clock back from {self._now} to {now}."
            )
        self._now = now
        return now

    def require_advance(self, to: str) -> str:
        """Fail unless the clock is set and `to` does not move it backwards."""
        current = self.require_now()
        if to < current:
            raise invalid_request(
                f"advance_clock cannot move the clock back from {current} to {to}."
            )
        return to

    def advance(self, to: str) -> str:
        """Move a set clock to `to`, which must not be earlier than it."""
        self._now = self.require_advance(to)
        return to

    def expires_at(self, ttl_days: int | None) -> str | None:
        """Resolve an optional TTL into the date a reservation expires.

        An omitted TTL means the reservation never expires; a provided one is
        counted forward from the current business date, so the clock must be set.
        This is the only place a `ttl_days` becomes an `expires_at`.
        """
        if ttl_days is None:
            return None
        return (
            date.fromisoformat(self.require_now()) + timedelta(days=ttl_days)
        ).isoformat()


class ClockService:
    """Owns the clock operations, including the expiry sweep `advance_clock` runs."""

    def __init__(self, clock: BusinessClock, expiry: ReservationExpiry) -> None:
        self._clock = clock
        self._expiry = expiry

    def set_clock(self, now: str) -> ClockReading:
        """Set the initial clock or move it forward; no reservation is expired."""
        return ClockReading(now=self._clock.set(now))

    def get_clock(self) -> ClockReading:
        """Report the current business date, or None while the clock is unset."""
        return ClockReading(now=self._clock.now())

    def advance_clock(self, to: str, *, stamp: MovementStamp) -> ClockAdvance:
        """Move the clock forward and expire every reservation now due.

        The move is validated first and the clock is only updated once the sweep
        has been applied, so a rejected or failed advance leaves the clock where
        it was. The sweep stamps every released movement with the request's
        `stamp`, exactly as it stamps the movements of the op that caused it.
        """
        now = self._clock.require_advance(to)
        sweep = self._expiry.expire_due(now, stamp=stamp)
        self._clock.advance(now)
        return ClockAdvance(
            now=now,
            expired_ids=sweep.expired_ids,
            released_each=sweep.released_each,
            refunded_credit=sweep.refunded_credit,
        )

    def resolve_occurred_at(self, occurred_at: str | None) -> str | None:
        """Resolve a movement timestamp: explicit date, else the clock, else None.

        This is the single place an optional `occurred_at` becomes a movement's
        business date; it reuses the same resolution as an optional `as_of_date`
        so a movement recorded without a request date lands on the business clock.
        """
        return resolve_optional_as_of_date(self._clock, occurred_at)


def resolve_as_of_date(clock: BusinessClock, as_of_date: str | None) -> str:
    """Resolve a required query date: an explicit date wins, else the clock.

    Raises when neither was supplied, so a date-bound operation can never run
    against an undefined "today".
    """
    if as_of_date is not None:
        return as_of_date
    return clock.require_now()


def resolve_optional_as_of_date(
    clock: BusinessClock, as_of_date: str | None
) -> str | None:
    """Resolve an optional query date, staying None while the clock is unset.

    An explicit date always overrides the clock; without one the clock's date is
    used when it is set, which keeps read-only callers working before the clock
    has ever been set.
    """
    if as_of_date is not None:
        return as_of_date
    return clock.now()
