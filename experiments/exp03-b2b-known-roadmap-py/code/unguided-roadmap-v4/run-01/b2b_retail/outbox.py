"""Release 11 - append-only, gap-free event outbox and store settlements.

Every state- or money-changing transition appends exactly one event with a
strictly sequential ``seq`` (``1, 2, 3, ...``).  Failed calls and replayed
idempotent requests never append anything.  The outbox doubles as the source
of truth for the read-side per-store settlement summary.
"""

from .errors import DomainError
from .validation import require_int, require_str

# Event type constants (kept together so downstream modules never operate on
# raw string literals).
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


def sole_sku_id(lines):
    """Return the single SKU of ``lines``, or ``None`` for multi-SKU records."""
    if not lines:
        return None
    sku_ids = []
    for line in lines:
        sku_id = line.get("sku_id")
        if sku_id not in sku_ids:
            sku_ids.append(sku_id)
    if len(sku_ids) == 1:
        return sku_ids[0]
    return None


class Outbox:
    """Append-only event log with a monotonic ack watermark."""

    def __init__(self):
        self.events = []
        self.acked_seq = 0

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    @property
    def last_seq(self):
        return len(self.events)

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
        """Append one event and return it.  ``seq`` is always gap-free."""
        event = {
            "seq": len(self.events) + 1,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": int(quantity_each),
            "amount": int(amount),
        }
        self.events.append(event)
        return event

    # ------------------------------------------------------------------
    # convenience builders for PO-shaped records
    # ------------------------------------------------------------------
    def append_po(
        self,
        event_type,
        po,
        quantity_each,
        amount,
        entity_id=None,
    ):
        lines = po.get("lines") or []
        return self.append(
            event_type,
            entity_id if entity_id is not None else po["po_id"],
            store_id=po.get("store_id"),
            dc_id=po.get("dc_id"),
            sku_id=sole_sku_id(lines),
            quantity_each=quantity_each,
            amount=amount,
        )


def _int_with_default(request, key, default, minimum):
    if key not in request:
        return default
    return require_int(request, key, minimum=minimum)


class OutboxService:
    """Read-side outbox queries, acknowledgement and settlement summaries."""

    def __init__(self, master, outbox):
        self.master = master
        self.outbox = outbox

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def get_outbox(self, request):
        after_seq = _int_with_default(
            request, "after_seq", DEFAULT_AFTER_SEQ, minimum=0
        )
        limit = _int_with_default(
            request, "limit", DEFAULT_LIMIT, minimum=1
        )
        selected = [
            dict(event)
            for event in self.outbox.events
            if event["seq"] > after_seq
        ][:limit]
        return {
            "events": selected,
            "last_seq": self.outbox.last_seq,
            "acked_seq": self.outbox.acked_seq,
        }

    def ack_outbox(self, request):
        seq = require_int(request, "seq")
        last_seq = self.outbox.last_seq
        if seq < self.outbox.acked_seq:
            raise DomainError(
                "VALIDATION_ERROR",
                f"seq must be >= acked_seq {self.outbox.acked_seq}",
            )
        if seq > last_seq:
            raise DomainError(
                "VALIDATION_ERROR", f"seq must be <= last_seq {last_seq}"
            )
        self.outbox.acked_seq = seq
        return {"acked_seq": seq}

    def get_settlement(self, request):
        store_id = require_str(request, "store_id")
        self.master.get_store(store_id)

        dispatched_cost = 0
        rma_credits = 0
        discrepancy_credits = 0
        for event in self.outbox.events:
            if event["store_id"] != store_id:
                continue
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
