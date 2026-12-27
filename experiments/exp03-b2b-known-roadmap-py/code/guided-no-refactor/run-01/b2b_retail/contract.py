"""Public request/response contract: error type, envelopes, and dispatch facade."""

from __future__ import annotations

from typing import Any, Callable

Handler = Callable[[dict[str, Any]], dict[str, Any]]

INVALID_REQUEST = "INVALID_REQUEST"
UNKNOWN_OP = "UNKNOWN_OP"
INTERNAL_ERROR = "INTERNAL_ERROR"


class DomainError(Exception):
    """Domain-level failure translated into an error envelope."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def ok(data: dict[str, Any]) -> dict[str, Any]:
    """Wrap successful payload data in the success envelope."""
    return {"ok": True, "data": data}


def err(code: str, message: str) -> dict[str, Any]:
    """Wrap a failure in the error envelope."""
    return {"ok": False, "error": {"code": code, "message": message}}


class SystemFacade:
    """Single request validation, dispatch, and error-to-envelope boundary."""

    def __init__(self, handlers: dict[str, Handler]) -> None:
        self._handlers = dict(handlers)

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return err(INVALID_REQUEST, "Request must be a dict.")
        op = request.get("op")
        handler = self._handlers.get(op) if isinstance(op, str) else None
        if handler is None:
            return err(UNKNOWN_OP, f"Unknown op: {op!r}")
        try:
            return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
        except Exception as exc:  # never raise out of handle()
            return err(INTERNAL_ERROR, str(exc))
