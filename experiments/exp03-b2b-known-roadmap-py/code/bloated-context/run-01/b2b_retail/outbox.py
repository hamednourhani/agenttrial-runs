"""Append-only, gap-free event outbox and the settlement read model it feeds.

Every state- or money-changing transition appends exactly one event, so the
outbox is the single ordered history of the system: sequence numbers are
assigned here (``1, 2, 3, ...``) and can never have gaps because only
successful transitions reach ``EventOutbox.append``. Failed and replayed
requests never get that far. The per-store settlement summary is derived purely
by folding events, so the read model cannot drift from the recorded history.

Module Attributes:
    PO_RESERVED (str): Event type of a reserved PO quantity and cost.
    PO_STAGED (str): Event type of cross-docked stock held in staging.
    PO_CANCELLED (str): Event type of a cancelled leaf PO release.
    PO_AMENDED (str): Event type of an amended PO release.
    PO_EXPIRED (str): Event type of a clock-expired PO release.
    PO_DISPATCHED (str): Event type of a WMS dispatch.
    GOODS_RECEIVED (str): Event type of a delivered store receipt.
    DISCREPANCY_RECORDED (str): Event type of a discrepancy receipt.
    RMA_CREATED (str): Event type of a new RMA.
    RMA_DISPOSED (str): Event type of a disposed RMA.
    SPO_RECEIVED (str): Event type of a received supplier PO.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:  # pragma: no cover - typing only, keeps the import graph acyclic
    from b2b_retail.state import SystemState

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


@dataclass(frozen=True)
class EventQuantum:
    """Quantity and monetary amount carried by one outbox event.

    Attributes:
        quantity_each (int): Integral quantity the transition moved, in EACH.
        amount (int): Integral monetary amount the transition moved.
    """

    quantity_each: int
    amount: int


@dataclass(frozen=True)
class EventDraft:
    """Fields of an outbox event known before its sequence number is assigned.

    Attributes:
        event_type (str): One of the module event type constants.
        entity_id (str): Identifier of the entity the transition applies to.
        store_id (str | None): Store the transition belongs to, when any.
        dc_id (str | None): Distribution center the transition touched.
        sku_id (str | None): SKU the transition applies to, when unambiguous.
        quantity_each (int): Integral quantity moved by the transition.
        amount (int): Integral monetary amount moved by the transition.
    """

    event_type: str
    entity_id: str
    store_id: str | None = None
    dc_id: str | None = None
    sku_id: str | None = None
    quantity_each: int = 0
    amount: int = 0

    def sequenced(self, seq: int) -> OutboxEvent:
        """Attach a sequence number and return the complete event.

        Args:
            seq (int): Gap-free sequence number assigned by the outbox.

        Returns:
            OutboxEvent: The immutable sequenced event.

        Raises:
            None.
        """
        return OutboxEvent(
            seq=seq,
            event_type=self.event_type,
            entity_id=self.entity_id,
            store_id=self.store_id,
            dc_id=self.dc_id,
            sku_id=self.sku_id,
            quantity_each=self.quantity_each,
            amount=self.amount,
        )


@dataclass(frozen=True)
class OutboxEvent:
    """One sequenced, immutable outbox event.

    Attributes:
        seq (int): Gap-free sequence number starting at one.
        event_type (str): One of the module event type constants.
        entity_id (str): Identifier of the entity the transition applies to.
        store_id (str | None): Store the transition belongs to, when any.
        dc_id (str | None): Distribution center the transition touched.
        sku_id (str | None): SKU the transition applies to, when unambiguous.
        quantity_each (int): Integral quantity moved by the transition.
        amount (int): Integral monetary amount moved by the transition.
    """

    seq: int
    event_type: str
    entity_id: str
    store_id: str | None
    dc_id: str | None
    sku_id: str | None
    quantity_each: int
    amount: int

    def to_dict(self) -> dict[str, Any]:
        """Render the event as the public outbox payload.

        Args:
            None.

        Returns:
            dict[str, Any]: Event fields in the documented API order.

        Raises:
            None.
        """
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
class PageWindow:
    """Validated paging window of an outbox read.

    Attributes:
        after_seq (int): Exclusive lower bound of the returned events.
        limit (int): Maximum number of events to return.
    """

    after_seq: int
    limit: int


class EventOutbox:
    """Append-only, gap-free event log with a monotonic acknowledgement cursor."""

    def __init__(self) -> None:
        """Create an empty outbox with nothing acknowledged.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._events: list[OutboxEvent] = []
        self._acked_seq = 0

    def append(self, draft: EventDraft) -> OutboxEvent:
        """Append one event and assign it the next sequence number.

        Args:
            draft (EventDraft): Unsequenced event of a successful transition.

        Returns:
            OutboxEvent: The stored event carrying its new sequence number.

        Raises:
            None.
        """
        event = draft.sequenced(len(self._events) + 1)
        self._events.append(event)
        return event

    def last_seq(self) -> int:
        """Report the sequence number of the most recent event.

        Args:
            None.

        Returns:
            int: Last assigned sequence number, zero while the outbox is empty.

        Raises:
            None.
        """
        return len(self._events)

    def acked_seq(self) -> int:
        """Report the highest acknowledged sequence number.

        Args:
            None.

        Returns:
            int: Acknowledged sequence number, zero before the first ack.

        Raises:
            None.
        """
        return self._acked_seq

    def acknowledge(self, seq: int) -> None:
        """Move the acknowledgement cursor forward.

        Args:
            seq (int): Validated sequence number within the stored range.

        Returns:
            None.

        Raises:
            None.
        """
        self._acked_seq = seq

    def page(self, window: PageWindow) -> tuple[OutboxEvent, ...]:
        """Read the events following a cursor, oldest first.

        Args:
            window (PageWindow): Validated cursor and maximum page size.

        Returns:
            tuple[OutboxEvent, ...]: Events with ``seq > after_seq``, capped at
            the window limit.

        Raises:
            None.
        """
        following = (event for event in self._events if event.seq > window.after_seq)
        return tuple(following)[: window.limit]

    def events(self) -> tuple[OutboxEvent, ...]:
        """Read every stored event in sequence order.

        Args:
            None.

        Returns:
            tuple[OutboxEvent, ...]: Immutable snapshot of the whole outbox.

        Raises:
            None.
        """
        return tuple(self._events)


@dataclass(frozen=True)
class SettlementSummary:
    """Settlement read model of one store derived from the outbox.

    Attributes:
        store_id (str): Store the settlement belongs to.
        dispatched_cost (int): Sum of the amounts of dispatched POs.
        rma_credits (int): Sum of the credits of disposed RMAs.
        discrepancy_credits (int): Sum of the recorded discrepancy losses.
        net_payable (int): ``dispatched_cost - rma_credits - discrepancy_credits``.
    """

    store_id: str
    dispatched_cost: int
    rma_credits: int
    discrepancy_credits: int
    net_payable: int

    def to_dict(self) -> dict[str, Any]:
        """Render the summary as the public settlement payload.

        Args:
            None.

        Returns:
            dict[str, Any]: Settlement fields in the documented API order.

        Raises:
            None.
        """
        return {
            "store_id": self.store_id,
            "dispatched_cost": self.dispatched_cost,
            "rma_credits": self.rma_credits,
            "discrepancy_credits": self.discrepancy_credits,
            "net_payable": self.net_payable,
        }


def summarize_settlement(store_id: str, events: Iterable[OutboxEvent]) -> SettlementSummary:
    """Fold the outbox events of one store into its settlement summary.

    Args:
        store_id (str): Registered store whose settlement is derived.
        events (Iterable[OutboxEvent]): Outbox events to fold; events of other
            stores are ignored.

    Returns:
        SettlementSummary: Dispatched cost, RMA and discrepancy credits, and
        the resulting net payable.

    Raises:
        None.
    """
    owned = [event for event in events if event.store_id == store_id]
    dispatched = _total(owned, PO_DISPATCHED)
    rma_credits = _total(owned, RMA_DISPOSED)
    discrepancy_credits = _total(owned, DISCREPANCY_RECORDED)
    return SettlementSummary(
        store_id=store_id,
        dispatched_cost=dispatched,
        rma_credits=rma_credits,
        discrepancy_credits=discrepancy_credits,
        net_payable=dispatched - rma_credits - discrepancy_credits,
    )


def _total(events: list[OutboxEvent], event_type: str) -> int:
    """Sum the amounts of one event type.

    Args:
        events (list[OutboxEvent]): Events of a single store.
        event_type (str): Event type to aggregate.

    Returns:
        int: Integral sum of the matching event amounts.

    Raises:
        None.
    """
    return sum(event.amount for event in events if event.event_type == event_type)


def po_sku(po: dict[str, Any]) -> str | None:
    """Read the SKU a PO event is attributable to.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        str | None: The SKU of a single-line PO, ``None`` when the PO holds
        several lines and no single SKU describes the transition.

    Raises:
        None.
    """
    lines = po["lines"]
    return lines[0]["sku_id"] if len(lines) == 1 else None


def po_quantum(po: dict[str, Any]) -> EventQuantum:
    """Compute the quantity and cost a PO itself carries.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        EventQuantum: Total ordered EACH and the public ``total_cost``.

    Raises:
        None.
    """
    return EventQuantum(
        quantity_each=sum(line["quantity_each"] for line in po["lines"]),
        amount=po["total_cost"],
    )


def record_po_event(
    state: SystemState,
    event_type: str,
    po: dict[str, Any],
    quantum: EventQuantum | None = None,
) -> OutboxEvent:
    """Append one outbox event describing a purchase order transition.

    A transition that moves the PO's own quantity and cost passes no
    ``quantum``; releasing transitions pass the released quantity and refunded
    credit they actually applied.

    Args:
        state (SystemState): Owning system state holding the outbox.
        event_type (str): One of the module event type constants.
        po (dict[str, Any]): Stored purchase order the transition applied to.
        quantum (EventQuantum | None): Explicit quantity and amount, or ``None``
            to use the PO's own totals.

    Returns:
        OutboxEvent: The stored event.

    Raises:
        None.
    """
    facts = po_quantum(po) if quantum is None else quantum
    return state.outbox.append(
        EventDraft(
            event_type=event_type,
            entity_id=po["po_id"],
            store_id=po["store_id"],
            dc_id=po["dc_id"],
            sku_id=po_sku(po),
            quantity_each=facts.quantity_each,
            amount=facts.amount,
        )
    )
