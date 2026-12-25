"""Single authoritative input validation helpers shared by every operation."""

from __future__ import annotations

from datetime import date
from typing import Any, Sequence

from b2b_retail.errors import invalid_request


def require_field(request: dict[str, Any], key: str) -> Any:
    """Return the raw value for a required request key, or fail."""
    if key not in request:
        raise invalid_request(f"Missing required field: {key}.")
    return request[key]


def require_text(value: Any, field: str) -> str:
    """Require a string that is non-empty after stripping whitespace."""
    if not isinstance(value, str):
        raise invalid_request(f"{field} must be a string.")
    if not value.strip():
        raise invalid_request(f"{field} must be a non-empty string.")
    return value


def optional_text(request: dict[str, Any], key: str) -> str | None:
    """Return a validated text field when present and non-null, else None."""
    value = request.get(key)
    if value is None:
        return None
    return require_text(value, key)


def optional_iso_date(request: dict[str, Any], key: str) -> str | None:
    """Return a validated ISO calendar date when present and non-null, else None."""
    value = request.get(key)
    if value is None:
        return None
    return require_iso_date(value, key)


def optional_positive_int(request: dict[str, Any], key: str) -> int | None:
    """Return a strict `int >= 1` when present and non-null, else None.

    Both an omitted key and an explicit `None` mean "not provided", which is how
    an optional TTL says a reservation never expires; any other value must be a
    strict int of at least one.
    """
    value = request.get(key)
    if value is None:
        return None
    return require_positive_int(value, key)


def optional_non_negative_int(request: dict[str, Any], key: str) -> int | None:
    """Return a strict `int >= 0` when present and non-null, else None.

    Both an omitted key and an explicit `None` mean "not provided", which is
    how an optional price falls back to its configured price list entry; any
    other value must be a strict int of at least zero.
    """
    value = request.get(key)
    if value is None:
        return None
    return require_non_negative_int(value, key)


def optional_bool(request: dict[str, Any], key: str, default: bool = False) -> bool:
    """Return a strict bool field when present, else `default`.

    Only `type(value) is bool` is accepted, so `1`, `0`, `"true"` and `None` are
    rejected as malformed input rather than being coerced.
    """
    if key not in request:
        return default
    value = request[key]
    if type(value) is not bool:
        raise invalid_request(f"{key} must be a bool.")
    return value


def require_text_list(value: Any, field: str) -> tuple[str, ...]:
    """Require a non-empty list whose entries are all non-empty strings."""
    if not isinstance(value, list):
        raise invalid_request(f"{field} must be a list.")
    if not value:
        raise invalid_request(f"{field} must contain at least one entry.")
    return tuple(
        require_text(entry, f"{field}[{index}]") for index, entry in enumerate(value)
    )


def require_choice(value: Any, field: str, choices: Sequence[str]) -> str:
    """Require a string drawn from a fixed set of allowed values."""
    if not isinstance(value, str):
        raise invalid_request(f"{field} must be a string.")
    if value not in choices:
        raise invalid_request(f"{field} must be one of: {', '.join(choices)}.")
    return value


def optional_choice(
    request: dict[str, Any], key: str, choices: Sequence[str]
) -> str | None:
    """Return a validated choice when present and non-null, else None.

    Both an omitted key and an explicit `None` mean "not provided", which is
    how an optional policy override falls back to its configured default; any
    other value must be one of `choices`.
    """
    value = request.get(key)
    if value is None:
        return None
    return require_choice(value, key, choices)


def require_int(value: Any, field: str) -> int:
    """Require a strict Python int (rejects bool, float, str, None)."""
    if type(value) is not int:
        raise invalid_request(f"{field} must be an int.")
    return value


def require_positive_int(value: Any, field: str) -> int:
    """Require a strict int strictly greater than zero."""
    number = require_int(value, field)
    if number <= 0:
        raise invalid_request(f"{field} must be greater than zero.")
    return number


def require_non_zero_int(value: Any, field: str) -> int:
    """Require a strict int that is either positive or negative, never zero."""
    number = require_int(value, field)
    if number == 0:
        raise invalid_request(f"{field} must be non-zero.")
    return number


def require_non_negative_int(value: Any, field: str) -> int:
    """Require a strict int greater than or equal to zero."""
    number = require_int(value, field)
    if number < 0:
        raise invalid_request(f"{field} must be zero or greater.")
    return number


def require_iso_date(value: Any, field: str) -> str:
    """Require a strict 10-character ISO calendar date in `YYYY-MM-DD` form.

    Calendar `date` does the parsing so impossible dates such as `2026-02-30`
    are rejected, and the round-trip comparison pins the canonical rendering
    (rejecting week dates or any other 10-character ISO variant).
    """
    if not isinstance(value, str):
        raise invalid_request(f"{field} must be a string.")
    if len(value) != 10:
        raise invalid_request(f"{field} must be a YYYY-MM-DD date.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise invalid_request(f"{field} must be a valid YYYY-MM-DD date.") from None
    if parsed.isoformat() != value:
        raise invalid_request(f"{field} must be a valid YYYY-MM-DD date.")
    return value
