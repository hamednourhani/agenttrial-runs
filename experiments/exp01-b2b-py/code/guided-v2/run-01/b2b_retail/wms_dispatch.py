"""Idempotent ingestion of WMS dispatch notifications.

A dispatch notification reports that the goods of a ``RESERVED`` purchase order
left the DC: every PO line moves from ``DC:<dc>:RESERVED`` into ``IN_TRANSIT``
and the PO becomes ``DISPATCHED``. A ``STAGED`` cross-dock order dispatches the
same way, except its lines move out of ``DC:<dc>:OUTBOUND_STAGING``.

A dispatch may also arrive after an early store receipt has put the PO in
``RECEIPT_PENDING_DISPATCH``. The shipment must then match the one named by
that pending receipt, and both ledger legs are booked in one atomic batch:
``DC:<dc>:RESERVED`` -> ``IN_TRANSIT`` followed by ``IN_TRANSIT`` ->
``STORE:<store_id>:ON_HAND``, so final balances converge with the normal order.

WMS retries the same notification, so ingestion is idempotent on both
``event_id`` and ``idempotency_key``: an exact replay of the recorded
``po_id``/``shipment_id`` returns the original event, while any other reuse of
a known identifier is an ``IDEMPOTENCY_CONFLICT``.

Only ``RESERVED``, ``STAGED`` and ``RECEIPT_PENDING_DISPATCH`` orders can be
dispatched, so a new event targeting a ``CANCELLED`` or ``EXPIRED`` order is
rejected with ``INVALID_STATE`` and zero ledger effect; a replay of an already
recorded event still returns the cached event before any PO lookup.

A FEFO order's lots travel with its goods: every dispatched reservation moves
that lot from reserved into in-transit, and a settled pending receipt moves it
on into the store's on-hand stock.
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
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotBook
from .models import CauseRef
from .outbox import EVENT_PO_DISPATCHED, EventOutbox
from .purchase_orders import (
    PO_STATUS_DELIVERED,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    assert_shipment_matches,
    order_total_each,
    record_order_event,
)
from .store_receipts import receipt_movements
from .validation import optional_iso_date, require_non_empty_str


def dispatch_movement_id(event_id: str, line_index: int) -> str:
    """Return the deterministic, per-line ledger movement id of a dispatch event."""
    return f"DISPATCH:{event_id}:{line_index}"


def dispatch_source_bucket(order: PurchaseOrder) -> str:
    """Return the bucket a dispatch of ``order`` debits.

    A ``STAGED`` cross-dock order ships from the DC's outbound staging bucket;
    every other dispatchable order ships from the DC's reserved bucket.
    """
    if order.status == PO_STATUS_STAGED:
        return dc_outbound_staging_bucket(order.dc_id)
    return dc_reserved_bucket(order.dc_id)


def dispatch_movements(
    order: PurchaseOrder, event_id: str, *, occurred_at: str | None
) -> tuple[MovementDraft, ...]:
    """Return the source-bucket -> ``IN_TRANSIT`` legs of a dispatch."""
    source_bucket = dispatch_source_bucket(order)
    cause_ref = CauseRef(op="ingest_wms_dispatch", id=order.po_id)
    return tuple(
        MovementDraft(
            movement_id=dispatch_movement_id(event_id, index),
            from_bucket=source_bucket,
            to_bucket=IN_TRANSIT_BUCKET,
            sku_id=line.sku_id,
            quantity_each=line.quantity_each,
            occurred_at=occurred_at,
            cause_ref=cause_ref,
        )
        for index, line in enumerate(order.lines)
    )


@dataclass(frozen=True)
class WmsDispatchDraft:
    """Validated ``ingest_wms_dispatch`` request fields.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class DispatchEvent:
    """An immutable record of one succeeded WMS dispatch notification."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    dc_id: str
    status: str
    total_dispatched_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "idempotency_key": self.idempotency_key,
            "po_id": self.po_id,
            "shipment_id": self.shipment_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_dispatched_each": self.total_dispatched_each,
        }


def parse_wms_dispatch(request: dict[str, Any]) -> WmsDispatchDraft:
    """Validate the field shapes of an ``ingest_wms_dispatch`` request."""
    return WmsDispatchDraft(
        event_id=require_non_empty_str(request, "event_id"),
        idempotency_key=require_non_empty_str(request, "idempotency_key"),
        po_id=require_non_empty_str(request, "po_id"),
        shipment_id=require_non_empty_str(request, "shipment_id"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class WmsDispatchService:
    """Ingests dispatch notifications idempotently, moving reserved or staged stock in transit."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        lots: LotBook,
        events: IdempotencyRegistry[DispatchEvent],
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._lots = lots
        self._events = events
        self._clock = clock
        self._outbox = outbox

    def ingest(self, draft: WmsDispatchDraft) -> DispatchEvent:
        """Replay the original event for a known key, else dispatch the PO."""
        recorded = self._events.replay_or_none(draft)
        if recorded is not None:
            return recorded
        order = self._orders.get(draft.po_id)
        if order.status in (PO_STATUS_RESERVED, PO_STATUS_STAGED):
            return self._dispatch(order, draft)
        if order.status == PO_STATUS_RECEIPT_PENDING_DISPATCH:
            return self._settle_pending_receipt(order, draft)
        raise DomainError(
            "INVALID_STATE",
            f"Purchase order '{order.po_id}' cannot be dispatched "
            f"from status '{order.status}'.",
        )

    def _dispatch(
        self, order: PurchaseOrder, draft: WmsDispatchDraft
    ) -> DispatchEvent:
        """Move a ``RESERVED`` or ``STAGED`` PO's lines into ``IN_TRANSIT``."""
        self._ledger.record_all(
            dispatch_movements(
                order,
                draft.event_id,
                occurred_at=self._occurred_at(draft),
            )
        )
        self._lots.apply(self._lots.dispatched(order.lot_reservations))
        dispatched = order.with_dispatch(draft.shipment_id)
        self._orders.replace(dispatched)
        return self._record(dispatched, draft, status=PO_STATUS_DISPATCHED)

    def _settle_pending_receipt(
        self, order: PurchaseOrder, draft: WmsDispatchDraft
    ) -> DispatchEvent:
        """Book dispatch and receipt legs together for a receipt that arrived early."""
        assert_shipment_matches(order, draft.shipment_id)
        pending_event_id = order.pending_receipt_event_id
        if pending_event_id is None:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{order.po_id}' has no pending receipt.",
            )
        occurred_at = self._occurred_at(draft)
        self._ledger.record_all(
            dispatch_movements(order, draft.event_id, occurred_at=occurred_at)
            + receipt_movements(
                order,
                pending_event_id,
                occurred_at=occurred_at,
                cause_ref=CauseRef(op="ingest_wms_dispatch", id=order.po_id),
            )
        )
        self._lots.apply(self._lots.dispatched(order.lot_reservations))
        self._lots.apply(self._lots.stored(order.store_id, order.lot_reservations))
        delivered = order.with_delivered()
        self._orders.replace(delivered)
        return self._record(delivered, draft, status=PO_STATUS_DELIVERED)

    def _occurred_at(self, draft: WmsDispatchDraft) -> str | None:
        """Return the business date the dispatch's movements are booked at."""
        return self._clock.date_or_clock(draft.occurred_at)

    def _record(
        self, order: PurchaseOrder, draft: WmsDispatchDraft, *, status: str
    ) -> DispatchEvent:
        """Register and return the dispatch event for ``order``."""
        event = DispatchEvent(
            event_id=draft.event_id,
            idempotency_key=draft.idempotency_key,
            po_id=order.po_id,
            shipment_id=draft.shipment_id,
            dc_id=order.dc_id,
            status=status,
            total_dispatched_each=order_total_each(order),
        )
        self._events.add(event)
        record_order_event(
            self._outbox,
            EVENT_PO_DISPATCHED,
            order,
            quantity_each=event.total_dispatched_each,
            amount=order.total_cost,
        )
        return event
