"""Request envelope translation and operation dispatch.

This is the single error boundary: it validates the request frame (a dict with a
string `op`), dispatches to the registered handler and translates every
`DomainError` into the canonical failure envelope, so no other module ever
builds a response envelope or spells out an error code.
"""

from __future__ import annotations

from typing import Any, Callable

from b2b_retail.errors import VALIDATION, DomainError

Handler = Callable[[dict[str, Any]], dict[str, Any]]


def ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def err(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


class SystemFacade:
    """Single error boundary: validates the request, dispatches, wraps results."""

    def __init__(self, handlers: dict[str, Handler]) -> None:
        self._handlers = dict(handlers)

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return err(VALIDATION, "Request must be a dict.")
        op = request.get("op")
        if not isinstance(op, str):
            return err(VALIDATION, "op must be a string.")
        handler = self._handlers.get(op)
        if handler is None:
            return err(VALIDATION, f"Unknown op: {op}")
        try:
            return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - defensive boundary
            # `handle` never raises: an unexpected failure is still a rejected
            # request, so it leaves through the same envelope.
            return err(VALIDATION, f"Request could not be processed: {exc}")
