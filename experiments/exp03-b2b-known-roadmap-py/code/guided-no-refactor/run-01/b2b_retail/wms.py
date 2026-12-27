"""Idempotent ingestion of WMS dispatch notifications (dock stock -> in transit).

Dispatches normally start from a `RESERVED` PO (moving `DC:<id>:RESERVED` stock) or from a
cross-docked `STAGED` PO (moving `DC:<id>:OUTBOUND_STAGING` stock). They may also arrive
after an out-of-order store receipt left the PO in `RECEIPT_PENDING_DISPATCH`: in that case
the dispatch completes both ledger legs (`RESERVED` -> `IN_TRANSIT` -> store on-hand) at once.
"""

from __future__ import annotations

from typing import Any

from .contract import DomainError
from .ledger import (
    IN_TRANSIT,
    StockLedger,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .outbox import PO_DISPATCHED, EventOutbox
from .purchase_orders import (
    INVALID_STATE,
    STATUS_CANCELLED,
    STATUS_DELIVERED,
    STATUS_DISPATCHED,
    STATUS_EXPIRED,
    STATUS_RECEIPT_PENDING_DISPATCH,
    STATUS_RESERVED,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    totals_by_sku,
)
from .validation import INVALID_ARGUMENT, require_non_empty_text

# Closed POs whose stock was already released: no new dispatch may target them.
_RELEASED_STATUSES: tuple[str, ...] = (STATUS_CANCELLED, STATUS_EXPIRED)


class WmsDispatchService:
    """Applies dispatch events once and replays the original success response."""

    def __init__(
        self, ledger: StockLedger, orders: PurchaseOrderBook, outbox: EventOutbox
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._outbox = outbox
        self._responses_by_event_id: dict[str, dict[str, Any]] = {}
        self._responses_by_idempotency_key: dict[str, dict[str, Any]] = {}

    def ingest_wms_dispatch(self, request: dict[str, Any]) -> dict[str, Any]:
        event_id = require_non_empty_text(request, "event_id")
        idempotency_key = require_non_empty_text(request, "idempotency_key")
        po_id = require_non_empty_text(request, "po_id")
        shipment_id = require_non_empty_text(request, "shipment_id")

        cached = self._replay(event_id, idempotency_key)
        if cached is not None:
            return cached

        order = self._orders.get(po_id)
        if order.status in _RELEASED_STATUSES:
            raise DomainError(
                INVALID_STATE,
                f"PO '{po_id}' is in status '{order.status}' and cannot be dispatched.",
            )
        if order.status == STATUS_RECEIPT_PENDING_DISPATCH:
            return self._dispatch_after_pending_receipt(
                event_id, idempotency_key, po_id, shipment_id, order
            )
        if order.status == STATUS_STAGED:
            return self._dispatch_staged(event_id, idempotency_key, po_id, shipment_id, order)
        if order.status != STATUS_RESERVED:
            raise DomainError(
                INVALID_STATE,
                f"PO '{po_id}' is in status '{order.status}', expected "
                f"'{STATUS_RESERVED}' or '{STATUS_STAGED}'.",
            )
        return self._dispatch_reserved(event_id, idempotency_key, po_id, shipment_id, order)

    def _dispatch_reserved(
        self,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        order: PurchaseOrder,
    ) -> dict[str, Any]:
        total_dispatched_each = self._move_lines(
            event_id, order, dc_reserved_bucket(order.dc_id)
        )
        self._orders.transition(
            po_id, STATUS_RESERVED, STATUS_DISPATCHED, shipment_id=shipment_id
        )
        self._record_dispatch(order, total_dispatched_each)
        return self._remember_dispatch(
            event_id, idempotency_key, po_id, shipment_id, order.dc_id, total_dispatched_each
        )

    def _dispatch_staged(
        self,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        order: PurchaseOrder,
    ) -> dict[str, Any]:
        total_dispatched_each = self._move_lines(
            event_id, order, dc_outbound_staging_bucket(order.dc_id)
        )
        self._orders.transition(
            po_id, STATUS_STAGED, STATUS_DISPATCHED, shipment_id=shipment_id
        )
        self._record_dispatch(order, total_dispatched_each)
        return self._remember_dispatch(
            event_id, idempotency_key, po_id, shipment_id, order.dc_id, total_dispatched_each
        )

    def _move_lines(
        self, event_id: str, order: PurchaseOrder, source_bucket: str
    ) -> int:
        """Move every PO line from `source_bucket` into `IN_TRANSIT`."""
        for sku_id, quantity_each in totals_by_sku(order.lines).items():
            self._ledger.require_available(source_bucket, sku_id, quantity_each)
        total_dispatched_each = 0
        for index, line in enumerate(order.lines, start=1):
            self._ledger.post(
                f"WMS:{event_id}:LINE:{index}",
                source_bucket,
                IN_TRANSIT,
                line.sku_id,
                line.quantity_each,
            )
            total_dispatched_each += line.quantity_each
        return total_dispatched_each

    def _remember_dispatch(
        self,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        dc_id: str,
        total_dispatched_each: int,
    ) -> dict[str, Any]:
        response: dict[str, Any] = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": STATUS_DISPATCHED,
            "total_dispatched_each": total_dispatched_each,
        }
        self._remember(event_id, idempotency_key, response)
        return response

    def _dispatch_after_pending_receipt(
        self,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        order: PurchaseOrder,
    ) -> dict[str, Any]:
        if order.pending_shipment_id != shipment_id:
            raise DomainError(
                INVALID_ARGUMENT,
                f"Shipment '{shipment_id}' does not match the pending receipt shipment "
                f"'{order.pending_shipment_id}' for PO '{po_id}'.",
            )
        reserved_bucket = dc_reserved_bucket(order.dc_id)
        store_bucket = store_on_hand_bucket(order.store_id)
        for sku_id, quantity_each in totals_by_sku(order.lines).items():
            self._ledger.require_available(reserved_bucket, sku_id, quantity_each)

        total_dispatched_each = 0
        for index, line in enumerate(order.lines, start=1):
            self._ledger.post(
                f"WMS:{event_id}:LINE:{index}",
                reserved_bucket,
                IN_TRANSIT,
                line.sku_id,
                line.quantity_each,
            )
            self._ledger.post(
                f"WMS:{event_id}:STORE:{index}",
                IN_TRANSIT,
                store_bucket,
                line.sku_id,
                line.quantity_each,
            )
            total_dispatched_each += line.quantity_each

        self._orders.transition(
            po_id,
            STATUS_RECEIPT_PENDING_DISPATCH,
            STATUS_DELIVERED,
            shipment_id=shipment_id,
            pending_shipment_id=None,
        )
        self._record_dispatch(order, total_dispatched_each)
        response: dict[str, Any] = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": order.dc_id,
            "status": STATUS_DELIVERED,
            "total_dispatched_each": total_dispatched_each,
        }
        self._remember(event_id, idempotency_key, response)
        return response

    def _remember(self, event_id: str, idempotency_key: str, response: dict[str, Any]) -> None:
        self._responses_by_event_id[event_id] = dict(response)
        self._responses_by_idempotency_key[idempotency_key] = dict(response)

    def _record_dispatch(self, order: PurchaseOrder, total_dispatched_each: int) -> None:
        """Append the `PO_DISPATCHED` event for a freshly applied dispatch."""
        self._outbox.append_for_po(
            PO_DISPATCHED,
            order,
            quantity_each=total_dispatched_each,
            amount=order.total_cost,
        )

    def _replay(self, event_id: str, idempotency_key: str) -> dict[str, Any] | None:
        cached = self._responses_by_event_id.get(event_id)
        if cached is None:
            cached = self._responses_by_idempotency_key.get(idempotency_key)
        return dict(cached) if cached is not None else None
