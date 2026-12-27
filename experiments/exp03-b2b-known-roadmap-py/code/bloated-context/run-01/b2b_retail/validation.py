"""Shared strict input validation helpers.

Every operation validates through these helpers so that integral-value and
string rules stay identical across the whole system.

Module Attributes:
    VALID_UNITS (tuple[str, ...]): Accepted unit-of-measure names.
    VALID_TIERS (tuple[str, ...]): Accepted store tier names.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from b2b_retail.responses import DomainError

VALID_UNITS = ("EACH", "CASE", "PALLET")
VALID_TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")

_ISO_DATE_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def require_non_empty_str(value: Any, field: str) -> str:
    """Require a string that is non-empty after stripping whitespace.

    Args:
        value (Any): Raw value to validate.
        field (str): Field name used in the error message.

    Returns:
        str: The original, unmodified string value.

    Raises:
        DomainError: If the value is not a non-empty string.
    """
    if not isinstance(value, str) or not value.strip():
        raise DomainError("VALIDATION_ERROR", f"{field} must be a non-empty string.")
    return value


def require_int(value: Any, field: str, minimum: int | None = None) -> int:
    """Require a strict Python ``int`` optionally bounded below.

    Booleans and floats are rejected even when numerically integral.

    Args:
        value (Any): Raw value to validate.
        field (str): Field name used in the error message.
        minimum (int | None): Inclusive lower bound when provided.

    Returns:
        int: The validated integer value.

    Raises:
        DomainError: If the value is not a strict int or violates ``minimum``.
    """
    if type(value) is not int:
        raise DomainError("VALIDATION_ERROR", f"{field} must be an integral int.")
    if minimum is not None and value < minimum:
        raise DomainError("VALIDATION_ERROR", f"{field} must be >= {minimum}.")
    return value


def require_non_zero_int(value: Any, field: str) -> int:
    """Require a strict Python ``int`` that is not zero.

    Args:
        value (Any): Raw value to validate.
        field (str): Field name used in the error message.

    Returns:
        int: The validated non-zero integer.

    Raises:
        DomainError: If the value is not a strict int or equals zero.
    """
    number = require_int(value, field)
    if number == 0:
        raise DomainError("VALIDATION_ERROR", f"{field} must be non-zero.")
    return number


def require_bool(value: Any, field: str) -> bool:
    """Require a strict Python ``bool``.

    Integers such as ``0`` and ``1`` are rejected because only ``bool``
    instances are accepted (``type(value) is bool``).

    Args:
        value (Any): Raw value to validate.
        field (str): Field name used in the error message.

    Returns:
        bool: The validated boolean value.

    Raises:
        DomainError: If the value is not a strict bool.
    """
    if type(value) is not bool:
        raise DomainError("VALIDATION_ERROR", f"{field} must be a bool.")
    return value


def require_iso_date(value: Any, field: str) -> str:
    """Require a strict ten character ISO calendar date string.

    Only the ``YYYY-MM-DD`` shape is accepted and the value must be a real
    calendar day, so shapes such as ``2026-02-30`` or non-string values fail.

    Args:
        value (Any): Raw value to validate.
        field (str): Field name used in the error message.

    Returns:
        str: The original, unmodified date string.

    Raises:
        DomainError: If the value is not a valid ``YYYY-MM-DD`` date string.
    """
    if not isinstance(value, str) or _ISO_DATE_PATTERN.match(value) is None:
        raise DomainError("VALIDATION_ERROR", f"{field} must be a YYYY-MM-DD date string.")
    if not _is_calendar_date(value):
        raise DomainError("VALIDATION_ERROR", f"{field} is not a valid calendar date: {value}.")
    return value


def _is_calendar_date(value: str) -> bool:
    """Report whether a ``YYYY-MM-DD`` shaped string is a real calendar day.

    Args:
        value (str): Date string already matching the ``YYYY-MM-DD`` shape.

    Returns:
        bool: ``True`` when the string parses as an ISO calendar date.

    Raises:
        None.
    """
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def require_choice(value: Any, field: str, choices: tuple[str, ...]) -> str:
    """Require a string belonging to a fixed set of allowed values.

    Args:
        value (Any): Raw value to validate.
        field (str): Field name used in the error message.
        choices (tuple[str, ...]): Allowed values.

    Returns:
        str: The validated choice value.

    Raises:
        DomainError: If the value is not one of ``choices``.
    """
    if not isinstance(value, str) or value not in choices:
        allowed = ", ".join(choices)
        raise DomainError("VALIDATION_ERROR", f"{field} must be one of: {allowed}.")
    return value
