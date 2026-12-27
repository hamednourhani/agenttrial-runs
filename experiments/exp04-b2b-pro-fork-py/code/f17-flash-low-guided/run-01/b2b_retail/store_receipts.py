from __future__ import annotations

from typing import Any

from .contract import (
    ERROR_CONFLICT,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .idempotency import IdempotencyRegistry
from .ledger import (
    IN_TRANSIT,
    LOSS_UNSELLABLE,
    MovementRequest,
    StockLedger,
    store_on_hand_bucket,
)
from .lots import LotRegistry
from .outbox import (
    EVENT_DISCREPANCY_RECORDED,
    EVENT_GOODS_RECEIVED,
    EventOutbox,
)
from .replenishment import (
    PO_STATUS_DELIVERED,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    PurchaseOrder,
    PoLine,
    ReplenishmentService,
    base_costs_for_parts,
    lines_each,
    single_sku_id,
    take_parts,
)
from .validation import require_non_negative_int, require_text

ANOMALY_OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"


class StoreReceiptService:
    """Idempotent store receipt ingestion in or out of dispatch order, plus discrepancies."""

    def __init__(
        self,
        *,
        replenishment: ReplenishmentService,
        ledger: StockLedger,
        lots: LotRegistry,
        outbox: EventOutbox,
    ) -> None:
        self._replenishment = replenishment
        self._ledger = ledger
        self._lots = lots
        self._outbox = outbox
        self._idempotency = IdempotencyRegistry()
        self._discrepancy_receipt_ids: set[str] = set()

    # --- full store receipts ---------------------------------------------

    def ingest_receipt(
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
        if order.status == PO_STATUS_DISPATCHED:
            data = self._receive_dispatched(
                order=order,
                event_id=event_id,
                idempotency_key=idempotency_key,
                shipment_id=shipment_id,
            )
        elif order.status == PO_STATUS_RESERVED:
            data = self._defer_until_dispatch(
                order=order,
                event_id=event_id,
                idempotency_key=idempotency_key,
                shipment_id=shipment_id,
            )
        else:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is '{order.status}' and cannot be received.",
            )

        self._idempotency.remember(
            event_id=event_id,
            idempotency_key=idempotency_key,
            po_id=po_id,
            shipment_id=shipment_id,
            response=data,
        )
        return dict(data)

    def _receive_dispatched(
        self,
        *,
        order: PurchaseOrder,
        event_id: str,
        idempotency_key: str,
        shipment_id: str,
    ) -> dict[str, Any]:
        """Normal order: transit stock lands in the store's on-hand bucket."""
        if order.shipment_id != shipment_id:
            raise DomainError(
                ERROR_VALIDATION,
                f"Shipment '{shipment_id}' does not match dispatched shipment "
                f"'{order.shipment_id}' for purchase order '{order.po_id}'.",
            )
        store_bucket = store_on_hand_bucket(order.store_id)
        self._ledger.record_many(
            [
                MovementRequest(
                    movement_id=f"STORE_RECEIPT:{event_id}:{index}",
                    from_bucket=IN_TRANSIT,
                    to_bucket=store_bucket,
                    sku_id=line.sku_id,
                    quantity_each=line.quantity_each,
                    cause_id=order.po_id,
                )
                for index, line in enumerate(order.lines)
            ]
        )
        self._replenishment.mark_store_receipt_delivered(order.po_id)
        self._lots.deliver_po_allocations(order.po_id, order.store_id)
        self._outbox.append(
            event_type=EVENT_GOODS_RECEIVED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(order.lines),
            quantity_each=lines_each(order.lines),
            amount=order.total_cost,
        )
        return self._receipt_payload(
            order=order,
            event_id=event_id,
            idempotency_key=idempotency_key,
            shipment_id=shipment_id,
            status=PO_STATUS_DELIVERED,
            anomaly=None,
        )

    def _defer_until_dispatch(
        self,
        *,
        order: PurchaseOrder,
        event_id: str,
        idempotency_key: str,
        shipment_id: str,
    ) -> dict[str, Any]:
        """Out-of-order: remember the receipt without touching the ledger yet."""
        self._replenishment.mark_receipt_pending(order.po_id, shipment_id=shipment_id)
        return self._receipt_payload(
            order=order,
            event_id=event_id,
            idempotency_key=idempotency_key,
            shipment_id=shipment_id,
            status=PO_STATUS_RECEIPT_PENDING_DISPATCH,
            anomaly=ANOMALY_OUT_OF_ORDER_RECEIPT,
        )

    def _receipt_payload(
        self,
        *,
        order: PurchaseOrder,
        event_id: str,
        idempotency_key: str,
        shipment_id: str,
        status: str,
        anomaly: str | None,
    ) -> dict[str, Any]:
        return {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": order.po_id,
            "shipment_id": shipment_id,
            "store_id": order.store_id,
            "status": status,
            "total_received_each": lines_each(order.lines),
            "anomaly": anomaly,
        }

    # --- discrepancy receipts --------------------------------------------

    def record_discrepancy_receipt(
        self,
        *,
        receipt_id: str,
        po_id: str,
        sku_id: str,
        good_each: int,
        damaged_each: int,
    ) -> dict[str, Any]:
        if receipt_id in self._discrepancy_receipt_ids:
            raise DomainError(
                ERROR_CONFLICT, f"Receipt '{receipt_id}' already exists."
            )
        order = self._replenishment.require_order(po_id)
        if order.status != PO_STATUS_DISPATCHED:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is '{order.status}', not '{PO_STATUS_DISPATCHED}'.",
            )
        shipped_each = self._shipped_each(order, sku_id)
        if good_each + damaged_each > shipped_each:
            raise DomainError(
                ERROR_VALIDATION,
                f"good_each + damaged_each ({good_each + damaged_each}) exceeds "
                f"shipped_each ({shipped_each}).",
            )
        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each

        movements: list[MovementRequest] = []
        store_bucket = store_on_hand_bucket(order.store_id)
        if good_each > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"DISCREPANCY:{receipt_id}:GOOD",
                    from_bucket=IN_TRANSIT,
                    to_bucket=store_bucket,
                    sku_id=sku_id,
                    quantity_each=good_each,
                    cause_id=po_id,
                )
            )
        if loss_each > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"DISCREPANCY:{receipt_id}:LOSS",
                    from_bucket=IN_TRANSIT,
                    to_bucket=LOSS_UNSELLABLE,
                    sku_id=sku_id,
                    quantity_each=loss_each,
                    cause_id=po_id,
                )
            )
        self._ledger.record_many(movements)
        updated = self._replenishment.mark_discrepancy_delivered(
            po_id, has_loss=loss_each > 0
        )
        self._discrepancy_receipt_ids.add(receipt_id)
        # Loss credit is accrued in the base currency at the PO's locked FX rate.
        loss_parts, _ = take_parts(self._line(order, sku_id).parts, loss_each)
        loss_amount = sum(
            base_costs_for_parts(
                loss_parts, order.unit_price, order.fx_rate_ppm
            ).values()
        )
        self._outbox.append(
            event_type=EVENT_DISCREPANCY_RECORDED,
            entity_id=po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=sku_id,
            quantity_each=loss_each,
            amount=loss_amount,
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
            "status": updated.status,
        }

    def _shipped_each(self, order: PurchaseOrder, sku_id: str) -> int:
        return self._line(order, sku_id).quantity_each

    def _line(self, order: PurchaseOrder, sku_id: str) -> PoLine:
        for line in order.lines:
            if line.sku_id == sku_id:
                return line
        raise DomainError(
            ERROR_NOT_FOUND,
            f"Purchase order '{order.po_id}' has no line for SKU '{sku_id}'.",
        )


# --- operation handlers ---------------------------------------------------


def _ingest_store_receipt(service: StoreReceiptService, request: Request) -> dict[str, Any]:
    return service.ingest_receipt(
        event_id=require_text(request.get("event_id"), "event_id"),
        idempotency_key=require_text(request.get("idempotency_key"), "idempotency_key"),
        po_id=require_text(request.get("po_id"), "po_id"),
        shipment_id=require_text(request.get("shipment_id"), "shipment_id"),
    )


def _record_store_discrepancy_receipt(
    service: StoreReceiptService, request: Request
) -> dict[str, Any]:
    return service.record_discrepancy_receipt(
        receipt_id=require_text(request.get("receipt_id"), "receipt_id"),
        po_id=require_text(request.get("po_id"), "po_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        good_each=require_non_negative_int(request.get("good_each"), "good_each"),
        damaged_each=require_non_negative_int(request.get("damaged_each"), "damaged_each"),
    )


def handlers(service: StoreReceiptService) -> dict[str, Handler]:
    return {
        "ingest_store_receipt": lambda request: _ingest_store_receipt(service, request),
        "record_store_discrepancy_receipt": lambda request: (
            _record_store_discrepancy_receipt(service, request)
        ),
    }
