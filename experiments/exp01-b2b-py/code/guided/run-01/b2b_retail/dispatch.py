"""Outbound PO events: idempotent WMS dispatch and store receipt ingestion.

Both events carry an `event_id` and an `idempotency_key` and may arrive in either
order. Whichever arrives first, the PO's stock ends up travelling
`DC:<dc>:RESERVED -> IN_TRANSIT -> STORE:<store>:ON_HAND` (or, for a
cross-docked PO, `DC:<dc>:OUTBOUND_STAGING -> IN_TRANSIT`) and the PO ends up
`DELIVERED`; a receipt that beats its dispatch waits in
`RECEIPT_PENDING_DISPATCH` without touching the ledger, so `IN_TRANSIT` never
goes negative.

Replays are guarded by `EventBook.find`: the same two keys and the same
`(po_id, shipment_id)` payload replay the original result with zero effect,
while reusing either key inconsistently rejects with `IDEMPOTENCY_CONFLICT`
before any state or ledger change.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Generic, Protocol, TypeVar

from b2b_retail.errors import idempotency_conflict, invalid_state, shipment_mismatch
from b2b_retail.ledger import Movement, MovementStamp, StockLedger
from b2b_retail.lots import LotBook
from b2b_retail.outbox import (
    EVENT_GOODS_RECEIVED,
    EVENT_PO_DISPATCHED,
    EventOutbox,
    single_sku_id,
)
from b2b_retail.replenishment import (
    PO_STATUS_DELIVERED,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    line_quantities,
    total_each,
)

# A dispatch starts a reserved PO's shipment, ships an already cross-docked
# (staged) PO from outbound staging, or completes a receipt that arrived first.
# Every other status rejects a new event, so an expired or cancelled PO can
# never be shipped; replaying a remembered event still returns its cached
# result before this check.
DISPATCHABLE_STATUSES: tuple[str, ...] = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
)

# A store receipt either closes a dispatched PO or waits for its dispatch.
RECEIVABLE_STATUSES: tuple[str, ...] = (PO_STATUS_DISPATCHED, PO_STATUS_RESERVED)

# Reported on a receipt that had to wait for its dispatch.
OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"


@dataclass(frozen=True)
class ShipmentEventDraft:
    """A shape-validated shipment event, shared by dispatch and store receipt."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str


@dataclass(frozen=True)
class DispatchResult:
    """The immutable outcome of one successful dispatch event."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    dc_id: str
    status: str
    total_dispatched_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "idempotency_key": self.idempotency_key,
            "po_id": self.po_id,
            "shipment_id": self.shipment_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_dispatched_each": self.total_dispatched_each,
        }


@dataclass(frozen=True)
class StoreReceiptResult:
    """The immutable outcome of one successful store receipt event."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    store_id: str
    status: str
    total_received_each: int
    anomaly: str | None

    def to_dict(self) -> dict[str, Any]:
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


class IdentifiedEvent(Protocol):
    """The keys and payload every remembered event result carries."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str


EventT = TypeVar("EventT", bound=IdentifiedEvent)


class EventBook(Generic[EventT]):
    """Remembers successful events under both of their identifying keys."""

    def __init__(self) -> None:
        self._by_event_id: dict[str, EventT] = {}
        self._by_idempotency_key: dict[str, EventT] = {}

    def find(self, draft: ShipmentEventDraft) -> EventT | None:
        """Return the remembered result of a replay, or None for a new event.

        A replay is only honoured when both identifying keys resolve to the very
        same earlier event *and* the payload (`po_id`, `shipment_id`) matches
        it; replaying a remembered `event_id` or `idempotency_key` with another
        event's key, a brand new key or a different payload is a conflicting
        reuse and raises `IDEMPOTENCY_CONFLICT` before anything can change.
        """
        remembered = self._by_event_id.get(draft.event_id)
        if remembered is None:
            remembered = self._by_idempotency_key.get(draft.idempotency_key)
        if remembered is None:
            return None
        if (
            remembered.event_id != draft.event_id
            or remembered.idempotency_key != draft.idempotency_key
        ):
            raise idempotency_conflict(
                draft.event_id,
                draft.idempotency_key,
                "the event_id and idempotency_key belong to different events.",
            )
        if (
            remembered.po_id != draft.po_id
            or remembered.shipment_id != draft.shipment_id
        ):
            raise idempotency_conflict(
                draft.event_id,
                draft.idempotency_key,
                (
                    f"it was accepted for PO {remembered.po_id} on shipment "
                    f"{remembered.shipment_id}, not PO {draft.po_id} on "
                    f"shipment {draft.shipment_id}."
                ),
            )
        return remembered

    def remember(self, result: EventT) -> EventT:
        """Store a successful result under both its event id and idempotency key."""
        self._by_event_id[result.event_id] = result
        self._by_idempotency_key[result.idempotency_key] = result
        return result


class DispatchEventBook(EventBook[DispatchResult]):
    """Remembers successful dispatches and the shipment each PO was sent on."""

    def __init__(self) -> None:
        super().__init__()
        self._shipments_by_po_id: dict[str, str] = {}

    def remember(self, result: DispatchResult) -> DispatchResult:
        """Remember a dispatch plus the shipment its PO left on."""
        self._shipments_by_po_id[result.po_id] = result.shipment_id
        return super().remember(result)

    def shipment_for(self, po_id: str) -> str | None:
        """Return the shipment `po_id` was dispatched on, or None when it was not."""
        return self._shipments_by_po_id.get(po_id)


class StoreReceiptBook(EventBook[StoreReceiptResult]):
    """Remembers successful receipts plus the ones still awaiting their dispatch."""

    def __init__(self) -> None:
        super().__init__()
        self._pending_shipments: dict[str, str] = {}

    def record_pending(self, po_id: str, shipment_id: str) -> None:
        """Note that `po_id` was received on `shipment_id` before being dispatched."""
        self._pending_shipments[po_id] = shipment_id

    def pending_shipment(self, po_id: str) -> str | None:
        """Return the shipment of a pending receipt, or None when none is pending."""
        return self._pending_shipments.get(po_id)

    def clear_pending(self, po_id: str) -> None:
        """Forget the pending receipt of a PO whose dispatch has now arrived."""
        self._pending_shipments.pop(po_id, None)


class DispatchService:
    """Moves a PO's stock out of its DC once per dispatch event, in any order."""

    def __init__(
        self,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        events: DispatchEventBook,
        receipts: StoreReceiptBook,
        outbox: EventOutbox,
        lots: LotBook,
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._events = events
        self._receipts = receipts
        self._outbox = outbox
        self._lots = lots

    def ingest(
        self, draft: ShipmentEventDraft, *, stamp: MovementStamp
    ) -> DispatchResult:
        """Apply a WMS dispatch event, replaying the original result on a retry.

        A replayed event returns the remembered result untouched and a replay
        that disagrees with the remembered one raises `IDEMPOTENCY_CONFLICT`
        (`EventBook.find`); every rule of a new event is checked before the
        ledger or the PO is mutated, so a rejection changes nothing and is never
        remembered.
        """
        remembered = self._events.find(draft)
        if remembered is not None:
            return remembered
        order = self._orders.require(draft.po_id)
        if order.status not in DISPATCHABLE_STATUSES:
            raise invalid_state("po", order.po_id, order.status, DISPATCHABLE_STATUSES)
        if order.status == PO_STATUS_RECEIPT_PENDING_DISPATCH:
            return self._complete_pending_receipt(order, draft, stamp)
        return self._dispatch_new(order, draft, stamp)

    def _dispatch_new(
        self,
        order: PurchaseOrder,
        draft: ShipmentEventDraft,
        stamp: MovementStamp,
    ) -> DispatchResult:
        """Move a newly dispatched PO's stock into IN_TRANSIT and park it DISPATCHED.

        A `RESERVED` PO ships out of `DC:<dc>:RESERVED`; a cross-docked `STAGED`
        PO ships out of `DC:<dc>:OUTBOUND_STAGING`, so its stock never passes
        through `DC:<dc>:AVAILABLE`.
        """
        record_movements = (
            self._ledger.record_staged_dispatch
            if order.status == PO_STATUS_STAGED
            else self._ledger.record_dispatch
        )
        movements = record_movements(
            order.dc_id,
            line_quantities(order.lines),
            meta=stamp.for_entity(order.po_id),
        )
        self._lots.dispatch_po(order.po_id)
        self._orders.replace(replace(order, status=PO_STATUS_DISPATCHED))
        self._append_dispatched(order)
        return self._remember(draft, order, PO_STATUS_DISPATCHED, movements)

    def _complete_pending_receipt(
        self,
        order: PurchaseOrder,
        draft: ShipmentEventDraft,
        stamp: MovementStamp,
    ) -> DispatchResult:
        """Dispatch a PO whose receipt already arrived: both ledger legs at once.

        The pending receipt pins the expected shipment, and the two legs run in
        shipment order (`RESERVED -> IN_TRANSIT` then `IN_TRANSIT -> STORE`), so
        the ledger converges with the receipt-after-dispatch path.
        """
        pending_shipment = self._receipts.pending_shipment(order.po_id)
        if pending_shipment != draft.shipment_id:
            raise shipment_mismatch(order.po_id, draft.shipment_id, pending_shipment)
        lines = line_quantities(order.lines)
        meta = stamp.for_entity(order.po_id)
        movements = self._ledger.record_dispatch(order.dc_id, lines, meta=meta)
        self._ledger.record_store_receipt(order.store_id, lines, meta=meta)
        self._lots.dispatch_po(order.po_id)
        self._lots.receive_po(order.po_id, order.store_id)
        self._orders.replace(replace(order, status=PO_STATUS_DELIVERED))
        self._receipts.clear_pending(order.po_id)
        self._append_dispatched(order)
        return self._remember(draft, order, PO_STATUS_DELIVERED, movements)

    def _append_dispatched(self, order: PurchaseOrder) -> None:
        """Publish the dispatched quantity and the PO's cost to the outbox."""
        self._outbox.append(
            event_type=EVENT_PO_DISPATCHED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(line.sku_id for line in order.lines),
            quantity_each=total_each(order.lines),
            amount=order.total_cost,
        )

    def _remember(
        self,
        draft: ShipmentEventDraft,
        order: PurchaseOrder,
        status: str,
        movements: list[Movement],
    ) -> DispatchResult:
        """Cache one dispatch outcome under both of the event's keys."""
        return self._events.remember(
            DispatchResult(
                event_id=draft.event_id,
                idempotency_key=draft.idempotency_key,
                po_id=order.po_id,
                shipment_id=draft.shipment_id,
                dc_id=order.dc_id,
                status=status,
                total_dispatched_each=sum(
                    movement.quantity_each for movement in movements
                ),
            )
        )


class StoreReceiptService:
    """Applies store receipts, whether they arrive before or after the dispatch."""

    def __init__(
        self,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        events: DispatchEventBook,
        receipts: StoreReceiptBook,
        outbox: EventOutbox,
        lots: LotBook,
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._events = events
        self._receipts = receipts
        self._outbox = outbox
        self._lots = lots

    def ingest(
        self, draft: ShipmentEventDraft, *, stamp: MovementStamp
    ) -> StoreReceiptResult:
        """Apply a store receipt event, replaying the original result on a retry.

        Idempotency is checked before any rule, so a retry of an accepted receipt
        replays its original response with zero ledger movements and a retry that
        disagrees with it raises `IDEMPOTENCY_CONFLICT` (`EventBook.find`); only
        accepted receipts are ever remembered, so a rejection changes nothing.
        """
        remembered = self._receipts.find(draft)
        if remembered is not None:
            return remembered
        order = self._orders.require(draft.po_id)
        if order.status not in RECEIVABLE_STATUSES:
            raise invalid_state("po", order.po_id, order.status, RECEIVABLE_STATUSES)
        if order.status == PO_STATUS_RESERVED:
            return self._record_pending(order, draft)
        return self._receive(order, draft, stamp)

    def _receive(
        self,
        order: PurchaseOrder,
        draft: ShipmentEventDraft,
        stamp: MovementStamp,
    ) -> StoreReceiptResult:
        """Close a dispatched PO: move its IN_TRANSIT stock onto the store."""
        dispatched_shipment = self._events.shipment_for(order.po_id)
        if dispatched_shipment != draft.shipment_id:
            raise shipment_mismatch(order.po_id, draft.shipment_id, dispatched_shipment)
        movements = self._ledger.record_store_receipt(
            order.store_id,
            line_quantities(order.lines),
            meta=stamp.for_entity(order.po_id),
        )
        self._lots.receive_po(order.po_id, order.store_id)
        self._orders.replace(replace(order, status=PO_STATUS_DELIVERED))
        received_each = sum(movement.quantity_each for movement in movements)
        self._outbox.append(
            event_type=EVENT_GOODS_RECEIVED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(line.sku_id for line in order.lines),
            quantity_each=received_each,
            amount=order.total_cost,
        )
        return self._remember(
            draft,
            order,
            PO_STATUS_DELIVERED,
            received_each,
            anomaly=None,
        )

    def _record_pending(
        self, order: PurchaseOrder, draft: ShipmentEventDraft
    ) -> StoreReceiptResult:
        """Hold a receipt that beat its dispatch, appending no ledger movement."""
        self._receipts.record_pending(order.po_id, draft.shipment_id)
        self._orders.replace(
            replace(order, status=PO_STATUS_RECEIPT_PENDING_DISPATCH)
        )
        return self._remember(
            draft,
            order,
            PO_STATUS_RECEIPT_PENDING_DISPATCH,
            total_each(order.lines),
            anomaly=OUT_OF_ORDER_RECEIPT,
        )

    def _remember(
        self,
        draft: ShipmentEventDraft,
        order: PurchaseOrder,
        status: str,
        total_received_each: int,
        anomaly: str | None,
    ) -> StoreReceiptResult:
        """Cache one receipt outcome under both of the event's keys."""
        return self._receipts.remember(
            StoreReceiptResult(
                event_id=draft.event_id,
                idempotency_key=draft.idempotency_key,
                po_id=order.po_id,
                shipment_id=draft.shipment_id,
                store_id=order.store_id,
                status=status,
                total_received_each=total_received_each,
                anomaly=anomaly,
            )
        )
