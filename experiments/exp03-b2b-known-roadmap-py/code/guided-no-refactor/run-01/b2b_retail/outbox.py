"""Append-only, gap-free event outbox plus the read-side settlement summary.

Every state- or money-changing transition appends exactly one `OutboxEvent`; sequence
numbers are 1-based and contiguous by construction because `EventOutbox.append` is the
only writer and allocates `len(events) + 1`. Operations that fail (or replay a
remembered idempotent response) never reach their append calls.

`OutboxService` owns the three outbox-facing operations: `get_outbox`, `ack_outbox`,
and the per-store `get_settlement` read derived purely from recorded events.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .contract import DomainError
from .master_data import MasterData
from .purchase_orders import PurchaseOrder, totals_by_sku
from .validation import (
    INVALID_ARGUMENT,
    optional_strict_int,
    require_non_empty_text,
    require_strict_int,
)

PO_RESERVED = "PO_RESERVED"
PO_STAGED = "PO_STAGED"
PO_CANCELLED = "PO_CANCELLED"
PO_AMENDED = "PO_AMENDED"
PO_EXPIRED = "PO_EXPIRED"
PO_DISPATCHED = "PO_DISPATCHED"
GOODS_RECEIVED = "GOODS_RECEIVED"
DISCREPANCY_RECORDED = "DISCREPANCY_RECORDED"
RMA_CREATED = "RMA_CREATED"
RMA_DISPOSED = "RMA_DISPOSED"
SPO_RECEIVED = "SPO_RECEIVED"

DEFAULT_AFTER_SEQ = 0
DEFAULT_LIMIT = 100


@dataclass(frozen=True)
class OutboxEvent:
    """One immutable outbox event; `seq` is 1-based and impossible to skip."""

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


def single_sku_id(sku_ids: Iterable[str]) -> str | None:
    """The one SKU an event covers, or None when it spans several (or none)."""
    unique = set(sku_ids)
    if len(unique) != 1:
        return None
    return next(iter(unique))


class EventOutbox:
    """Per-system append-only event log; the only place events are created."""

    def __init__(self) -> None:
        self._events: list[OutboxEvent] = []
        self._acked_seq = 0

    # --- reads -----------------------------------------------------------

    @property
    def last_seq(self) -> int:
        """Sequence number of the most recent event (`0` while the log is empty)."""
        return len(self._events)

    @property
    def acked_seq(self) -> int:
        """Highest sequence number acknowledged so far."""
        return self._acked_seq

    def events_after(self, after_seq: int, limit: int) -> tuple[OutboxEvent, ...]:
        """Events with `seq > after_seq` in ascending order, capped at `limit`."""
        # Sequences are 1-based and contiguous, so `after_seq` indexes the tail slice.
        return tuple(self._events[after_seq : after_seq + limit])

    def events_for_store(self, store_id: str) -> tuple[OutboxEvent, ...]:
        """Every recorded event attributed to `store_id`, in sequence order."""
        return tuple(event for event in self._events if event.store_id == store_id)

    # --- writes ----------------------------------------------------------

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
        """Append one event with the next contiguous sequence number."""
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

    def append_for_po(
        self,
        event_type: str,
        order: PurchaseOrder,
        *,
        quantity_each: int,
        amount: int,
    ) -> OutboxEvent:
        """Append a PO-scoped event, deriving store/DC/SKU context from the PO."""
        return self.append(
            event_type,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(totals_by_sku(order.lines)),
            quantity_each=quantity_each,
            amount=amount,
        )

    def acknowledge(self, seq: int) -> int:
        """Advance `acked_seq` to `seq`, which must lie in `(acked_seq, last_seq]`."""
        if seq < self._acked_seq or seq > self.last_seq:
            raise DomainError(
                INVALID_ARGUMENT,
                f"'seq' must satisfy {self._acked_seq} <= seq <= {self.last_seq}.",
            )
        self._acked_seq = seq
        return self._acked_seq


def settlement_summary(
    store_id: str, events: tuple[OutboxEvent, ...]
) -> dict[str, Any]:
    """Derive a store's settlement summary from its recorded outbox events."""
    dispatched_cost = sum(
        event.amount for event in events if event.event_type == PO_DISPATCHED
    )
    rma_credits = sum(
        event.amount for event in events if event.event_type == RMA_DISPOSED
    )
    discrepancy_credits = sum(
        event.amount for event in events if event.event_type == DISCREPANCY_RECORDED
    )
    return {
        "store_id": store_id,
        "dispatched_cost": dispatched_cost,
        "rma_credits": rma_credits,
        "discrepancy_credits": discrepancy_credits,
        "net_payable": dispatched_cost - rma_credits - discrepancy_credits,
    }


class OutboxService:
    """Owns `get_outbox`, `ack_outbox`, and `get_settlement`."""

    def __init__(self, outbox: EventOutbox, master: MasterData) -> None:
        self._outbox = outbox
        self._master = master

    def get_outbox(self, request: dict[str, Any]) -> dict[str, Any]:
        after_seq = optional_strict_int(
            request, "after_seq", default=DEFAULT_AFTER_SEQ, min_value=0
        )
        limit = optional_strict_int(
            request, "limit", default=DEFAULT_LIMIT, min_value=1
        )
        events = self._outbox.events_after(after_seq, limit)
        return {
            "events": [event.to_dict() for event in events],
            "last_seq": self._outbox.last_seq,
            "acked_seq": self._outbox.acked_seq,
        }

    def ack_outbox(self, request: dict[str, Any]) -> dict[str, Any]:
        seq = require_strict_int(request, "seq", min_value=0)
        return {"acked_seq": self._outbox.acknowledge(seq)}

    def get_settlement(self, request: dict[str, Any]) -> dict[str, Any]:
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        return settlement_summary(store_id, self._outbox.events_for_store(store_id))
