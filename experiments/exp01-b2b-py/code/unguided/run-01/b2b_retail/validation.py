"""Validation helpers shared across the B2B retail domain.

All helpers are pure functions with no module-level mutable state.
"""

import datetime
import re

_ISO_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


class DomainError(Exception):
    """Internal error carrying a short machine-readable code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def is_strict_int(value):
    """Return True only for genuine Python ``int`` values (never bool/float)."""
    return type(value) is int


def require_non_empty_str(request, key):
    """Fetch ``request[key]`` and require a non-empty string after stripping.

    Returns the stripped string.
    """
    if key not in request:
        raise DomainError("MISSING_FIELD", "missing required field: %s" % key)
    value = request[key]
    if type(value) is not str:
        raise DomainError("INVALID_TYPE", "field '%s' must be a string" % key)
    stripped = value.strip()
    if not stripped:
        raise DomainError("INVALID_VALUE", "field '%s' must be a non-empty string" % key)
    return stripped


def require_strict_int(request, key, minimum=None, exclusive_minimum=None):
    """Fetch ``request[key]`` and require a strict Python ``int``.

    ``minimum`` enforces ``value >= minimum``.
    ``exclusive_minimum`` enforces ``value > exclusive_minimum``.
    """
    if key not in request:
        raise DomainError("MISSING_FIELD", "missing required field: %s" % key)
    value = request[key]
    if not is_strict_int(value):
        raise DomainError(
            "INVALID_TYPE", "field '%s' must be an integer" % key
        )
    if minimum is not None and value < minimum:
        raise DomainError(
            "INVALID_VALUE", "field '%s' must be >= %d" % (key, minimum)
        )
    if exclusive_minimum is not None and value <= exclusive_minimum:
        raise DomainError(
            "INVALID_VALUE", "field '%s' must be > %d" % (key, exclusive_minimum)
        )
    return value


def require_currency(request, key):
    """Fetch ``request[key]`` and require an uppercase currency code.

    Currency codes must be non-empty strings written in uppercase (``"USD"``,
    ``"EUR"``, ...). Empty, whitespace-only, non-string and non-uppercase
    values are rejected.
    """
    value = require_non_empty_str(request, key)
    if value != value.upper():
        raise DomainError(
            "INVALID_VALUE",
            "field '%s' must be an uppercase currency code" % key,
        )
    return value


def require_iso_date(request, key):
    """Fetch ``request[key]`` and require a strict ``YYYY-MM-DD`` calendar date.

    The value must be exactly 10 characters long, zero-padded, and must name a
    real calendar date (impossible dates such as ``2026-02-30`` are rejected).
    Returns the original string unchanged.
    """
    if key not in request:
        raise DomainError("MISSING_FIELD", "missing required field: %s" % key)
    value = request[key]
    if type(value) is not str:
        raise DomainError("INVALID_TYPE", "field '%s' must be a string" % key)
    if _ISO_DATE_RE.match(value) is None:
        raise DomainError(
            "INVALID_VALUE",
            "field '%s' must be an ISO date in YYYY-MM-DD format" % key,
        )
    try:
        datetime.date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        raise DomainError(
            "INVALID_VALUE",
            "field '%s' is not a valid calendar date: %s" % (key, value),
        )
    return value


def require_enum(request, key, allowed):
    """Fetch ``request[key]`` and require it to be one of ``allowed``."""
    if key not in request:
        raise DomainError("MISSING_FIELD", "missing required field: %s" % key)
    value = request[key]
    if type(value) is not str:
        raise DomainError("INVALID_TYPE", "field '%s' must be a string" % key)
    if value not in allowed:
        raise DomainError(
            "INVALID_VALUE",
            "field '%s' must be one of %s" % (key, ", ".join(allowed)),
        )
    return value
