"""Append-only, gap-free event outbox.

Every successful state- or money-changing transition appends exactly one event
with a strictly sequential ``seq`` (``1, 2, 3, ...``). Failed calls and
replayed idempotent requests append nothing. The outbox is the single source
of truth for the read-side settlement summary (see :mod:`b2b_retail.settlement`).
"""

from copy import deepcopy

from .errors import DomainError
from .validation import get_optional_strict_int, get_strict_int

# --- Event type vocabulary --------------------------------------------------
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

DEFAULT_OUTBOX_LIMIT = 100


# --- Publishing helpers -----------------------------------------------------
def append_event(
    state,
    event_type,
    entity_id,
    store_id=None,
    dc_id=None,
    sku_id=None,
    quantity_each=0,
    amount=0,
):
    """Append one event with the next sequential ``seq`` (gap-free)."""
    seq = state.outbox_seq + 1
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
    state.outbox_events.append(event)
    state.outbox_seq = seq
    return event


def lines_sku_id(lines):
    """The SKU of a single-line PO, or ``None`` when the PO has 0/many lines."""
    if lines and len(lines) == 1:
        return lines[0]["sku_id"]
    return None


def po_sku_id(po):
    """The SKU of *po*'s lines when it has exactly one, else ``None``."""
    return lines_sku_id(po.get("lines"))


def emit_po_event(state, event_type, po_id, po, quantity_each, amount):
    """Append a PO-scoped event carrying the PO's store/DC and single SKU."""
    return append_event(
        state,
        event_type,
        po_id,
        store_id=po.get("store_id"),
        dc_id=po.get("dc_id"),
        sku_id=po_sku_id(po),
        quantity_each=quantity_each,
        amount=amount,
    )


# --- Operations -------------------------------------------------------------
def op_get_outbox(state, request):
    """Read events after ``after_seq`` in ascending ``seq`` order (capped)."""
    after_seq = get_optional_strict_int(request, "after_seq", 0)
    if after_seq < 0:
        raise DomainError("INVALID_ARGUMENT", "after_seq must be >= 0")
    limit = get_optional_strict_int(request, "limit", DEFAULT_OUTBOX_LIMIT)
    if limit < 1:
        raise DomainError("INVALID_ARGUMENT", "limit must be >= 1")

    events = []
    for event in state.outbox_events:
        if event["seq"] <= after_seq:
            continue
        if len(events) >= limit:
            break
        events.append(deepcopy(event))
    return {
        "events": events,
        "last_seq": state.outbox_seq,
        "acked_seq": state.outbox_acked_seq,
    }


def op_ack_outbox(state, request):
    """Advance the consumer acknowledgement watermark (ADMIN/SYSTEM only)."""
    seq = get_strict_int(request, "seq")
    last_seq = state.outbox_seq
    acked_seq = state.outbox_acked_seq
    if seq < acked_seq or seq > last_seq:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"seq must satisfy acked_seq <= seq <= last_seq "
            f"(acked_seq={acked_seq}, last_seq={last_seq})",
        )
    state.outbox_acked_seq = seq
    return {"acked_seq": state.outbox_acked_seq}
