"""Append-only, gap-free event outbox and its read-side settlement summary.

Every state- or money-changing transition appends exactly one event carrying
the next sequence number, so the log never carries gaps.  Outbox reads and the
per-store settlement summary are derived purely from those events.
"""

from .validation import (
    DomainError,
    optional_int_field,
    require_int_field,
    require_str_field,
)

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


def single_sku_id(sku_ids):
    """The one SKU shared by every item, or ``None`` when they differ."""
    unique = set(sku_ids)
    return unique.pop() if len(unique) == 1 else None


def po_sku_id(po):
    """The single SKU a PO carries, or ``None`` when its lines span several."""
    return single_sku_id(line["sku_id"] for line in po["lines"])


def details_sku_id(details):
    """The single SKU a set of supplier-aware line details touches."""
    return single_sku_id(detail["sku_id"] for detail in details)


def emit_po_event(
    outbox, event_type, po, sku_id, quantity_each, amount, entity_id=None
):
    """Append a PO-scoped event carrying the PO's store and DC."""
    return outbox.emit(
        event_type,
        po["po_id"] if entity_id is None else entity_id,
        store_id=po["store_id"],
        dc_id=po["dc_id"],
        sku_id=sku_id,
        quantity_each=quantity_each,
        amount=amount,
    )


def emit_goods_received(outbox, po, quantity_each):
    """Append the ``GOODS_RECEIVED`` event for a PO delivered to its store."""
    return emit_po_event(
        outbox,
        EVENT_GOODS_RECEIVED,
        po,
        po_sku_id(po),
        quantity_each,
        po["total_cost"],
    )


def emit_rma_event(outbox, event_type, rma):
    """Append an RMA-scoped event carrying the RMA's quantity and total credit."""
    return outbox.emit(
        event_type,
        rma["rma_id"],
        store_id=rma["store_id"],
        dc_id=rma["dc_id"],
        sku_id=rma["sku_id"],
        quantity_each=rma["quantity_each"],
        amount=rma["total_credit"],
    )


class EventOutbox:
    """Append-only event log with strictly gap-free sequence numbers."""

    def __init__(self):
        self._events = []
        self._acked_seq = 0

    def emit(
        self,
        event_type,
        entity_id,
        store_id=None,
        dc_id=None,
        sku_id=None,
        quantity_each=0,
        amount=0,
    ):
        """Append one event under the next sequence number; return a copy."""
        event = {
            "seq": len(self._events) + 1,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "amount": amount,
        }
        self._events.append(event)
        return dict(event)

    def last_seq(self):
        """Sequence number of the newest event, or ``0`` when the log is empty."""
        return len(self._events)

    def acked_seq(self):
        """Highest acknowledged sequence number."""
        return self._acked_seq

    def ack(self, seq):
        """Advance the acknowledged watermark to ``seq`` and return it."""
        if not self._acked_seq <= seq <= self.last_seq():
            raise DomainError(
                "SEQ_OUT_OF_RANGE",
                f"seq {seq} must be between acked_seq {self._acked_seq} and "
                f"last_seq {self.last_seq()}",
            )
        self._acked_seq = seq
        return self._acked_seq

    def events_after(self, after_seq, limit):
        """Events with ``seq > after_seq``, ascending, at most ``limit`` of them."""
        # Sequences are contiguous from 1, so a seq maps to index ``seq - 1``.
        return [dict(event) for event in self._events[after_seq : after_seq + limit]]

    def events_for_store(self, store_id):
        """Every event attributable to ``store_id``, in sequence order."""
        return [event for event in self._events if event["store_id"] == store_id]


def _sum_amount(events, event_type):
    """Total ``amount`` of the ``event_type`` events in ``events``."""
    return sum(
        event["amount"] for event in events if event["event_type"] == event_type
    )


class OutboxService:
    """Outbox reads, acknowledgement and the per-store settlement summary."""

    def __init__(self, master_data, outbox):
        self._master = master_data
        self._outbox = outbox

    def get_outbox(self, request):
        after_seq = optional_int_field(request, "after_seq", default=0, minimum=0)
        limit = optional_int_field(request, "limit", default=100, minimum=1)
        return {
            "events": self._outbox.events_after(after_seq, limit),
            "last_seq": self._outbox.last_seq(),
            "acked_seq": self._outbox.acked_seq(),
        }

    def ack_outbox(self, request):
        seq = require_int_field(request, "seq")
        return {"acked_seq": self._outbox.ack(seq)}

    def get_settlement(self, request):
        store_id = require_str_field(request, "store_id")
        self._master.require_store(store_id)
        events = self._outbox.events_for_store(store_id)
        dispatched_cost = _sum_amount(events, EVENT_PO_DISPATCHED)
        rma_credits = _sum_amount(events, EVENT_RMA_DISPOSED)
        discrepancy_credits = _sum_amount(events, EVENT_DISCREPANCY_RECORDED)
        return {
            "store_id": store_id,
            "dispatched_cost": dispatched_cost,
            "rma_credits": rma_credits,
            "discrepancy_credits": discrepancy_credits,
            "net_payable": dispatched_cost - rma_credits - discrepancy_credits,
        }
