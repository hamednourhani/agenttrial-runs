"""Store-side receipt ingestion: idempotent receipts and discrepancy handling.

Store receipts may arrive before (out of order) or after the matching WMS
dispatch notification. Either arrival order converges on the same ledger
balances, PO status and a non-negative ``IN_TRANSIT`` bucket.
"""

from .errors import DomainError
from .ledger import IN_TRANSIT, LOSS_UNSELLABLE, store_on_hand
from .orders import (
    DELIVERED,
    DELIVERED_WITH_DISCREPANCY,
    DISPATCHED,
    RECEIPT_PENDING_DISPATCH,
    RESERVED,
)
from .validation import require_int, require_str

OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"


def _copy_receipt(data):
    return {
        "event_id": data["event_id"],
        "idempotency_key": data["idempotency_key"],
        "po_id": data["po_id"],
        "shipment_id": data["shipment_id"],
        "store_id": data["store_id"],
        "status": data["status"],
        "total_received_each": data["total_received_each"],
        "anomaly": data["anomaly"],
    }


def _total_each(po):
    return sum(line["quantity_each"] for line in po["lines"])


class StoreReceiptService:
    """Idempotent store receipts plus damaged/short receipt discrepancies."""

    def __init__(self, master, ledger, orders, state, outbox=None):
        self.master = master
        self.ledger = ledger
        self.orders = orders
        self.state = state
        self.outbox = outbox
        # Success responses of store receipts keyed by event_id AND key.
        self._responses = {}
        # Discrepancy receipts already recorded, keyed by receipt_id.
        self.discrepancy_receipts = {}

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _cache(self, event_id, idempotency_key, data):
        stored = dict(data)
        self._responses[event_id] = stored
        self._responses[idempotency_key] = stored
        return _copy_receipt(stored)

    def _receipt_after_dispatch(
        self, po, po_id, event_id, idempotency_key, shipment_id
    ):
        expected = self.state.dispatched_shipments.get(po_id)
        if shipment_id != expected:
            raise DomainError(
                "SHIPMENT_MISMATCH",
                f"shipment_id {shipment_id} does not match dispatched "
                f"shipment {expected} for po {po_id}",
            )

        # Validate every line before touching the ledger (atomicity).
        for line in po["lines"]:
            if self.ledger.balance(IN_TRANSIT, line["sku_id"]) < line[
                "quantity_each"
            ]:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    f"insufficient IN_TRANSIT stock for {line['sku_id']}",
                )

        store_bucket = store_on_hand(po["store_id"])
        total_received = 0
        for line in po["lines"]:
            movement_id = self.ledger.next_movement_id(
                f"STORE_RECEIPT:{event_id}"
            )
            self.ledger.apply(
                movement_id,
                IN_TRANSIT,
                store_bucket,
                line["sku_id"],
                line["quantity_each"],
            )
            total_received += line["quantity_each"]

        self.orders.set_status(po_id, DELIVERED)
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": po["store_id"],
            "status": DELIVERED,
            "total_received_each": total_received,
            "anomaly": None,
        }
        if self.outbox is not None:
            self.outbox.append_po(
                "GOODS_RECEIVED",
                po,
                total_received,
                po.get("total_cost", 0),
            )
        return self._cache(event_id, idempotency_key, data)

    def _receipt_before_dispatch(
        self, po, po_id, event_id, idempotency_key, shipment_id
    ):
        # No ledger movement yet: IN_TRANSIT must never go negative.
        self.state.pending_receipts[po_id] = shipment_id
        self.orders.set_status(po_id, RECEIPT_PENDING_DISPATCH)
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": po["store_id"],
            "status": RECEIPT_PENDING_DISPATCH,
            "total_received_each": _total_each(po),
            "anomaly": OUT_OF_ORDER_RECEIPT,
        }
        return self._cache(event_id, idempotency_key, data)

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def ingest_store_receipt(self, request):
        event_id = require_str(request, "event_id")
        idempotency_key = require_str(request, "idempotency_key")
        po_id = require_str(request, "po_id")
        shipment_id = require_str(request, "shipment_id")

        # Idempotency first: replay the original success untouched.
        cached = self._responses.get(event_id)
        if cached is not None:
            return _copy_receipt(cached)
        cached = self._responses.get(idempotency_key)
        if cached is not None:
            return _copy_receipt(cached)

        po = self.orders.get_po_record(po_id)
        status = po["status"]

        if status == DISPATCHED:
            return self._receipt_after_dispatch(
                po, po_id, event_id, idempotency_key, shipment_id
            )
        if status == RESERVED:
            return self._receipt_before_dispatch(
                po, po_id, event_id, idempotency_key, shipment_id
            )

        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot accept a store receipt from status {status}",
        )

    def record_store_discrepancy_receipt(self, request):
        receipt_id = require_str(request, "receipt_id")
        po_id = require_str(request, "po_id")
        sku_id = require_str(request, "sku_id")
        good_each = require_int(request, "good_each", minimum=0)
        damaged_each = require_int(request, "damaged_each", minimum=0)

        if receipt_id in self.discrepancy_receipts:
            raise DomainError(
                "DUPLICATE", f"receipt_id already exists: {receipt_id}"
            )

        po = self.orders.get_po_record(po_id)
        if po["status"] != DISPATCHED:
            raise DomainError(
                "INVALID_STATE",
                f"po {po_id} cannot record a discrepancy receipt from status "
                f"{po['status']}",
            )

        shipped_each = None
        for line in po["lines"]:
            if line["sku_id"] == sku_id:
                shipped_each = line["quantity_each"]
                break
        if shipped_each is None:
            raise DomainError(
                "NOT_FOUND", f"po {po_id} has no line for sku_id: {sku_id}"
            )

        if good_each + damaged_each > shipped_each:
            raise DomainError(
                "VALIDATION_ERROR",
                "good_each + damaged_each exceeds shipped quantity "
                f"({shipped_each})",
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each

        # Validate IN_TRANSIT availability before touching the ledger.
        out_of_transit = good_each + loss_each
        if self.ledger.balance(IN_TRANSIT, sku_id) < out_of_transit:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient IN_TRANSIT stock for {sku_id}",
            )

        store_bucket = store_on_hand(po["store_id"])
        if good_each > 0:
            movement_id = self.ledger.next_movement_id(f"RECEIPT:{receipt_id}")
            self.ledger.apply(
                movement_id, IN_TRANSIT, store_bucket, sku_id, good_each
            )
        if loss_each > 0:
            movement_id = self.ledger.next_movement_id(f"RECEIPT:{receipt_id}")
            self.ledger.apply(
                movement_id, IN_TRANSIT, LOSS_UNSELLABLE, sku_id, loss_each
            )

        status = DELIVERED_WITH_DISCREPANCY if loss_each > 0 else DELIVERED
        self.orders.set_status(po_id, status)

        result = {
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
        self.discrepancy_receipts[receipt_id] = dict(result)
        if self.outbox is not None:
            self.outbox.append(
                "DISCREPANCY_RECORDED",
                po_id,
                store_id=po["store_id"],
                dc_id=po.get("dc_id"),
                sku_id=sku_id,
                quantity_each=loss_each,
                amount=loss_each * po.get("unit_price", 0),
            )
        return dict(result)
