"""Response envelope builders and the single request/error boundary."""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .errors import DomainError
from .permissions import Authorizer

Handler = Callable[[dict[str, Any]], dict[str, Any]]


def ok(data: dict[str, Any]) -> dict[str, Any]:
    """Build a success envelope."""
    return {"ok": True, "data": data}


def err(code: str, message: str) -> dict[str, Any]:
    """Build a failure envelope."""
    return {"ok": False, "error": {"code": code, "message": message}}


class SystemFacade:
    """Dispatches requests to registered handlers and never raises."""

    def __init__(
        self, handlers: Mapping[str, Handler], authorizer: Authorizer
    ) -> None:
        self._handlers: dict[str, Handler] = dict(handlers)
        self._authorizer = authorizer

    def register(self, op: str, handler: Handler) -> None:
        """Register one operation's handler (composition root only).

        Needed for an operation that must dispatch through this facade, such as
        ``submit_batch``, which executes its inner requests via ``handle``.
        """
        self._handlers[op] = handler

    def handle(self, request: Any) -> dict[str, Any]:
        """Handle one request, always returning a response envelope."""
        if not isinstance(request, dict):
            return err("VALIDATION", "Request must be a dict.")
        op = request.get("op")
        handler = self._handlers.get(op) if isinstance(op, str) else None
        if handler is None:
            return err("VALIDATION", f"Unknown op: {op!r}")
        try:
            self._authorizer.authorize(op, request)
            return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - defensive envelope guard
            return err("INTERNAL_ERROR", f"Unexpected failure: {exc}")
