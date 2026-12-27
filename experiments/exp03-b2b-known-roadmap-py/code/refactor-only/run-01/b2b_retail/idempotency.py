"""Shared idempotency cache for event-ingestion operations.

Both WMS dispatch ingestion and store receipt ingestion are idempotent on
either identifier carried by an event, so they share this single log.
"""

import copy


class IdempotencyLog:
    """Caches successful responses by both ``event_id`` and ``idempotency_key``."""

    def __init__(self):
        self._by_event_id = {}
        self._by_key = {}

    def lookup(self, event_id, idempotency_key):
        """Return a copy of the original response, or ``None`` when unseen."""
        cached = self._by_event_id.get(event_id)
        if cached is None:
            cached = self._by_key.get(idempotency_key)
        return None if cached is None else copy.deepcopy(cached)

    def remember(self, event_id, idempotency_key, response):
        """Store a successful response under both identifiers and return it."""
        snapshot = copy.deepcopy(response)
        self._by_event_id[event_id] = snapshot
        self._by_key[idempotency_key] = snapshot
        return copy.deepcopy(snapshot)
