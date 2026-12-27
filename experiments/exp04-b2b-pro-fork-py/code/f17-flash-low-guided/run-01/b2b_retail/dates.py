from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Mapping

from .contract import ERROR_VALIDATION, DomainError

_ISO_DATE_LENGTH = 10
_ISO_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def require_iso_date(value: Any, field: str) -> str:
    """Accept only a strict 10-character `YYYY-MM-DD` calendar date."""
    if type(value) is not str:
        raise DomainError(
            ERROR_VALIDATION,
            f"'{field}' must be a '{_ISO_DATE_LENGTH}'-character date string.",
        )
    if len(value) != _ISO_DATE_LENGTH or _ISO_DATE_PATTERN.fullmatch(value) is None:
        raise DomainError(
            ERROR_VALIDATION, f"'{field}' must be a 'YYYY-MM-DD' date, got {value!r}."
        )
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise DomainError(
            ERROR_VALIDATION, f"'{field}' is not a valid calendar date: {value!r}."
        ) from exc
    return value


def optional_iso_date(request: Mapping[str, Any], field: str) -> str | None:
    """Treat a missing or `None` field as absent; otherwise require a strict ISO date."""
    value = request.get(field)
    if value is None:
        return None
    return require_iso_date(value, field)


def add_days(iso_date: str, days: int) -> str:
    """The canonical ISO date `days` after `iso_date` (before it when negative)."""
    return (date.fromisoformat(iso_date) + timedelta(days=days)).isoformat()


def is_expired_on(expiry_date: str, as_of_date: str) -> bool:
    """Expiry rule: a lot is expired on `as_of_date` iff `expiry_date <= as_of_date`.

    Both arguments are validated canonical `YYYY-MM-DD` dates, so the
    lexicographic order is the chronological order.
    """
    return expiry_date <= as_of_date
