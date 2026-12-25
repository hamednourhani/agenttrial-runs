"""Idempotent ingestion of store receipts, in or out of dispatch order.

A store receipt reports that the goods of a ``DISPATCHED`` purchase order
reached the store: every PO line moves from ``IN_TRANSIT`` into the store's
on-hand bucket (``STORE:<store_id>:ON_HAND``) and the PO becomes ``DELIVERED``.

A receipt may also overtake its dispatch. ``IN_TRANSIT`` would go negative if
the receipt were booked first, so an early receipt appends no movement at all:
it is recorded on the PO as a pending receipt (shipment + event id), the PO
becomes ``RECEIPT_PENDING_DISPATCH``, and the operation reports the
``OUT_OF_ORDER_RECEIPT`` anomaly. The later dispatch then books both ledger
legs, so final balances do not depend on arrival order.

Receipts are idempotent on both ``event_id`` and ``idempotency_key``: an exact
replay of the recorded ``po_id``/``shipment_id`` returns the original event,
while any other reuse of a known identifier is an ``IDEMPOTENCY_CONFLICT``.

A FEFO order's lots travel with its goods: delivering one moves every lot
reservation out of in-transit and into that store's on-hand stock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .business_clock import BusinessClock
from .errors import DomainError
from .idempotency import IdempotencyRegistry
from .ledger import (
    IN_TRANSIT_BUCKET,
    MovementDraft,
    StockLedger,
    store_on_hand_bucket,
)
from .lots import LotBook
from .models import CauseRef
from .outbox import EVENT_GOODS_RECEIVED, EventOutbox
from .purchase_orders import (
    PO_STATUS_DELIVERED,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
    assert_shipment_matches,
    order_total_each,
    record_order_event,
)
from .validation import optional_iso_date, require_non_empty_str

RECEIPT_ANOMALY_OUT_OF_ORDER = "OUT_OF_ORDER_RECEIPT"


def receipt_movement_id(event_id: str, line_index: int) -> str:
    """Return the deterministic, per-line ledger movement id of a store receipt."""
    return f"RECEIPT:{event_id}:{line_index}"


def receipt_movements(
    order: PurchaseOrder,
    event_id: str,
    *,
    occurred_at: str | None,
    cause_ref: CauseRef | None = None,
) -> tuple[MovementDraft, ...]:
    """Return the ``IN_TRANSIT`` -> store on-hand legs of a receipt for ``order``.

    Every leg is attributed to the order whose goods arrived; a caller that
    booked the receipt for another operation may name its own ``cause_ref``.
    """
    on_hand_bucket = store_on_hand_bucket(order.store_id)
    cause = cause_ref or CauseRef(op="ingest_store_receipt", id=order.po_id)
    return tuple(
        MovementDraft(
            movement_id=receipt_movement_id(event_id, index),
            from_bucket=IN_TRANSIT_BUCKET,
            to_bucket=on_hand_bucket,
            sku_id=line.sku_id,
            quantity_each=line.quantity_each,
            occurred_at=occurred_at,
            cause_ref=cause,
        )
        for index, line in enumerate(order.lines)
    )


@dataclass(frozen=True)
class StoreReceiptDraft:
    """Validated ``ingest_store_receipt`` request fields.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class StoreReceiptEvent:
    """An immutable record of one succeeded store receipt notification."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    store_id: str
    status: str
    total_received_each: int
    anomaly: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "idempotency_key": self.idempotency_key,
            "po_id": self.po_id,
            "shipment_id": self.shipment_id,
            "store_id": self.store_id,
            "status": self.status,
            "total_received_each": self.total_received_each,
            "anomaly": self.anomaly,
        }


def parse_store_receipt(request: dict[str, Any]) -> StoreReceiptDraft:
    """Validate the field shapes of an ``ingest_store_receipt`` request."""
    return StoreReceiptDraft(
        event_id=require_non_empty_str(request, "event_id"),
        idempotency_key=require_non_empty_str(request, "idempotency_key"),
        po_id=require_non_empty_str(request, "po_id"),
        shipment_id=require_non_empty_str(request, "shipment_id"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class StoreReceiptService:
    """Ingests store receipts idempotently, deferring those that beat their dispatch."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        lots: LotBook,
        events: IdempotencyRegistry[StoreReceiptEvent],
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._lots = lots
        self._events = events
        self._clock = clock
        self._outbox = outbox

    def ingest(self, draft: StoreReceiptDraft) -> StoreReceiptEvent:
        """Replay a known receipt, deliver a dispatched PO, or defer an early one."""
        recorded = self._events.replay_or_none(draft)
        if recorded is not None:
            return recorded
        order = self._orders.get(draft.po_id)
        if order.status == PO_STATUS_DISPATCHED:
            return self._deliver(order, draft)
        if order.status == PO_STATUS_RESERVED:
            return self._defer(order, draft)
        raise DomainError(
            "INVALID_STATE",
            f"Purchase order '{order.po_id}' cannot be received "
            f"from status '{order.status}'.",
        )

    def _deliver(
        self, order: PurchaseOrder, draft: StoreReceiptDraft
    ) -> StoreReceiptEvent:
        """Move a dispatched PO's goods from ``IN_TRANSIT`` into store on-hand."""
        assert_shipment_matches(order, draft.shipment_id)
        self._ledger.record_all(
            receipt_movements(
                order,
                draft.event_id,
                occurred_at=self._clock.date_or_clock(draft.occurred_at),
            )
        )
        self._lots.apply(self._lots.stored(order.store_id, order.lot_reservations))
        delivered = order.with_delivered()
        self._orders.replace(delivered)
        record = self._record(
            delivered, draft, status=PO_STATUS_DELIVERED, anomaly=None
        )
        record_order_event(
            self._outbox,
            EVENT_GOODS_RECEIVED,
            delivered,
            quantity_each=order_total_each(delivered),
            amount=delivered.total_cost,
        )
        return record

    def _defer(
        self, order: PurchaseOrder, draft: StoreReceiptDraft
    ) -> StoreReceiptEvent:
        """Park an early receipt on the PO, with zero ledger effect."""
        pending = order.with_pending_receipt(draft.shipment_id, draft.event_id)
        self._orders.replace(pending)
        return self._record(
            pending,
            draft,
            status=PO_STATUS_RECEIPT_PENDING_DISPATCH,
            anomaly=RECEIPT_ANOMALY_OUT_OF_ORDER,
        )

    def _record(
        self,
        order: PurchaseOrder,
        draft: StoreReceiptDraft,
        *,
        status: str,
        anomaly: str | None,
    ) -> StoreReceiptEvent:
        """Register and return the receipt event for ``order``."""
        event = StoreReceiptEvent(
            event_id=draft.event_id,
            idempotency_key=draft.idempotency_key,
            po_id=order.po_id,
            shipment_id=draft.shipment_id,
            store_id=order.store_id,
            status=status,
            total_received_each=order_total_each(order),
            anomaly=anomaly,
        )
        self._events.add(event)
        return event
