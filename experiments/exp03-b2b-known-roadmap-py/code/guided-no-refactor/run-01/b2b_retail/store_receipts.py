"""Store receipt ingestion: idempotent delivery receipts and discrepancy receiving.

A store receipt may arrive after the WMS dispatch (normal order, moving stock out of
`IN_TRANSIT`) or before it (out of order: the PO parks in `RECEIPT_PENDING_DISPATCH`
with zero ledger effect until the dispatch completes both legs).
"""

from __future__ import annotations

from typing import Any

from .contract import DomainError
from .ledger import (
    IN_TRANSIT,
    LOSS_UNSELLABLE,
    StockLedger,
    store_on_hand_bucket,
)
from .outbox import DISCREPANCY_RECORDED, GOODS_RECEIVED, EventOutbox
from .purchase_orders import (
    DUPLICATE_ENTITY,
    INVALID_STATE,
    NOT_FOUND,
    STATUS_DELIVERED,
    STATUS_DELIVERED_WITH_DISCREPANCY,
    STATUS_DISPATCHED,
    STATUS_RECEIPT_PENDING_DISPATCH,
    STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
    totals_by_sku,
)
from .validation import (
    INVALID_ARGUMENT,
    require_non_empty_text,
    require_strict_int,
)

OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"


class StoreReceiptService:
    """Applies store receipts once and replays the original success response."""

    def __init__(
        self, ledger: StockLedger, orders: PurchaseOrderBook, outbox: EventOutbox
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._outbox = outbox
        self._responses_by_event_id: dict[str, dict[str, Any]] = {}
        self._responses_by_idempotency_key: dict[str, dict[str, Any]] = {}
        self._discrepancy_receipt_ids: set[str] = set()

    # --- idempotent receipt ingestion ------------------------------------

    def ingest_store_receipt(self, request: dict[str, Any]) -> dict[str, Any]:
        event_id = require_non_empty_text(request, "event_id")
        idempotency_key = require_non_empty_text(request, "idempotency_key")
        po_id = require_non_empty_text(request, "po_id")
        shipment_id = require_non_empty_text(request, "shipment_id")

        cached = self._replay(event_id, idempotency_key)
        if cached is not None:
            return cached

        order = self._orders.get(po_id)
        if order.status == STATUS_DISPATCHED:
            return self._receive_after_dispatch(
                event_id, idempotency_key, po_id, shipment_id, order
            )
        if order.status == STATUS_RESERVED:
            return self._receive_before_dispatch(
                event_id, idempotency_key, po_id, shipment_id, order
            )
        raise DomainError(
            INVALID_STATE,
            f"PO '{po_id}' is in status '{order.status}', expected '{STATUS_DISPATCHED}' "
            f"or '{STATUS_RESERVED}'.",
        )

    def _receive_after_dispatch(
        self,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        order: PurchaseOrder,
    ) -> dict[str, Any]:
        if order.shipment_id != shipment_id:
            raise DomainError(
                INVALID_ARGUMENT,
                f"Shipment '{shipment_id}' does not match dispatched shipment "
                f"'{order.shipment_id}' for PO '{po_id}'.",
            )
        store_bucket = store_on_hand_bucket(order.store_id)
        for sku_id, quantity_each in totals_by_sku(order.lines).items():
            self._ledger.require_available(IN_TRANSIT, sku_id, quantity_each)

        total_received_each = 0
        for index, line in enumerate(order.lines, start=1):
            self._ledger.post(
                f"STORE_RECEIPT:{event_id}:LINE:{index}",
                IN_TRANSIT,
                store_bucket,
                line.sku_id,
                line.quantity_each,
            )
            total_received_each += line.quantity_each

        self._orders.transition(po_id, STATUS_DISPATCHED, STATUS_DELIVERED)
        self._outbox.append_for_po(
            GOODS_RECEIVED,
            order,
            quantity_each=total_received_each,
            amount=order.total_cost,
        )
        response = self._response(
            event_id=event_id,
            idempotency_key=idempotency_key,
            po_id=po_id,
            shipment_id=shipment_id,
            store_id=order.store_id,
            status=STATUS_DELIVERED,
            total_received_each=total_received_each,
            anomaly=None,
        )
        self._remember(event_id, idempotency_key, response)
        return response

    def _receive_before_dispatch(
        self,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        order: PurchaseOrder,
    ) -> dict[str, Any]:
        total_received_each = sum(line.quantity_each for line in order.lines)
        self._orders.transition(
            po_id,
            STATUS_RESERVED,
            STATUS_RECEIPT_PENDING_DISPATCH,
            pending_shipment_id=shipment_id,
        )
        response = self._response(
            event_id=event_id,
            idempotency_key=idempotency_key,
            po_id=po_id,
            shipment_id=shipment_id,
            store_id=order.store_id,
            status=STATUS_RECEIPT_PENDING_DISPATCH,
            total_received_each=total_received_each,
            anomaly=OUT_OF_ORDER_RECEIPT,
        )
        self._remember(event_id, idempotency_key, response)
        return response

    @staticmethod
    def _response(
        *,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        store_id: str,
        status: str,
        total_received_each: int,
        anomaly: str | None,
    ) -> dict[str, Any]:
        return {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": store_id,
            "status": status,
            "total_received_each": total_received_each,
            "anomaly": anomaly,
        }

    def _remember(self, event_id: str, idempotency_key: str, response: dict[str, Any]) -> None:
        self._responses_by_event_id[event_id] = dict(response)
        self._responses_by_idempotency_key[idempotency_key] = dict(response)

    def _replay(self, event_id: str, idempotency_key: str) -> dict[str, Any] | None:
        cached = self._responses_by_event_id.get(event_id)
        if cached is None:
            cached = self._responses_by_idempotency_key.get(idempotency_key)
        return dict(cached) if cached is not None else None

    # --- discrepancy receiving -------------------------------------------

    def record_store_discrepancy_receipt(self, request: dict[str, Any]) -> dict[str, Any]:
        receipt_id = require_non_empty_text(request, "receipt_id")
        po_id = require_non_empty_text(request, "po_id")
        sku_id = require_non_empty_text(request, "sku_id")
        good_each = require_strict_int(request, "good_each", min_value=0)
        damaged_each = require_strict_int(request, "damaged_each", min_value=0)

        if receipt_id in self._discrepancy_receipt_ids:
            raise DomainError(DUPLICATE_ENTITY, f"Receipt '{receipt_id}' already exists.")
        order = self._orders.get(po_id)
        if order.status != STATUS_DISPATCHED:
            raise DomainError(
                INVALID_STATE,
                f"PO '{po_id}' is in status '{order.status}', expected '{STATUS_DISPATCHED}'.",
            )
        matching = [line for line in order.lines if line.sku_id == sku_id]
        if not matching:
            raise DomainError(
                NOT_FOUND, f"PO '{po_id}' has no line for SKU '{sku_id}'."
            )
        shipped_each = sum(line.quantity_each for line in matching)
        if good_each + damaged_each > shipped_each:
            raise DomainError(
                INVALID_ARGUMENT,
                "'good_each' + 'damaged_each' must not exceed the PO line quantity.",
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        self._ledger.require_available(IN_TRANSIT, sku_id, shipped_each)

        if good_each > 0:
            self._ledger.post(
                f"DISCREPANCY:{receipt_id}:GOOD",
                IN_TRANSIT,
                store_on_hand_bucket(order.store_id),
                sku_id,
                good_each,
            )
        if loss_each > 0:
            self._ledger.post(
                f"DISCREPANCY:{receipt_id}:LOSS",
                IN_TRANSIT,
                LOSS_UNSELLABLE,
                sku_id,
                loss_each,
            )

        new_status = (
            STATUS_DELIVERED_WITH_DISCREPANCY if loss_each > 0 else STATUS_DELIVERED
        )
        self._orders.transition(po_id, STATUS_DISPATCHED, new_status)
        self._discrepancy_receipt_ids.add(receipt_id)
        self._outbox.append(
            DISCREPANCY_RECORDED,
            entity_id=po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=sku_id,
            quantity_each=loss_each,
            amount=loss_each * order.unit_price,
        )
        return {
            "receipt_id": receipt_id,
            "po_id": po_id,
            "store_id": order.store_id,
            "sku_id": sku_id,
            "shipped_each": shipped_each,
            "good_each": good_each,
            "damaged_each": damaged_each,
            "short_each": short_each,
            "status": new_status,
        }
