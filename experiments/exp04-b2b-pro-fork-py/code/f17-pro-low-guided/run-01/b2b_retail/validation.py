from __future__ import annotations

from typing import Any, Mapping

from .contract import ERROR_VALIDATION, DomainError


def require_text(value: Any, field: str) -> str:
    """Accept only a string that is non-empty after stripping whitespace."""
    if type(value) is not str:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a string.")
    text = value.strip()
    if not text:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a non-empty string.")
    return text


def require_int(value: Any, field: str) -> int:
    """Accept only a strict Python int (rejects bool, float, str, None)."""
    if type(value) is not int:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a strict integer.")
    return value


def require_positive_int(value: Any, field: str) -> int:
    """Accept a strict int strictly greater than zero."""
    number = require_int(value, field)
    if number <= 0:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be greater than 0.")
    return number


def require_non_negative_int(value: Any, field: str) -> int:
    """Accept a strict int greater than or equal to zero."""
    number = require_int(value, field)
    if number < 0:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be greater than or equal to 0.")
    return number


def require_non_zero_int(value: Any, field: str) -> int:
    """Accept a strict int that is either positive or negative, but never zero."""
    number = require_int(value, field)
    if number == 0:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must not be zero.")
    return number


def require_strict_bool(value: Any, field: str) -> bool:
    """Accept only a Python bool (rejects ints, strings, None)."""
    if type(value) is not bool:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a boolean.")
    return value


def require_currency(value: Any, field: str) -> str:
    """Accept only a non-empty, uppercase currency code string."""
    if type(value) is not str:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a string.")
    if not value:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a non-empty string.")
    if not value.isupper():
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be an uppercase string.")
    return value


def require_choice(value: Any, field: str, allowed: tuple[str, ...]) -> str:
    """Accept only one of the exact allowed string values."""
    if type(value) is not str or value not in allowed:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be one of {list(allowed)}.")
    return value


def require_list(value: Any, field: str) -> list[Any]:
    """Accept only a plain list."""
    if type(value) is not list:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a list.")
    return value


def require_mapping(value: Any, field: str) -> dict[str, Any]:
    """Accept only a plain dict."""
    if type(value) is not dict:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a dict.")
    return value


def optional_text(request: Mapping[str, Any], field: str) -> str | None:
    """Treat a missing or `None` field as absent; otherwise require non-empty text."""
    value = request.get(field)
    if value is None:
        return None
    return require_text(value, field)


def optional_positive_int(request: Mapping[str, Any], field: str) -> int | None:
    """Treat a missing or `None` field as absent; otherwise require a positive strict int."""
    value = request.get(field)
    if value is None:
        return None
    return require_positive_int(value, field)


def optional_non_negative_int(request: Mapping[str, Any], field: str) -> int | None:
    """Treat a missing or `None` field as absent; otherwise require a non-negative strict int."""
    value = request.get(field)
    if value is None:
        return None
    return require_non_negative_int(value, field)


def optional_choice(
    request: Mapping[str, Any], field: str, allowed: tuple[str, ...]
) -> str | None:
    """Treat a missing or `None` field as absent; otherwise require one of `allowed`."""
    value = request.get(field)
    if value is None:
        return None
    return require_choice(value, field, allowed)


def optional_bool(request: Mapping[str, Any], field: str, *, default: bool) -> bool:
    """Use `default` when the key is absent; otherwise require a strict bool."""
    if field not in request:
        return default
    return require_strict_bool(request[field], field)
