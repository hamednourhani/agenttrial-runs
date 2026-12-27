"""Append-only, gap-free event outbox plus read-side settlement summary.

Every state- or money-changing transition appends exactly one event with a
strictly sequential ``seq`` (``1, 2, 3, ...``).  Events are appended only
*after* an engine has committed every side effect of a request, so failed
calls and replayed idempotent requests never append anything.

``OutboxService`` exposes the three operations built on top of the log:
``get_outbox``, ``ack_outbox`` and ``get_settlement``.
"""

from copy import deepcopy

from .errors import ApiError, FORBIDDEN, VALIDATION_ERROR
from .permissions import parse_actor
from .validation import (
    optional_strict_int,
    require_non_empty_str,
    require_strict_int,
)

#: Event types appended by the domain engines.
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

#: Actor types permitted to acknowledge outbox events.
ACK_ACTOR_TYPES = ("ADMIN", "SYSTEM")

#: Defaults for ``get_outbox`` paging.
DEFAULT_AFTER_SEQ = 0
DEFAULT_LIMIT = 100


def single_sku_id(lines):
    """The single SKU of ``lines``, or ``None`` for zero or mixed-SKU lines."""
    skus = []
    for line in lines or ():
        sku_id = line.get("sku_id")
        if sku_id not in skus:
            skus.append(sku_id)
    if len(skus) == 1:
        return skus[0]
    return None


def po_event(outbox, event_type, po, quantity_each, amount, entity_id=None):
    """Append a PO-scoped event derived from a live PO dict."""
    return outbox.append(
        event_type,
        po["po_id"] if entity_id is None else entity_id,
        store_id=po.get("store_id"),
        dc_id=po.get("dc_id"),
        sku_id=single_sku_id(po.get("lines")),
        quantity_each=quantity_each,
        amount=amount,
    )


class Outbox:
    """Per-system append-only event log with a monotonic acknowledgement."""

    def __init__(self):
        self._events = []
        self._acked_seq = 0

    # ------------------------------------------------------------- appends
    def append(
        self,
        event_type,
        entity_id,
        store_id=None,
        dc_id=None,
        sku_id=None,
        quantity_each=0,
        amount=0,
    ):
        seq = len(self._events) + 1
        event = {
            "seq": seq,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "amount": amount,
        }
        self._events.append(event)
        return deepcopy(event)

    # ------------------------------------------------------------- lookups
    @property
    def last_seq(self):
        return len(self._events)

    @property
    def acked_seq(self):
        return self._acked_seq

    def events_after(self, after_seq, limit):
        selected = [event for event in self._events if event["seq"] > after_seq]
        return [deepcopy(event) for event in selected[:limit]]

    def events_for_store(self, store_id):
        return [event for event in self._events if event["store_id"] == store_id]

    # ---------------------------------------------------------------- acks
    def acknowledge(self, seq):
        self._acked_seq = seq
        return self._acked_seq


class OutboxService:
    """``get_outbox`` / ``ack_outbox`` / ``get_settlement`` operations."""

    def __init__(self, master, outbox):
        self._master = master
        self._outbox = outbox

    # ------------------------------------------------------------ get_outbox
    def get_outbox(self, request):
        after_seq = optional_strict_int(
            request, "after_seq", DEFAULT_AFTER_SEQ, minimum=0
        )
        limit = optional_strict_int(request, "limit", DEFAULT_LIMIT, minimum=1)
        events = self._outbox.events_after(after_seq, limit)
        return {
            "events": events,
            "last_seq": self._outbox.last_seq,
            "acked_seq": self._outbox.acked_seq,
        }

    # ------------------------------------------------------------ ack_outbox
    def ack_outbox(self, request):
        actor = parse_actor(request)
        if actor["type"] not in ACK_ACTOR_TYPES:
            raise ApiError(
                FORBIDDEN,
                "actor {}:{} is not permitted to perform ack_outbox".format(
                    actor["type"], actor["id"]
                ),
            )
        seq = require_strict_int(request, "seq")
        last_seq = self._outbox.last_seq
        acked_seq = self._outbox.acked_seq
        if seq < acked_seq or seq > last_seq:
            raise ApiError(
                VALIDATION_ERROR,
                "seq {} must satisfy acked_seq {} <= seq <= last_seq {}".format(
                    seq, acked_seq, last_seq
                ),
            )
        return {"acked_seq": self._outbox.acknowledge(seq)}

    # ----------------------------------------------------------- get_settlement
    def get_settlement(self, request):
        store_id = require_non_empty_str(request, "store_id")
        self._master.require_store(store_id)

        dispatched_cost = 0
        rma_credits = 0
        discrepancy_credits = 0
        for event in self._outbox.events_for_store(store_id):
            event_type = event["event_type"]
            if event_type == PO_DISPATCHED:
                dispatched_cost += event["amount"]
            elif event_type == RMA_DISPOSED:
                rma_credits += event["amount"]
            elif event_type == DISCREPANCY_RECORDED:
                discrepancy_credits += event["amount"]
        return {
            "store_id": store_id,
            "dispatched_cost": dispatched_cost,
            "rma_credits": rma_credits,
            "discrepancy_credits": discrepancy_credits,
            "net_payable": dispatched_cost - rma_credits - discrepancy_credits,
        }


__all__ = [
    "DISCREPANCY_RECORDED",
    "GOODS_RECEIVED",
    "Outbox",
    "OutboxService",
    "PO_AMENDED",
    "PO_CANCELLED",
    "PO_DISPATCHED",
    "PO_EXPIRED",
    "PO_RESERVED",
    "PO_STAGED",
    "RMA_CREATED",
    "RMA_DISPOSED",
    "SPO_RECEIVED",
    "po_event",
    "single_sku_id",
]
