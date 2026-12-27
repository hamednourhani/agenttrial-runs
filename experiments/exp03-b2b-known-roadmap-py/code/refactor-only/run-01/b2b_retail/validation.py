"""Shared validation helpers enforcing the system-wide input invariants.

Every operation funnels its inputs through these helpers so that strict
integral checks and non-empty string checks stay consistent everywhere.
"""

import re
from datetime import date

_ISO_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class DomainError(Exception):
    """Raised when a request violates a domain or validation rule."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def require_field(request, key):
    """Return ``request[key]`` or fail when the key is absent."""
    if key not in request:
        raise DomainError("MISSING_FIELD", f"Missing required field '{key}'")
    return request[key]


def require_non_empty_str(value, name):
    """Accept only strings with non-whitespace content; return the stripped value."""
    if not isinstance(value, str) or not value.strip():
        raise DomainError("INVALID_STRING", f"{name} must be a non-empty string")
    return value.strip()


def require_str_field(request, key):
    """Read ``request[key]`` and validate it as a non-empty string."""
    return require_non_empty_str(require_field(request, key), key)


def require_int(value, name, minimum=None):
    """Accept only strict Python ints (never bool/float/str/None)."""
    if type(value) is not int:
        raise DomainError("INVALID_INTEGER", f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise DomainError("INVALID_RANGE", f"{name} must be >= {minimum}")
    return value


def require_int_field(request, key, minimum=None):
    """Read ``request[key]`` and validate it as a strict integral value."""
    return require_int(require_field(request, key), key, minimum=minimum)


def optional_int_field(request, key, default, minimum=None):
    """Read an optional strict-integral field, falling back to ``default``."""
    if key not in request:
        return default
    return require_int(request[key], key, minimum=minimum)


def require_bool(value, name):
    """Accept only strict Python bools (never 0/1/strings/None)."""
    if type(value) is not bool:
        raise DomainError("INVALID_TYPE", f"{name} must be a boolean")
    return value


def optional_bool_field(request, key, default=False):
    """Read an optional strict-bool field, falling back to ``default`` when absent."""
    if key not in request:
        return default
    return require_bool(request[key], key)


def optional_str_field(request, key):
    """Read an optional string field; a missing key or ``None`` yields ``None``."""
    value = request.get(key)
    if value is None:
        return None
    return require_non_empty_str(value, key)


def require_iso_date(value, name):
    """Accept only a strict ``YYYY-MM-DD`` calendar date string."""
    if not isinstance(value, str) or _ISO_DATE_PATTERN.fullmatch(value) is None:
        raise DomainError(
            "INVALID_DATE", f"{name} must be an ISO date formatted as 'YYYY-MM-DD'"
        )
    year, month, day = (int(part) for part in value.split("-"))
    try:
        date(year, month, day)
    except ValueError:
        raise DomainError(
            "INVALID_DATE", f"{name} '{value}' is not a real calendar date"
        ) from None
    return value


def require_iso_date_field(request, key):
    """Read ``request[key]`` and validate it as a strict ISO calendar date."""
    return require_iso_date(require_field(request, key), key)


def optional_iso_date_field(request, key):
    """Read an optional ISO date; a missing key or ``None`` yields ``None``."""
    value = request.get(key)
    if value is None:
        return None
    return require_iso_date(value, key)


def require_one_of(value, allowed, name):
    """Validate that ``value`` is one of the ``allowed`` literals."""
    if not isinstance(value, str) or value not in allowed:
        choices = ", ".join(allowed)
        raise DomainError("INVALID_VALUE", f"{name} must be one of: {choices}")
    return value


def require_dict(value, name):
    """Validate that ``value`` is a mapping."""
    if not isinstance(value, dict):
        raise DomainError("INVALID_TYPE", f"{name} must be an object")
    return value


def require_unique(mapping, key, label, code):
    """Reject a key that is already present in ``mapping``."""
    if key in mapping:
        raise DomainError(code, f"{label} '{key}' already exists")


def require_lookup(mapping, key, label, code="NOT_FOUND"):
    """Return the registered entity or fail with ``code``."""
    entity = mapping.get(key)
    if entity is None:
        raise DomainError(code, f"{label} '{key}' is not registered")
    return entity
