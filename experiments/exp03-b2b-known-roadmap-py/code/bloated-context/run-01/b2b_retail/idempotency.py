"""Idempotency cache shared by event driven operations.

Successful payloads are stored under both the event identifier and the
idempotency key, so a replay repeating either identifier returns the exact
original response with zero additional side effects.
"""

from __future__ import annotations

import copy
from typing import Any


class IdempotencyCache:
    """Stores successful event payloads under two identifiers."""

    def __init__(self) -> None:
        """Create an empty idempotency cache.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._by_event: dict[str, dict[str, Any]] = {}
        self._by_key: dict[str, dict[str, Any]] = {}

    def find(self, event_id: str, idempotency_key: str) -> dict[str, Any] | None:
        """Look up a previously succeeded response.

        Args:
            event_id (str): Event identifier of the incoming call.
            idempotency_key (str): Idempotency key of the incoming call.

        Returns:
            dict[str, Any] | None: Cached success payload when already handled.

        Raises:
            None.
        """
        cached = self._by_event.get(event_id)
        if cached is None:
            cached = self._by_key.get(idempotency_key)
        return copy.deepcopy(cached) if cached is not None else None

    def remember(self, event_id: str, idempotency_key: str, payload: dict[str, Any]) -> None:
        """Cache a successful payload under both identifiers.

        Args:
            event_id (str): Event identifier of the handled call.
            idempotency_key (str): Idempotency key of the handled call.
            payload (dict[str, Any]): Success payload to replay later.

        Returns:
            None.

        Raises:
            None.
        """
        self._by_event[event_id] = copy.deepcopy(payload)
        self._by_key[idempotency_key] = copy.deepcopy(payload)
