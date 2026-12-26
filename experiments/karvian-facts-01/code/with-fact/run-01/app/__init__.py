"""The ``app`` package: Karvian Postal Convention question answering.

Usage::

    from app import create_system

    system = create_system()
    system.handle({"op": "ask", "question": "q1"})
    # -> {"ok": True, "data": {"answer": "tessel"}}
"""

from __future__ import annotations

from .system import PostalSystem, create_system

__all__ = ["PostalSystem", "create_system"]
