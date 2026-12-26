from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Protocol

from .contract import (
    ERROR_INVALID_STATE,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .dates import add_days, require_iso_date


class BusinessClock:
    """Deterministic, monotonic business clock holding at most one ISO date."""

    def __init__(self) -> None:
        self._now: str | None = None

    @property
    def now(self) -> str | None:
        """The current business date, or `None` when the clock has never been set."""
        return self._now

    def set(self, now: Any) -> str:
        """Set the initial business date or move it forward (never backwards)."""
        validated = require_iso_date(now, "now")
        self._require_not_backwards(validated, field="now")
        self._now = validated
        return validated

    def advance(self, to: Any) -> str:
        """Move an already-set business clock forward (a same-day move is allowed)."""
        validated = require_iso_date(to, "to")
        if self._now is None:
            raise DomainError(
                ERROR_INVALID_STATE, "The business clock has not been set."
            )
        self._require_not_backwards(validated, field="to")
        self._now = validated
        return validated

    def _require_not_backwards(self, target: str, *, field: str) -> None:
        if self._now is not None and target < self._now:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"'{field}' {target!r} cannot move the business clock backwards "
                f"from {self._now!r}.",
            )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """The one business date this clock holds (`None` when never set)."""
        return {"now": self._now}

    def restore_state(self, snapshot: Any) -> None:
        """Replace the business date with a fresh copy of `snapshot`."""
        self._now = copy.deepcopy(snapshot["now"])


def expiry_after(now: str, ttl_days: int) -> str:
    """Calendar date `ttl_days` after the canonical ISO date `now`."""
    return add_days(now, ttl_days)


def expires_at_from_ttl(clock: BusinessClock, ttl_days: int | None) -> str | None:
    """Resolve an optional `ttl_days` into an absolute expiry date on `clock`."""
    if ttl_days is None:
        return None
    now = clock.now
    if now is None:
        raise DomainError(
            ERROR_INVALID_STATE,
            "The business clock must be set before using 'ttl_days'.",
        )
    return expiry_after(now, ttl_days)


def resolve_as_of_date(
    explicit: str | None, clock: BusinessClock, field: str = "as_of_date"
) -> str:
    """Explicit `as_of_date` always wins; otherwise fall back to the business clock."""
    if explicit is not None:
        return explicit
    now = clock.now
    if now is None:
        raise DomainError(
            ERROR_VALIDATION,
            f"'{field}' is required when the business clock is not set.",
        )
    return now


@dataclass(frozen=True)
class ExpiryOutcome:
    """Aggregate result of one clock advance's automatic reservation expiries."""

    expired_ids: tuple[str, ...] = ()
    released_each: int = 0
    refunded_credit: int = 0


class ExpiryCoordinator(Protocol):
    """Expires every reservation due on (or before) a business date."""

    def expire_due(self, as_of: str) -> ExpiryOutcome: ...


class ClockService:
    """Business clock operations plus clock-driven reservation expiry."""

    def __init__(self, *, clock: BusinessClock, expiry: ExpiryCoordinator) -> None:
        self._clock = clock
        self._expiry = expiry

    def set_clock(self, now: Any) -> dict[str, Any]:
        return {"now": self._clock.set(now)}

    def get_clock(self) -> dict[str, Any]:
        return {"now": self._clock.now}

    def advance_clock(self, to: Any) -> dict[str, Any]:
        now = self._clock.advance(to)
        outcome = self._expiry.expire_due(now)
        return {
            "now": now,
            "expired_ids": list(outcome.expired_ids),
            "released_each": outcome.released_each,
            "refunded_credit": outcome.refunded_credit,
        }


# --- operation handlers ---------------------------------------------------


def _set_clock(service: ClockService, request: Request) -> dict[str, Any]:
    return service.set_clock(request.get("now"))


def _get_clock(service: ClockService, request: Request) -> dict[str, Any]:
    return service.get_clock()


def _advance_clock(service: ClockService, request: Request) -> dict[str, Any]:
    return service.advance_clock(request.get("to"))


def handlers(service: ClockService) -> dict[str, Handler]:
    return {
        "set_clock": lambda request: _set_clock(service, request),
        "get_clock": lambda request: _get_clock(service, request),
        "advance_clock": lambda request: _advance_clock(service, request),
    }
