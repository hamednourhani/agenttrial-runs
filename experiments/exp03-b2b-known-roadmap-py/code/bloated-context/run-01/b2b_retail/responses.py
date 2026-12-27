"""Response envelope builders and the domain error type.

Keeps the success/failure envelope shape in exactly one place so routing and
operations never hand-roll envelope dictionaries.

Module Attributes:
    DomainError: Exception raised by operations to abort with a structured error.
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """A business-rule violation carrying a stable short error code."""

    def __init__(self, code: str, message: str) -> None:
        """Store the error code and reason.

        Args:
            code (str): Stable short error code.
            message (str): Human readable failure reason.

        Returns:
            None.

        Raises:
            None.
        """
        super().__init__(message)
        self.code = code
        self.message = message


def ok(data: dict[str, Any]) -> dict[str, Any]:
    """Wrap operation data in the success envelope.

    Args:
        data (dict[str, Any]): Payload produced by the operation.

    Returns:
        dict[str, Any]: Success envelope with the payload.

    Raises:
        None.
    """
    return {"ok": True, "data": data}


def err(code: str, message: str) -> dict[str, Any]:
    """Wrap a failure in the error envelope.

    Args:
        code (str): Stable short error code.
        message (str): Human readable failure reason.

    Returns:
        dict[str, Any]: Failure envelope describing the error.

    Raises:
        None.
    """
    return {"ok": False, "error": {"code": code, "message": message}}
