from __future__ import annotations

from typing import Any

from .contract import ERROR_INVALID_STATE, DomainError, Handler, Request
from .idempotency import IdempotencyRegistry
from .ledger import (
    IN_TRANSIT,
    MovementRequest,
    StockLedger,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .lots import LotRegistry
from .outbox import EVENT_PO_DISPATCHED, EventOutbox
from .replenishment import (
    PO_STATUS_DELIVERED,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PurchaseOrder,
    ReplenishmentService,
    lines_each,
    single_sku_id,
)
from .validation import require_text


class DispatchService:
    """Idempotent WMS dispatch ingestion (reserved/staged → IN_TRANSIT, or after a receipt)."""

    def __init__(
        self,
        *,
        replenishment: ReplenishmentService,
        ledger: StockLedger,
        outbox: EventOutbox,
        lots: LotRegistry,
    ) -> None:
        self._replenishment = replenishment
        self._ledger = ledger
        self._outbox = outbox
        self._lots = lots
        self._idempotency = IdempotencyRegistry()

    def ingest_dispatch(
        self,
        *,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
    ) -> dict[str, Any]:
        replayed = self._idempotency.replay(
            event_id=event_id,
            idempotency_key=idempotency_key,
            po_id=po_id,
            shipment_id=shipment_id,
        )
        if replayed is not None:
            return replayed

        order = self._replenishment.require_order(po_id)
        source_bucket = _dispatch_source_bucket(order)
        if source_bucket is not None:
            self._ledger.record_many(_to_transit_movements(event_id, order, source_bucket))
            # A FEFO PO's lots leave DC reserved stock for the transit bucket.
            self._lots.dispatch_po_allocations(po_id)
            self._replenishment.mark_dispatched(po_id, shipment_id=shipment_id)
            status = PO_STATUS_DISPATCHED
        elif order.status == PO_STATUS_RECEIPT_PENDING_DISPATCH:
            # The receipt arrived first: validate its shipment id before moving anything.
            self._replenishment.require_pending_shipment(po_id, shipment_id)
            self._ledger.record_many(_pending_dispatch_movements(event_id, order))
            # Both legs run at once, so the lots land straight at the store.
            self._lots.dispatch_po_allocations(
                po_id, delivered_store_id=order.store_id
            )
            self._replenishment.mark_pending_dispatch_delivered(
                po_id, shipment_id=shipment_id
            )
            status = PO_STATUS_DELIVERED
        else:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is '{order.status}', cannot dispatch.",
            )

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": order.dc_id,
            "status": status,
            "total_dispatched_each": lines_each(order.lines),
        }
        self._record_dispatched(order, data["total_dispatched_each"])
        self._idempotency.remember(
            event_id=event_id,
            idempotency_key=idempotency_key,
            po_id=po_id,
            shipment_id=shipment_id,
            response=data,
        )
        return dict(data)

    def _record_dispatched(self, order: PurchaseOrder, dispatched_each: int) -> None:
        """Append the one `PO_DISPATCHED` outbox event for a shipped PO."""
        self._outbox.append(
            event_type=EVENT_PO_DISPATCHED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(order.lines),
            quantity_each=dispatched_each,
            amount=order.total_cost,
        )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of the dispatch idempotency cache."""
        return {"idempotency": self._idempotency.snapshot_state()}

    def restore_state(self, snapshot: Any) -> None:
        """Restore the idempotency cache with a fresh deep copy of `snapshot`."""
        self._idempotency.restore_state(snapshot["idempotency"])


def _dispatch_source_bucket(order: PurchaseOrder) -> str | None:
    """DC bucket a dispatchable PO ships from: dock reserved or cross-dock staging."""
    if order.status == PO_STATUS_RESERVED:
        return dc_reserved_bucket(order.dc_id)
    if order.status == PO_STATUS_STAGED:
        return dc_outbound_staging_bucket(order.dc_id)
    return None


def _to_transit_movements(
    event_id: str, order: PurchaseOrder, source_bucket: str
) -> list[MovementRequest]:
    """Normal dispatch: source DC bucket -> IN_TRANSIT, one movement per line."""
    return [
        MovementRequest(
            movement_id=f"WMS:{event_id}:{index}",
            from_bucket=source_bucket,
            to_bucket=IN_TRANSIT,
            sku_id=line.sku_id,
            quantity_each=line.quantity_each,
            cause_id=order.po_id,
        )
        for index, line in enumerate(order.lines)
    ]


def _pending_dispatch_movements(event_id: str, order: PurchaseOrder) -> list[MovementRequest]:
    """Out-of-order dispatch: both legs per line, atomically."""
    source_bucket = dc_reserved_bucket(order.dc_id)
    store_bucket = store_on_hand_bucket(order.store_id)
    movements: list[MovementRequest] = []
    for index, line in enumerate(order.lines):
        movements.append(
            MovementRequest(
                movement_id=f"WMS:{event_id}:{index}:RESERVED",
                from_bucket=source_bucket,
                to_bucket=IN_TRANSIT,
                sku_id=line.sku_id,
                quantity_each=line.quantity_each,
                cause_id=order.po_id,
            )
        )
        movements.append(
            MovementRequest(
                movement_id=f"WMS:{event_id}:{index}:STORE",
                from_bucket=IN_TRANSIT,
                to_bucket=store_bucket,
                sku_id=line.sku_id,
                quantity_each=line.quantity_each,
                cause_id=order.po_id,
            )
        )
    return movements


# --- operation handlers ---------------------------------------------------


def _ingest_wms_dispatch(service: DispatchService, request: Request) -> dict[str, Any]:
    return service.ingest_dispatch(
        event_id=require_text(request.get("event_id"), "event_id"),
        idempotency_key=require_text(request.get("idempotency_key"), "idempotency_key"),
        po_id=require_text(request.get("po_id"), "po_id"),
        shipment_id=require_text(request.get("shipment_id"), "shipment_id"),
    )


def handlers(service: DispatchService) -> dict[str, Handler]:
    return {"ingest_wms_dispatch": lambda request: _ingest_wms_dispatch(service, request)}
