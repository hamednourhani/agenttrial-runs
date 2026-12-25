"""Append-only, gap-free event outbox plus the read-side settlement summary.

Every state- or money-changing transition appends exactly one immutable
`OutboxEvent` with the next sequential number (1, 2, 3, ...) so no gap can ever
appear. `EventOutbox` alone owns that log and the acknowledged cursor; the
services that own a transition append to it, and `OutboxService` serves the two
read operations (`get_outbox`, `get_settlement`) plus the `ack_outbox` cursor
move. The settlement summary is derived from the events themselves, so the
outbox stays the single source of truth for what a store was charged and
credited.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from b2b_retail.errors import invalid_request
from b2b_retail.master_data import MasterData

# Event types: one owner (this module) for every name appended to the outbox.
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

# The `get_outbox` paging defaults, applied when the request omits a field.
DEFAULT_AFTER_SEQ = 0
DEFAULT_LIMIT = 100


def single_sku_id(sku_ids: Iterable[str]) -> str | None:
    """Return the one SKU an event concerns, or None when the set is ambiguous.

    A multi-line PO can carry several SKUs while an outbox event holds a single
    `sku_id`, so a SKU is only reported when every line agrees on it.
    """
    distinct = tuple(dict.fromkeys(sku_ids))
    if len(distinct) == 1:
        return distinct[0]
    return None


@dataclass(frozen=True)
class OutboxEvent:
    """One immutable event in the append-only outbox."""

    seq: int
    event_type: str
    entity_id: str
    store_id: str | None
    dc_id: str | None
    sku_id: str | None
    quantity_each: int
    amount: int

    def to_dict(self) -> dict[str, Any]:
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
class OutboxPage:
    """One page of events plus the outbox's high-water marks."""

    events: tuple[OutboxEvent, ...]
    last_seq: int
    acked_seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "events": [event.to_dict() for event in self.events],
            "last_seq": self.last_seq,
            "acked_seq": self.acked_seq,
        }


@dataclass(frozen=True)
class SettlementSummary:
    """A store's settlement position, derived from its outbox events."""

    store_id: str
    dispatched_cost: int
    rma_credits: int
    discrepancy_credits: int
    net_payable: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "dispatched_cost": self.dispatched_cost,
            "rma_credits": self.rma_credits,
            "discrepancy_credits": self.discrepancy_credits,
            "net_payable": self.net_payable,
        }


class EventOutbox:
    """Owns the append-only event log and the acknowledged sequence cursor."""

    def __init__(self) -> None:
        self._events: list[OutboxEvent] = []
        self._acked_seq = 0

    def append(
        self,
        *,
        event_type: str,
        entity_id: str,
        store_id: str | None = None,
        dc_id: str | None = None,
        sku_id: str | None = None,
        quantity_each: int = 0,
        amount: int = 0,
    ) -> OutboxEvent:
        """Append one event under the next sequential `seq` and return it."""
        event = OutboxEvent(
            seq=len(self._events) + 1,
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

    def count(self) -> int:
        """Return how many events the outbox holds, in O(1)."""
        return len(self._events)

    def last_seq(self) -> int:
        """Return the `seq` of the newest event, or 0 while the outbox is empty.

        The log is gap-free and starts at 1, so the newest `seq` is exactly the
        number of events held.
        """
        return self.count()

    def acked_seq(self) -> int:
        """Return the highest `seq` acknowledged so far."""
        return self._acked_seq

    def events_after(self, after_seq: int, limit: int) -> tuple[OutboxEvent, ...]:
        """Return events with `seq > after_seq` in ascending order, capped at `limit`."""
        page = [event for event in self._events if event.seq > after_seq]
        return tuple(page[:limit])

    def events_for_store(self, store_id: str) -> tuple[OutboxEvent, ...]:
        """Return every event raised against `store_id`, in `seq` order."""
        return tuple(
            event for event in self._events if event.store_id == store_id
        )

    def ack(self, seq: int) -> int:
        """Move the acknowledged cursor to `seq`, which may never move back."""
        if seq < self._acked_seq or seq > self.last_seq():
            raise invalid_request(
                f"seq must be between {self._acked_seq} and {self.last_seq()}."
            )
        self._acked_seq = seq
        return self._acked_seq


class OutboxService:
    """Serves the outbox page, the acknowledgement cursor and the settlement."""

    def __init__(self, *, master_data: MasterData, outbox: EventOutbox) -> None:
        self._master_data = master_data
        self._outbox = outbox

    def get_outbox(
        self, after_seq: int = DEFAULT_AFTER_SEQ, limit: int = DEFAULT_LIMIT
    ) -> OutboxPage:
        """Return the events after `after_seq`, in `seq` order, capped at `limit`."""
        return OutboxPage(
            events=self._outbox.events_after(after_seq, limit),
            last_seq=self._outbox.last_seq(),
            acked_seq=self._outbox.acked_seq(),
        )

    def ack_outbox(self, seq: int) -> int:
        """Acknowledge every event up to `seq` and return the new cursor."""
        return self._outbox.ack(seq)

    def get_settlement(self, store_id: str) -> SettlementSummary:
        """Summarize a registered store's dispatched cost and credits."""
        store = self._master_data.require_store(store_id)
        events = self._outbox.events_for_store(store.store_id)
        dispatched_cost = _amount_for(events, EVENT_PO_DISPATCHED)
        rma_credits = _amount_for(events, EVENT_RMA_DISPOSED)
        discrepancy_credits = _amount_for(events, EVENT_DISCREPANCY_RECORDED)
        return SettlementSummary(
            store_id=store.store_id,
            dispatched_cost=dispatched_cost,
            rma_credits=rma_credits,
            discrepancy_credits=discrepancy_credits,
            net_payable=dispatched_cost - rma_credits - discrepancy_credits,
        )


def _amount_for(events: Iterable[OutboxEvent], event_type: str) -> int:
    """Sum the `amount` of every event of one type."""
    return sum(event.amount for event in events if event.event_type == event_type)
