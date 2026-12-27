"""Store receipt ingestion: idempotent, order-independent, discrepancy-aware.

Covers Task 05 Part 1 (out-of-order receipt ingestion) and Part 2's store
receipt discrepancy handling, sharing one movement path so units are always
conserved from ``IN_TRANSIT`` into sellable stock or unsellable loss.
"""

from .constants import (
    IN_TRANSIT,
    LOSS_UNSELLABLE,
    PO_STATUS_DELIVERED,
    PO_STATUS_DELIVERED_WITH_DISCREPANCY,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    store_on_hand_bucket,
)
from .idempotency import IdempotencyLog
from .ledger import move_lines, require_bucket_stock
from .outbox import (
    EVENT_DISCREPANCY_RECORDED,
    emit_goods_received,
    emit_po_event,
)
from .purchasing import po_line_entries, po_total_each
from .validation import DomainError, require_int_field, require_str_field


def _shipped_each_for_sku(po, sku_id):
    """Total Each shipped on a PO for one SKU, failing when it has no line."""
    matching = [line for line in po["lines"] if line["sku_id"] == sku_id]
    if not matching:
        raise DomainError(
            "SKU_NOT_ON_PO",
            f"PO '{po['po_id']}' has no line for sku '{sku_id}'",
        )
    return sum(line["quantity_each"] for line in matching)


class StoreReceiptService:
    """Idempotent store receipt ingestion for dispatched store POs."""

    def __init__(self, replenishment, ledger, outbox):
        self._replenishment = replenishment
        self._ledger = ledger
        self._outbox = outbox
        self._log = IdempotencyLog()
        self._discrepancy_receipt_ids = set()

    # ------------------------------------------------------------------
    # Part 1 - idempotent store receipt ingestion (any arrival order)
    # ------------------------------------------------------------------
    def ingest_store_receipt(self, request):
        event_id = require_str_field(request, "event_id")
        idempotency_key = require_str_field(request, "idempotency_key")
        po_id = require_str_field(request, "po_id")
        shipment_id = require_str_field(request, "shipment_id")

        cached = self._log.lookup(event_id, idempotency_key)
        if cached is not None:
            return cached

        po = self._replenishment.require_po(po_id)
        total_received_each = po_total_each(po)
        if po["status"] == PO_STATUS_DISPATCHED:
            self._require_dispatched_shipment(po_id, shipment_id)
            move_lines(
                self._ledger,
                f"PO:{po_id}:RECEIVE",
                IN_TRANSIT,
                store_on_hand_bucket(po["store_id"]),
                po_line_entries(po),
            )
            self._replenishment.set_po_status(po_id, PO_STATUS_DELIVERED)
            emit_goods_received(self._outbox, po, total_received_each)
            status, anomaly = PO_STATUS_DELIVERED, None
        elif po["status"] == PO_STATUS_RESERVED:
            # Park the receipt until the dispatch arrives; no ledger movement
            # yet keeps ``IN_TRANSIT`` from ever going negative.
            self._replenishment.record_pending_receipt(po_id, shipment_id)
            self._replenishment.set_po_status(
                po_id, PO_STATUS_RECEIPT_PENDING_DISPATCH
            )
            status = PO_STATUS_RECEIPT_PENDING_DISPATCH
            anomaly = "OUT_OF_ORDER_RECEIPT"
        else:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{po_id}' in status '{po['status']}' cannot receive a store receipt",
            )

        return self._log.remember(
            event_id,
            idempotency_key,
            {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": po["store_id"],
                "status": status,
                "total_received_each": total_received_each,
                "anomaly": anomaly,
            },
        )

    # ------------------------------------------------------------------
    # Part 2 - receipt with damaged / short units
    # ------------------------------------------------------------------
    def record_store_discrepancy_receipt(self, request):
        receipt_id = require_str_field(request, "receipt_id")
        po_id = require_str_field(request, "po_id")
        sku_id = require_str_field(request, "sku_id")
        good_each = require_int_field(request, "good_each", minimum=0)
        damaged_each = require_int_field(request, "damaged_each", minimum=0)

        if receipt_id in self._discrepancy_receipt_ids:
            raise DomainError(
                "DUPLICATE_RECEIPT",
                f"receipt_id '{receipt_id}' has already been used",
            )

        po = self._replenishment.require_po(po_id)
        if po["status"] != PO_STATUS_DISPATCHED:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{po_id}' in status '{po['status']}' cannot receive goods",
            )
        shipped_each = _shipped_each_for_sku(po, sku_id)
        if good_each + damaged_each > shipped_each:
            raise DomainError(
                "OVER_RECEIPT",
                f"good_each + damaged_each exceeds shipped {shipped_each} "
                f"for sku '{sku_id}' on PO '{po_id}'",
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        self._apply_discrepancy_movements(
            receipt_id, po, sku_id, good_each, loss_each
        )

        status = (
            PO_STATUS_DELIVERED_WITH_DISCREPANCY
            if loss_each > 0
            else PO_STATUS_DELIVERED
        )
        self._replenishment.set_po_status(po_id, status)
        self._discrepancy_receipt_ids.add(receipt_id)
        emit_po_event(
            self._outbox,
            EVENT_DISCREPANCY_RECORDED,
            po,
            sku_id,
            loss_each,
            loss_each * self._replenishment.unit_price(po_id),
        )

        return {
            "receipt_id": receipt_id,
            "po_id": po_id,
            "store_id": po["store_id"],
            "sku_id": sku_id,
            "shipped_each": shipped_each,
            "good_each": good_each,
            "damaged_each": damaged_each,
            "short_each": short_each,
            "status": status,
        }

    # ------------------------------------------------------------------
    # Internal movement helpers
    # ------------------------------------------------------------------
    def _require_dispatched_shipment(self, po_id, shipment_id):
        dispatched_shipment_id = self._replenishment.dispatched_shipment_id(po_id)
        if shipment_id != dispatched_shipment_id:
            raise DomainError(
                "SHIPMENT_MISMATCH",
                f"receipt shipment '{shipment_id}' does not match dispatched "
                f"shipment '{dispatched_shipment_id}' for PO '{po_id}'",
            )

    def _apply_discrepancy_movements(
        self, receipt_id, po, sku_id, good_each, loss_each
    ):
        """Split shipped units between store on-hand and unsellable loss."""
        store_bucket = store_on_hand_bucket(po["store_id"])
        require_bucket_stock(
            self._ledger, IN_TRANSIT, sku_id, good_each + loss_each
        )
        if good_each > 0:
            self._ledger.record_internal(
                f"RECEIPT:{receipt_id}:GOOD",
                IN_TRANSIT,
                store_bucket,
                sku_id,
                good_each,
            )
        if loss_each > 0:
            self._ledger.record_internal(
                f"RECEIPT:{receipt_id}:LOSS",
                IN_TRANSIT,
                LOSS_UNSELLABLE,
                sku_id,
                loss_each,
            )
