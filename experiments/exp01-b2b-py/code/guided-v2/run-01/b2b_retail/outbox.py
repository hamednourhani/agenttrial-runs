"""Append-only, gap-free event outbox and the read-side settlement summary.

Every successful state- or money-changing transition appends exactly one
``OutboxEvent`` here, numbered ``1, 2, 3, ...`` with no gaps. Each owning
service appends only after its transition has fully succeeded, so a rejected
request (or an idempotent replay, which returns the cached result before any
work) appends nothing.

The outbox is also the single source of the settlement summary: a store's
``dispatched_cost``, ``rma_credits`` and ``discrepancy_credits`` are summed
from that store's own events, and ``net_payable`` is derived from those three
figures by one formula.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import DomainError
from .validation import optional_int

EVENT_PO_RESERVED = "PO_RESERVED"
EVENT_PO_STAGED = "PO_STAGED"
EVENT_PO_CANCELLED = "PO_CANCELLED"
EVENT_PO_AMENDED = "PO_AMENDED"
EVENT_PO_EXPIRED = "PO_EXPIRED"
EVENT_PO_DISPATCHED = "PO_DISPATCHED"
EVENT_GOODS_RECEIVED = "GOODS_RECEIVED"
EVENT_DISCREPANCY_RECORDED = "DISCREPANCY_RECORDED"
EVENT_RMA_CREATED = "RMA_CREATED"
EVENT_RMA_DISPOSED = "RMA_DISPOSED"
EVENT_SPO_RECEIVED = "SPO_RECEIVED"
EVENT_CYCLE_COUNT_ADJUSTED = "CYCLE_COUNT_ADJUSTED"
EVENT_LOT_RECALLED = "LOT_RECALLED"

#: Default page size of ``get_outbox`` when the request omits ``limit``.
DEFAULT_OUTBOX_LIMIT = 100


@dataclass(frozen=True)
class OutboxEvent:
    """One immutable outbox entry; ``seq`` is assigned by the outbox itself."""

    seq: int
    event_type: str
    entity_id: str
    store_id: str | None
    dc_id: str | None
    sku_id: str | None
    quantity_each: int
    amount: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "entity_id": self.entity_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "amount": self.amount,
        }


@dataclass(frozen=True)
class OutboxQuery:
    """Validated ``get_outbox`` paging request."""

    after_seq: int
    limit: int


@dataclass(frozen=True)
class OutboxPage:
    """One page of outbox events plus the outbox's cursor positions."""

    events: tuple[OutboxEvent, ...]
    last_seq: int
    acked_seq: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "events": [event.as_dict() for event in self.events],
            "last_seq": self.last_seq,
            "acked_seq": self.acked_seq,
        }


@dataclass(frozen=True)
class SettlementSummary:
    """Read-side settlement of one store, derived from that store's events."""

    store_id: str
    dispatched_cost: int
    rma_credits: int
    discrepancy_credits: int

    @property
    def net_payable(self) -> int:
        """Return dispatched cost less RMA and discrepancy credits."""
        return self.dispatched_cost - self.rma_credits - self.discrepancy_credits

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "dispatched_cost": self.dispatched_cost,
            "rma_credits": self.rma_credits,
            "discrepancy_credits": self.discrepancy_credits,
            "net_payable": self.net_payable,
        }


def parse_outbox_query(request: dict[str, Any]) -> OutboxQuery:
    """Validate ``after_seq`` (default 0) and ``limit`` (default 100)."""
    after_seq = optional_int(request, "after_seq", minimum=0)
    limit = optional_int(request, "limit", minimum=1)
    return OutboxQuery(
        after_seq=0 if after_seq is None else after_seq,
        limit=DEFAULT_OUTBOX_LIMIT if limit is None else limit,
    )


class EventOutbox:
    """Per-instance append-only outbox: gap-free sequence, ack cursor, store sums."""

    def __init__(self) -> None:
        self._events: list[OutboxEvent] = []
        self._acked_seq = 0

    @property
    def last_seq(self) -> int:
        """Return the ``seq`` of the most recent event (0 while empty)."""
        return len(self._events)

    @property
    def acked_seq(self) -> int:
        """Return the highest ``seq`` an operator has acknowledged."""
        return self._acked_seq

    def append(
        self,
        event_type: str,
        *,
        entity_id: str,
        store_id: str | None = None,
        dc_id: str | None = None,
        sku_id: str | None = None,
        quantity_each: int = 0,
        amount: int = 0,
    ) -> OutboxEvent:
        """Append one event and return it, numbered one past the current ``last_seq``."""
        event = OutboxEvent(
            seq=self.last_seq + 1,
            event_type=event_type,
            entity_id=entity_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=amount,
        )
        self._events.append(event)
        return event

    def page(self, query: OutboxQuery) -> OutboxPage:
        """Return the events after ``query.after_seq``, ascending, capped at ``limit``."""
        events = tuple(
            event for event in self._events if event.seq > query.after_seq
        )[: query.limit]
        return OutboxPage(
            events=events, last_seq=self.last_seq, acked_seq=self._acked_seq
        )

    def ack(self, seq: int) -> int:
        """Advance the ack cursor to ``seq``; it may not pass ``last_seq`` or go back."""
        if seq < self._acked_seq:
            raise DomainError(
                "VALIDATION",
                f"'seq' must be >= the acknowledged sequence "
                f"{self._acked_seq}.",
            )
        if seq > self.last_seq:
            raise DomainError(
                "VALIDATION",
                f"'seq' must be <= the last sequence {self.last_seq}.",
            )
        self._acked_seq = seq
        return self._acked_seq

    def events_for_store(self, store_id: str) -> tuple[OutboxEvent, ...]:
        """Return every event recorded against ``store_id``, in sequence order."""
        return tuple(
            event for event in self._events if event.store_id == store_id
        )

    def settlement(self, store_id: str) -> SettlementSummary:
        """Derive ``store_id``'s settlement summary from its own events."""
        return SettlementSummary(
            store_id=store_id,
            dispatched_cost=self._amount_total(store_id, EVENT_PO_DISPATCHED),
            rma_credits=self._amount_total(store_id, EVENT_RMA_DISPOSED),
            discrepancy_credits=self._amount_total(
                store_id, EVENT_DISCREPANCY_RECORDED
            ),
        )

    def _amount_total(self, store_id: str, event_type: str) -> int:
        """Sum the ``amount`` of one store's events of one ``event_type``."""
        return sum(
            event.amount
            for event in self.events_for_store(store_id)
            if event.event_type == event_type
        )
