"""Single source of truth for request field validation."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Sequence

from .errors import DomainError

_ISO_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def require_non_empty_text(value: Any, label: str) -> str:
    """Return ``value``, which must be a string with non-whitespace content."""
    if type(value) is not str or not value.strip():
        raise DomainError(
            "VALIDATION", f"'{label}' must be a non-empty string."
        )
    return value


def require_non_empty_str(request: dict[str, Any], key: str) -> str:
    """Return the field value, which must be a string with non-whitespace content."""
    return require_non_empty_text(request.get(key), key)


def optional_non_empty_str(request: dict[str, Any], key: str) -> str | None:
    """Return the field value, or ``None`` when the field is absent or ``None``.

    A present-but-invalid value (wrong type, blank string) still fails.
    """
    value = request.get(key)
    if value is None:
        return None
    return require_non_empty_text(value, key)


def bool_field(request: dict[str, Any], key: str, *, default: bool) -> bool:
    """Return the field value, which must be a strict ``bool`` when present.

    An absent key yields ``default``; a present value of any other type
    (including ``None``, ``int`` and ``str``) fails.
    """
    if key not in request:
        return default
    value = request[key]
    if type(value) is not bool:
        raise DomainError("VALIDATION", f"'{key}' must be a boolean.")
    return value


def _strict_int_value(value: Any, key: str) -> int:
    """Return ``value``, which must be a strict ``int`` (``bool`` is rejected)."""
    if type(value) is not int:
        raise DomainError("VALIDATION", f"'{key}' must be an integer.")
    return value


def _at_least(value: int, key: str, minimum: int) -> int:
    """Return ``value``, which must be at least ``minimum``."""
    if value < minimum:
        raise DomainError("VALIDATION", f"'{key}' must be >= {minimum}.")
    return value


def strict_int(request: dict[str, Any], key: str) -> int:
    """Return the field value, which must be a strict ``int`` (``bool`` is rejected)."""
    return _strict_int_value(request.get(key), key)


def require_int(
    request: dict[str, Any], key: str, *, minimum: int
) -> int:
    """Return the field value, which must be a strict ``int`` of at least ``minimum``."""
    return _at_least(_strict_int_value(request.get(key), key), key, minimum)


def optional_int(
    request: dict[str, Any], key: str, *, minimum: int
) -> int | None:
    """Return the field value, or ``None`` when the field is absent or ``None``.

    A present value must be a strict ``int`` (``bool``, ``float``, ``str`` all
    fail) of at least ``minimum``.
    """
    value = request.get(key)
    if value is None:
        return None
    return _at_least(_strict_int_value(value, key), key, minimum)


def require_non_zero_int(request: dict[str, Any], key: str) -> int:
    """Return the field value, which must be a strict, non-zero ``int``."""
    value = strict_int(request, key)
    if value == 0:
        raise DomainError("VALIDATION", f"'{key}' must be non-zero.")
    return value


def require_choice(
    request: dict[str, Any], key: str, choices: Sequence[str]
) -> str:
    """Return the field value, which must be one of the allowed ``choices``."""
    value = require_non_empty_str(request, key)
    if value not in choices:
        raise DomainError(
            "VALIDATION", f"'{key}' must be one of {list(choices)}."
        )
    return value


def optional_choice(
    request: dict[str, Any],
    key: str,
    choices: Sequence[str],
    *,
    default: str | None = None,
) -> str | None:
    """Return the field value, or ``default`` when the field is absent or ``None``.

    A present value must be one of the allowed ``choices`` (a wrong type or an
    unlisted value still fails).
    """
    if request.get(key) is None:
        return default
    return require_choice(request, key, choices)


def iso_date_text(value: Any, label: str) -> str:
    """Return ``value``, which must be a strict ``YYYY-MM-DD`` calendar date.

    The value is stored verbatim; only its shape (exactly ten characters, ASCII
    digits and dashes) and its calendar validity are inspected.
    """
    if type(value) is not str or _ISO_DATE_PATTERN.fullmatch(value) is None:
        raise DomainError(
            "VALIDATION", f"'{label}' must be an ISO calendar date (YYYY-MM-DD)."
        )
    try:
        date.fromisoformat(value)
    except ValueError:
        raise DomainError(
            "VALIDATION", f"'{label}' is not a real calendar date: '{value}'."
        ) from None
    return value


def require_iso_date(request: dict[str, Any], key: str) -> str:
    """Return the field value, which must be a strict ``YYYY-MM-DD`` calendar date."""
    return iso_date_text(request.get(key), key)


def optional_iso_date(request: dict[str, Any], key: str) -> str | None:
    """Return the field value, or ``None`` when the field is absent or ``None``.

    A present-but-invalid value (wrong type, malformed or impossible date) still
    fails.
    """
    value = request.get(key)
    if value is None:
        return None
    return iso_date_text(value, key)
