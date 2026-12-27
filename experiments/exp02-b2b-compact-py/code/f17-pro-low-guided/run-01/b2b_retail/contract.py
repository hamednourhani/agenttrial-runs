from __future__ import annotations

from typing import Any, Callable

Request = dict[str, Any]
Handler = Callable[[Request], dict[str, Any]]

# --- canonical error codes ------------------------------------------------
# `ERROR_CODES` is the single authoritative set of codes every rejection may
# carry; modules raise `DomainError` with one of these constants.
ERROR_VALIDATION = "VALIDATION"
ERROR_NOT_FOUND = "NOT_FOUND"
ERROR_CONFLICT = "CONFLICT"
ERROR_INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
ERROR_INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT"
ERROR_FROZEN = "FROZEN"
ERROR_FORBIDDEN = "FORBIDDEN"
ERROR_INVALID_STATE = "INVALID_STATE"
ERROR_IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

ERROR_CODES: frozenset[str] = frozenset(
    {
        ERROR_VALIDATION,
        ERROR_NOT_FOUND,
        ERROR_CONFLICT,
        ERROR_INSUFFICIENT_STOCK,
        ERROR_INSUFFICIENT_CREDIT,
        ERROR_FROZEN,
        ERROR_FORBIDDEN,
        ERROR_INVALID_STATE,
        ERROR_IDEMPOTENCY_CONFLICT,
    }
)


class DomainError(Exception):
    """Raised by any domain rule violation; translated to an error envelope.

    `ERROR_CODES` is the one authoritative code set, so a non-canonical code is
    a programming error and is rejected here.
    """

    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"'{code}' is not a canonical error code.")
        super().__init__(message)
        self.code = code
        self.message = message


def ok(data: dict[str, Any]) -> dict[str, Any]:
    """Build a success envelope."""
    return {"ok": True, "data": data}


def err(code: str, message: str) -> dict[str, Any]:
    """Build a failure envelope."""
    return {"ok": False, "error": {"code": code, "message": message}}
