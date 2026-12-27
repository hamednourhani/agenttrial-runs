"""Store receipt ingestion: idempotent, order-independent, plus discrepancies.

``ingest_store_receipt`` may arrive after a WMS dispatch (normal order) or
before it (out of order).  Out-of-order receipts record a pending shipment on
the PO and append no ledger movement until the dispatch arrives, so the
``IN_TRANSIT`` bucket can never go negative.  Both arrival orders converge on
exactly the same final balances.

``record_store_discrepancy_receipt`` handles damaged / short store receipts
while conserving every unit between the store, the unsellable loss bucket and
the ``IN_TRANSIT`` pool.
"""

from copy import deepcopy

from .constants import IN_TRANSIT, LOSS_UNSELLABLE, store_on_hand_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    NOT_FOUND,
    VALIDATION_ERROR,
)
from .outbox import DISCREPANCY_RECORDED, GOODS_RECEIVED, po_event
from .validation import require_non_empty_str, require_strict_int


class ReceiptEngine:
    """Store receipt engine (one instance per system)."""

    def __init__(self, master, ledger, replenishment, shipment_state, outbox):
        self._master = master
        self._ledger = ledger
        self._replenishment = replenishment
        self._shipments = shipment_state
        self._outbox = outbox
        self._event_index = {}  # ("event"|"key", id) -> cached response data
        self._receipt_ids = set()

    # -------------------------------------------------------- idempotency
    def _cached(self, event_id, idempotency_key):
        for slot in (("event", event_id), ("key", idempotency_key)):
            cached = self._event_index.get(slot)
            if cached is not None:
                return deepcopy(cached)
        return None

    def _remember(self, event_id, idempotency_key, data):
        self._event_index[("event", event_id)] = deepcopy(data)
        self._event_index[("key", idempotency_key)] = deepcopy(data)

    # ------------------------------------------------ ingest_store_receipt
    def ingest_store_receipt(self, request):
        event_id = require_non_empty_str(request, "event_id")
        idempotency_key = require_non_empty_str(request, "idempotency_key")

        # Idempotency first: a replay of a previously succeeded event returns
        # the exact original payload with zero additional ledger movements.
        cached = self._cached(event_id, idempotency_key)
        if cached is not None:
            return cached

        po_id = require_non_empty_str(request, "po_id")
        shipment_id = require_non_empty_str(request, "shipment_id")
        po = self._replenishment.require_po(po_id)
        status = po["status"]

        if status == "DISPATCHED":
            return self._receive_dispatched(
                event_id, idempotency_key, po, shipment_id
            )
        if status == "RESERVED":
            return self._receive_before_dispatch(
                event_id, idempotency_key, po, shipment_id
            )
        raise ApiError(
            INVALID_STATE,
            "po {} cannot receive a store receipt in status {}".format(po_id, status),
        )

    def _receive_dispatched(self, event_id, idempotency_key, po, shipment_id):
        """Normal order: dispatch already happened, move IN_TRANSIT -> store."""
        po_id = po["po_id"]
        expected_shipment = self._shipments.dispatched_shipment(po_id)
        if expected_shipment != shipment_id:
            raise ApiError(
                INVALID_STATE,
                "shipment {} does not match dispatched shipment {} for po {}".format(
                    shipment_id, expected_shipment, po_id
                ),
            )

        store_id = po["store_id"]
        store_bucket = store_on_hand_bucket(store_id)

        # Aggregate per SKU so the whole receipt is all-or-nothing.
        totals_by_sku = {}
        for line in po["lines"]:
            totals_by_sku[line["sku_id"]] = (
                totals_by_sku.get(line["sku_id"], 0) + line["quantity_each"]
            )
        for sku_id, quantity_each in totals_by_sku.items():
            available = self._ledger.balance(IN_TRANSIT, sku_id)
            if available < quantity_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient in-transit stock for sku {} on po {} "
                    "(have {}, need {})".format(
                        sku_id, po_id, available, quantity_each
                    ),
                )

        total_received_each = 0
        for index, line in enumerate(po["lines"]):
            movement_id = self._ledger.unique_movement_id(
                "STORE-RECEIPT:{}:{}:{}".format(event_id, po_id, index)
            )
            self._ledger.record(
                movement_id,
                IN_TRANSIT,
                store_bucket,
                line["sku_id"],
                line["quantity_each"],
            )
            total_received_each += line["quantity_each"]

        po["status"] = "DELIVERED"
        po_event(
            self._outbox,
            GOODS_RECEIVED,
            po,
            total_received_each,
            po.get("total_cost", 0),
        )
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": store_id,
            "status": "DELIVERED",
            "total_received_each": total_received_each,
            "anomaly": None,
        }
        self._remember(event_id, idempotency_key, data)
        return deepcopy(data)

    def _receive_before_dispatch(self, event_id, idempotency_key, po, shipment_id):
        """Out of order: remember the pending receipt, move nothing yet."""
        po_id = po["po_id"]
        total_received_each = sum(line["quantity_each"] for line in po["lines"])
        self._shipments.record_pending_receipt(po_id, shipment_id)
        po["status"] = "RECEIPT_PENDING_DISPATCH"
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": po["store_id"],
            "status": "RECEIPT_PENDING_DISPATCH",
            "total_received_each": total_received_each,
            "anomaly": "OUT_OF_ORDER_RECEIPT",
        }
        self._remember(event_id, idempotency_key, data)
        return deepcopy(data)

    # ------------------------------------ record_store_discrepancy_receipt
    def record_store_discrepancy_receipt(self, request):
        receipt_id = require_non_empty_str(request, "receipt_id")
        po_id = require_non_empty_str(request, "po_id")
        sku_id = require_non_empty_str(request, "sku_id")
        good_each = require_strict_int(request, "good_each", minimum=0)
        damaged_each = require_strict_int(request, "damaged_each", minimum=0)

        if receipt_id in self._receipt_ids:
            raise ApiError(
                DUPLICATE_ID, "receipt already exists: {}".format(receipt_id)
            )

        po = self._replenishment.require_po(po_id)
        if po["status"] != "DISPATCHED":
            raise ApiError(
                INVALID_STATE,
                "po {} cannot record a discrepancy receipt in status {}".format(
                    po_id, po["status"]
                ),
            )

        shipped_each = 0
        matched = False
        for line in po["lines"]:
            if line["sku_id"] == sku_id:
                shipped_each += line["quantity_each"]
                matched = True
        if not matched:
            raise ApiError(
                NOT_FOUND, "po {} has no line for sku {}".format(po_id, sku_id)
            )

        if good_each + damaged_each > shipped_each:
            raise ApiError(
                VALIDATION_ERROR,
                "good_each ({}) + damaged_each ({}) exceeds shipped_each ({})".format(
                    good_each, damaged_each, shipped_each
                ),
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        store_id = po["store_id"]
        store_bucket = store_on_hand_bucket(store_id)

        # Conservation: every shipped unit leaves IN_TRANSIT exactly once.
        available = self._ledger.balance(IN_TRANSIT, sku_id)
        if available < good_each + loss_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient in-transit stock for sku {} on po {} "
                "(have {}, need {})".format(
                    sku_id, po_id, available, good_each + loss_each
                ),
            )

        if good_each > 0:
            movement_id = self._ledger.unique_movement_id(
                "DISCREPANCY:{}:GOOD".format(receipt_id)
            )
            self._ledger.record(
                movement_id, IN_TRANSIT, store_bucket, sku_id, good_each
            )
        if loss_each > 0:
            movement_id = self._ledger.unique_movement_id(
                "DISCREPANCY:{}:LOSS".format(receipt_id)
            )
            self._ledger.record(
                movement_id, IN_TRANSIT, LOSS_UNSELLABLE, sku_id, loss_each
            )

        status = "DELIVERED_WITH_DISCREPANCY" if loss_each > 0 else "DELIVERED"
        po["status"] = status
        self._receipt_ids.add(receipt_id)
        unit_price = self._replenishment.unit_price_for(po_id)
        # Discrepancies are PO-scoped, like every other PO-flow event: the
        # entity is the PO the loss was recorded against.
        self._outbox.append(
            DISCREPANCY_RECORDED,
            po_id,
            store_id=store_id,
            dc_id=po.get("dc_id"),
            sku_id=sku_id,
            quantity_each=loss_each,
            amount=loss_each * unit_price,
        )
        return {
            "receipt_id": receipt_id,
            "po_id": po_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "shipped_each": shipped_each,
            "good_each": good_each,
            "damaged_each": damaged_each,
            "short_each": short_each,
            "status": status,
        }
