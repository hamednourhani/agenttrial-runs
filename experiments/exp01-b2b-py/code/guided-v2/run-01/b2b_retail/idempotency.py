"""Shared idempotency registry for event-ingesting operations.

Every event-ingesting operation (WMS dispatch, store receipt) is retried by its
sender, so succeeded events must be replayable from either of the two
identifiers the sender supplies: ``event_id`` and ``idempotency_key``. This
module is the single owner of that double-keyed lookup and of the replay
conflict rule; failed calls are never registered.

A retry replays the recorded event only when *both* identifiers resolve to the
same recorded event and the request repeats that event's payload (``po_id`` and
``shipment_id``). Any other reuse -- a different payload, a known identifier
paired with a brand-new one, or an ``event_id`` borrowed from one recorded
event while the ``idempotency_key`` belongs to another -- is an
``IDEMPOTENCY_CONFLICT`` with zero state change.
"""

from __future__ import annotations

from typing import Generic, Protocol, TypeVar

from .errors import DomainError


class EventIdentity(Protocol):
    """The identifiers and payload an idempotent event is matched on."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str


EventT = TypeVar("EventT", bound=EventIdentity)


class IdempotencyRegistry(Generic[EventT]):
    """Per-instance registry of succeeded events, double-keyed.

    Every event is registered under both its ``event_id`` and its
    ``idempotency_key``, so either identifier finds it; replaying it is only
    allowed when the request matches the recorded event exactly.
    """

    def __init__(self, label: str) -> None:
        self._label = label
        self._events: dict[str, EventT] = {}

    def replay_or_none(self, request: EventIdentity) -> EventT | None:
        """Return the recorded event ``request`` replays, or ``None`` when it is new.

        Raises ``IDEMPOTENCY_CONFLICT`` when either identifier is already known
        and the request is not an exact replay of one recorded event.
        """
        by_event_id = self._events.get(request.event_id)
        by_idempotency_key = self._events.get(request.idempotency_key)
        if by_event_id is None and by_idempotency_key is None:
            return None
        if by_event_id is not by_idempotency_key:
            raise self._conflict(
                request,
                "its event_id and idempotency_key identify different recorded events",
            )
        recorded = by_event_id
        if (
            recorded.po_id != request.po_id
            or recorded.shipment_id != request.shipment_id
        ):
            raise self._conflict(
                request,
                f"the recorded event names po_id '{recorded.po_id}' and "
                f"shipment_id '{recorded.shipment_id}'",
            )
        return recorded

    def add(self, event: EventT) -> None:
        """Register ``event`` under both of its identifiers."""
        if event.event_id in self._events or event.idempotency_key in self._events:
            raise DomainError(
                "CONFLICT",
                f"{self._label} '{event.event_id}' has already been ingested.",
            )
        self._events[event.event_id] = event
        self._events[event.idempotency_key] = event

    def _conflict(self, request: EventIdentity, detail: str) -> DomainError:
        """Build the conflict raised when a known identifier is reused."""
        return DomainError(
            "IDEMPOTENCY_CONFLICT",
            f"{self._label} replay of event_id '{request.event_id}' / "
            f"idempotency_key '{request.idempotency_key}' conflicts: {detail}.",
        )
