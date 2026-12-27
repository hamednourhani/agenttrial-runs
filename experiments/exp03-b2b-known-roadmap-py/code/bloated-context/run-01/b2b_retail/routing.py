"""Request routing and the single error boundary of the system.

Translates every incoming request into either a success or an error envelope
without ever letting an exception escape ``SystemFacade.handle``.

Module Attributes:
    Handler: Callable signature of a registered operation handler.
"""

from __future__ import annotations

from typing import Any, Callable

from b2b_retail.responses import DomainError, err, ok

Handler = Callable[[dict[str, Any]], dict[str, Any]]


class SystemFacade:
    """Dispatches requests to registered handlers inside one error boundary."""

    def __init__(self, handlers: dict[str, Handler]) -> None:
        """Store the operation handler registry.

        Args:
            handlers (dict[str, Handler]): Mapping of operation name to handler.

        Returns:
            None.

        Raises:
            None.
        """
        self._handlers = dict(handlers)

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """Validate, dispatch, and envelope a single request.

        Args:
            request (dict[str, Any]): Incoming request containing an ``op`` key.

        Returns:
            dict[str, Any]: Success or failure envelope for the request.

        Raises:
            None.
        """
        if not isinstance(request, dict):
            return err("INVALID_REQUEST", "Request must be a dict.")
        handler = self._resolve(request.get("op"))
        if handler is None:
            return err("UNKNOWN_OP", f"Unknown op: {request.get('op')!r}")
        try:
            return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - defensive boundary
            return err("INTERNAL_ERROR", str(exc))

    def _resolve(self, op: Any) -> Handler | None:
        """Look up a handler for an operation name.

        Args:
            op (Any): Raw operation name taken from the request.

        Returns:
            Handler | None: Registered handler or ``None`` when unknown.

        Raises:
            None.
        """
        if not isinstance(op, str):
            return None
        return self._handlers.get(op)
