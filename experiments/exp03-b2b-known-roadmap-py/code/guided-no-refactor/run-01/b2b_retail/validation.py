"""Shared request field validation primitives (strict integral values, text, enums)."""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping, Sequence

from .contract import DomainError

INVALID_ARGUMENT = "INVALID_ARGUMENT"
INVALID_INTEGER = "INVALID_INTEGER"

_ISO_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ISO_DATE_LENGTH = 10


def require_non_empty_text(request: Mapping[str, Any], key: str) -> str:
    """Return a string field that is non-empty after stripping whitespace."""
    value = request.get(key)
    if not isinstance(value, str) or not value.strip():
        raise DomainError(INVALID_ARGUMENT, f"'{key}' must be a non-empty string.")
    return value


def optional_non_empty_text(request: Mapping[str, Any], key: str) -> str | None:
    """Return a non-empty string field, or None when absent or explicitly None."""
    value = request.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DomainError(INVALID_ARGUMENT, f"'{key}' must be a non-empty string.")
    return value


def require_strict_int(request: Mapping[str, Any], key: str, *, min_value: int | None = None) -> int:
    """Return an integral field, accepting only Python int (never bool/float/str)."""
    value = request.get(key)
    if type(value) is not int:
        raise DomainError(INVALID_INTEGER, f"'{key}' must be an integer.")
    if min_value is not None and value < min_value:
        raise DomainError(INVALID_INTEGER, f"'{key}' must be >= {min_value}.")
    return value


def require_positive_int(request: Mapping[str, Any], key: str) -> int:
    """Return an integral field that must be strictly greater than zero."""
    return require_strict_int(request, key, min_value=1)


def optional_positive_int(request: Mapping[str, Any], key: str) -> int | None:
    """Return a strictly-positive integral field, or None when absent or explicitly None."""
    value = request.get(key)
    if value is None:
        return None
    if type(value) is not int:
        raise DomainError(INVALID_INTEGER, f"'{key}' must be an integer.")
    if value < 1:
        raise DomainError(INVALID_INTEGER, f"'{key}' must be >= 1.")
    return value


def optional_strict_int(
    request: Mapping[str, Any],
    key: str,
    *,
    default: int,
    min_value: int | None = None,
) -> int:
    """Return an integral field, or `default` when absent or explicitly None.

    Only Python `int` is accepted (never `bool`/`float`/`str`).
    """
    value = request.get(key)
    if value is None:
        return default
    if type(value) is not int:
        raise DomainError(INVALID_INTEGER, f"'{key}' must be an integer.")
    if min_value is not None and value < min_value:
        raise DomainError(INVALID_INTEGER, f"'{key}' must be >= {min_value}.")
    return value


def optional_strict_bool(request: Mapping[str, Any], key: str, *, default: bool = False) -> bool:
    """Return a boolean flag that must be strictly `bool` when present in the request."""
    if key not in request:
        return default
    value = request[key]
    if type(value) is not bool:
        raise DomainError(INVALID_ARGUMENT, f"'{key}' must be a boolean.")
    return value


def require_enum(request: Mapping[str, Any], key: str, allowed: Sequence[str]) -> str:
    """Return a string field restricted to a fixed set of values."""
    value = request.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise DomainError(INVALID_ARGUMENT, f"'{key}' must be one of {', '.join(allowed)}.")
    return value


def require_list(request: Mapping[str, Any], key: str) -> list[Any]:
    """Return a list field."""
    value = request.get(key)
    if not isinstance(value, list):
        raise DomainError(INVALID_ARGUMENT, f"'{key}' must be a list.")
    return value


def require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    """Return a nested dict field."""
    if not isinstance(value, dict):
        raise DomainError(INVALID_ARGUMENT, f"'{label}' must be a dict.")
    return value


def parse_iso_date(value: str, label: str) -> str:
    """Validate a strict 10-character `YYYY-MM-DD` calendar date and return it unchanged."""
    if len(value) != ISO_DATE_LENGTH or _ISO_DATE_PATTERN.fullmatch(value) is None:
        raise DomainError(
            INVALID_ARGUMENT, f"'{label}' must be an ISO calendar date 'YYYY-MM-DD'."
        )
    try:
        date.fromisoformat(value)
    except ValueError:
        raise DomainError(
            INVALID_ARGUMENT, f"'{label}' is not a valid calendar date: '{value}'."
        ) from None
    return value


def require_iso_date(request: Mapping[str, Any], key: str) -> str:
    """Return a required strict ISO calendar date field."""
    value = request.get(key)
    if not isinstance(value, str):
        raise DomainError(
            INVALID_ARGUMENT, f"'{key}' must be an ISO calendar date 'YYYY-MM-DD'."
        )
    return parse_iso_date(value, key)


def optional_iso_date(request: Mapping[str, Any], key: str) -> str | None:
    """Return a strict ISO calendar date field, or None when absent or explicitly None."""
    value = request.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise DomainError(
            INVALID_ARGUMENT, f"'{key}' must be an ISO calendar date 'YYYY-MM-DD'."
        )
    return parse_iso_date(value, key)
