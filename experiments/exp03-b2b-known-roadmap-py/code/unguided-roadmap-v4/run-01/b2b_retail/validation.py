"""Shared validation helpers enforcing the strict contract rules."""

import datetime
import re

from .errors import DomainError

VALID_UNITS = ("EACH", "CASE", "PALLET")

_ISO_DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def is_strict_int(value):
    """True only for genuine Python ``int`` values (never ``bool``)."""
    return type(value) is int


def is_nonempty_str(value):
    return isinstance(value, str) and value.strip() != ""


def require_str(source, key, label=None):
    """Return the stripped value of ``source[key]`` as a non-empty string."""
    name = label or key
    value = source.get(key)
    if not isinstance(value, str) or value.strip() == "":
        raise DomainError("VALIDATION_ERROR", f"{name} must be a non-empty string")
    return value.strip()


def optional_supplier_id(source, key="supplier_id", label=None):
    """Return a stripped supplier id, or ``None`` when omitted / explicitly null."""
    name = label or key
    if key not in source or source.get(key) is None:
        return None
    value = source.get(key)
    if not is_nonempty_str(value):
        raise DomainError("VALIDATION_ERROR", f"{name} must be a non-empty string")
    return value.strip()


def require_int(source, key, label=None, minimum=None, exclusive_minimum=None):
    """Return ``source[key]`` after asserting it is a strict int within bounds."""
    name = label or key
    value = source.get(key)
    if not is_strict_int(value):
        raise DomainError("VALIDATION_ERROR", f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise DomainError("VALIDATION_ERROR", f"{name} must be >= {minimum}")
    if exclusive_minimum is not None and value <= exclusive_minimum:
        raise DomainError("VALIDATION_ERROR", f"{name} must be > {exclusive_minimum}")
    return value


def require_positive_int(source, key, label=None):
    """Return ``source[key]`` after asserting it is a strict int greater than 0."""
    return require_int(source, key, label=label, exclusive_minimum=0)


def require_unit(source, key="unit", label=None):
    """Return ``source[key]`` after asserting it is a supported UOM code."""
    name = label or key
    value = source.get(key)
    if not isinstance(value, str) or value not in VALID_UNITS:
        raise DomainError(
            "VALIDATION_ERROR",
            f"{name} must be one of {', '.join(VALID_UNITS)}",
        )
    return value


def is_valid_iso_date(value):
    """True only for strict 10-character ``YYYY-MM-DD`` calendar dates."""
    if type(value) is not str or not _ISO_DATE_RE.match(value):
        return False
    try:
        datetime.date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        return False
    return True


def require_date(source, key, label=None):
    """Return ``source[key]`` after asserting it is a strict ISO date string."""
    name = label or key
    value = source.get(key)
    if not is_valid_iso_date(value):
        raise DomainError(
            "VALIDATION_ERROR", f"{name} must be a valid ISO date (YYYY-MM-DD)"
        )
    return value


def _as_date(iso_date):
    return datetime.date(
        int(iso_date[0:4]), int(iso_date[5:7]), int(iso_date[8:10])
    )


def optional_ttl_expiry(source, clock, key="ttl_days"):
    """Return the ISO expiry date implied by an optional ``ttl_days`` value.

    ``None`` (omitted or explicit null) means the reservation never expires.
    Otherwise ``ttl_days`` must be a strict ``int >= 1`` and the business clock
    must already be set.
    """
    value = source.get(key)
    if key not in source or value is None:
        return None
    if type(value) is not int or value < 1:
        raise DomainError("VALIDATION_ERROR", f"{key} must be an integer >= 1")
    if clock is None or clock.now is None:
        raise DomainError(
            "CLOCK_NOT_SET",
            f"business clock must be set before using {key}",
        )
    return (_as_date(clock.now) + datetime.timedelta(days=value)).isoformat()


def resolve_as_of_date(source, clock=None, key="as_of_date", required=True):
    """Resolve an optional ``as_of_date`` against the business clock.

    Explicit values always win. When omitted / null the current business clock
    date is used; when both are unset the request is rejected (or ``None`` is
    returned when ``required`` is ``False``).
    """
    value = source.get(key)
    if value is None:
        if clock is not None and clock.now is not None:
            return clock.now
        if required:
            raise DomainError(
                "VALIDATION_ERROR",
                f"{key} is required when the business clock is unset",
            )
        return None
    return require_date(source, key)
