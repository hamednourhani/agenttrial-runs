"""Append-only, gap-free event outbox and the read-side settlement summary.

Every state- or money-changing transition covered by the contract appends one
`OutboxEvent` here with a strictly sequential `seq`. The outbox is the single
source of truth for the settlement summary: `get_settlement` derives every
number from stored events, never from recomputing from other modules' state.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .master_data import MasterData
from .validation import (
    int_field,
    require_int,
    require_non_negative_int,
    require_text,
)

# Event types (the one authoritative list of outbox event names).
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

DEFAULT_AFTER_SEQ = 0
DEFAULT_OUTBOX_LIMIT = 100


@dataclass(frozen=True)
class OutboxEvent:
    """One immutable outbox record."""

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
class SettlementSummary:
    """Read-side settlement position of one store, derived from outbox events."""

    store_id: str
    dispatched_cost: int
    rma_credits: int
    discrepancy_credits: int

    @property
    def net_payable(self) -> int:
        return self.dispatched_cost - self.rma_credits - self.discrepancy_credits

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "dispatched_cost": self.dispatched_cost,
            "rma_credits": self.rma_credits,
            "discrepancy_credits": self.discrepancy_credits,
            "net_payable": self.net_payable,
        }


class EventOutbox:
    """Append-only event log with gap-free sequence numbers and a read cursor."""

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
        """Append one event; `seq` is assigned as `last_seq + 1`, never reused."""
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

    @property
    def last_seq(self) -> int:
        """Sequence number of the newest event (`0` when the outbox is empty)."""
        return len(self._events)

    @property
    def count(self) -> int:
        """Number of stored events (`O(1)`)."""
        return len(self._events)

    @property
    def acked_seq(self) -> int:
        """Highest sequence number acknowledged by a consumer."""
        return self._acked_seq

    def events_after(self, after_seq: int, limit: int) -> list[OutboxEvent]:
        """Events with `seq > after_seq`, ascending, capped at `limit`."""
        matching = [event for event in self._events if event.seq > after_seq]
        return matching[:limit]

    def ack(self, seq: int) -> int:
        """Advance the read cursor monotonically within `[acked_seq, last_seq]`."""
        if not self._acked_seq <= seq <= self.last_seq:
            raise DomainError(
                ERROR_VALIDATION,
                f"'seq' {seq} must be between acked_seq {self._acked_seq} and "
                f"last_seq {self.last_seq}.",
            )
        self._acked_seq = seq
        return self._acked_seq

    def settlement(self, store_id: str) -> SettlementSummary:
        """Settlement summary for `store_id` from its recorded events."""
        totals: dict[str, int] = {
            EVENT_PO_DISPATCHED: 0,
            EVENT_RMA_DISPOSED: 0,
            EVENT_DISCREPANCY_RECORDED: 0,
        }
        for event in self._events:
            if event.store_id == store_id and event.event_type in totals:
                totals[event.event_type] += event.amount
        return SettlementSummary(
            store_id=store_id,
            dispatched_cost=totals[EVENT_PO_DISPATCHED],
            rma_credits=totals[EVENT_RMA_DISPOSED],
            discrepancy_credits=totals[EVENT_DISCREPANCY_RECORDED],
        )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of the event log and the acknowledgement cursor."""
        return copy.deepcopy(
            {"events": self._events, "acked_seq": self._acked_seq}
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace the event log and cursor with a fresh deep copy."""
        state = copy.deepcopy(snapshot)
        self._events = state["events"]
        self._acked_seq = state["acked_seq"]


class OutboxService:
    """Read-side outbox access, acknowledgement, and per-store settlement."""

    def __init__(self, *, outbox: EventOutbox, master_data: MasterData) -> None:
        self._outbox = outbox
        self._master = master_data

    def get_outbox(self, *, after_seq: int, limit: int) -> dict[str, Any]:
        events = self._outbox.events_after(after_seq, limit)
        return {
            "events": [event.to_dict() for event in events],
            "last_seq": self._outbox.last_seq,
            "acked_seq": self._outbox.acked_seq,
        }

    def ack_outbox(self, *, seq: int) -> dict[str, Any]:
        return {"acked_seq": self._outbox.ack(seq)}

    def settlement(self, store_id: str) -> dict[str, Any]:
        self._master.require_store(store_id)
        return self._outbox.settlement(store_id).to_dict()


# --- operation handlers ---------------------------------------------------


def _get_outbox(service: OutboxService, request: Request) -> dict[str, Any]:
    return service.get_outbox(
        after_seq=int_field(
            request,
            "after_seq",
            default=DEFAULT_AFTER_SEQ,
            validate=require_non_negative_int,
        ),
        limit=int_field(request, "limit", default=DEFAULT_OUTBOX_LIMIT),
    )


def _ack_outbox(service: OutboxService, request: Request) -> dict[str, Any]:
    return service.ack_outbox(seq=require_int(request.get("seq"), "seq"))


def _get_settlement(service: OutboxService, request: Request) -> dict[str, Any]:
    return service.settlement(require_text(request.get("store_id"), "store_id"))


def handlers(service: OutboxService) -> dict[str, Handler]:
    return {
        "get_outbox": lambda request: _get_outbox(service, request),
        "ack_outbox": lambda request: _ack_outbox(service, request),
        "get_settlement": lambda request: _get_settlement(service, request),
    }
