"""WMS dispatch event ingestion with idempotency.

Dispatches normally consume ``DC:*:RESERVED`` into ``IN_TRANSIT``.  When a
store receipt for the PO already arrived out of order the PO waits in
``RECEIPT_PENDING_DISPATCH``; the dispatch then performs both ledger legs so
the store ends up with the stock without ever overdrawing ``IN_TRANSIT``.
"""

from copy import deepcopy

from .constants import (
    IN_TRANSIT,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .errors import ApiError, INSUFFICIENT_STOCK, INVALID_STATE
from .outbox import PO_DISPATCHED, po_event
from .validation import require_non_empty_str


class WmsEngine:
    def __init__(self, master, ledger, replenishment, shipment_state, outbox):
        self._master = master
        self._ledger = ledger
        self._replenishment = replenishment
        self._shipments = shipment_state
        self._outbox = outbox
        self._event_index = {}  # ("event", id) / ("key", id) -> cached response data

    def _cached(self, event_id, idempotency_key):
        cached = self._event_index.get(("event", event_id))
        if cached is not None:
            return deepcopy(cached)
        cached = self._event_index.get(("key", idempotency_key))
        if cached is not None:
            return deepcopy(cached)
        return None

    def ingest_wms_dispatch(self, request):
        event_id = require_non_empty_str(request, "event_id")
        idempotency_key = require_non_empty_str(request, "idempotency_key")

        # Idempotency: replay of a previously succeeded event returns the exact
        # original success payload with zero additional side effects.
        cached = self._cached(event_id, idempotency_key)
        if cached is not None:
            return cached

        po_id = require_non_empty_str(request, "po_id")
        shipment_id = require_non_empty_str(request, "shipment_id")

        po = self._replenishment.require_po(po_id)
        if po["status"] == "RECEIPT_PENDING_DISPATCH":
            return self._complete_pending_dispatch(
                event_id, idempotency_key, po, shipment_id
            )
        if po["status"] == "STAGED":
            return self._dispatch_staged(event_id, idempotency_key, po, shipment_id)
        if po["status"] != "RESERVED":
            raise ApiError(
                INVALID_STATE,
                "po {} cannot be dispatched in status {}".format(po_id, po["status"]),
            )

        reserved_bucket = dc_reserved_bucket(po["dc_id"])
        total_dispatched_each = 0
        # Validate availability for every line before touching the ledger so
        # the dispatch is all-or-nothing.
        for line in po["lines"]:
            available = self._ledger.balance(reserved_bucket, line["sku_id"])
            if available < line["quantity_each"]:
                raise ApiError(
                    INVALID_STATE,
                    "insufficient reserved stock for sku {} on po {}".format(
                        line["sku_id"], po_id
                    ),
                )
        for index, line in enumerate(po["lines"]):
            movement_id = self._ledger.unique_movement_id(
                "DISPATCH:{}:{}:{}".format(event_id, po_id, index)
            )
            self._ledger.record(
                movement_id,
                reserved_bucket,
                IN_TRANSIT,
                line["sku_id"],
                line["quantity_each"],
            )
            total_dispatched_each += line["quantity_each"]

        po["status"] = "DISPATCHED"
        self._shipments.record_dispatch(po_id, shipment_id)
        po_event(
            self._outbox,
            PO_DISPATCHED,
            po,
            total_dispatched_each,
            po.get("total_cost", 0),
        )
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": po["dc_id"],
            "status": "DISPATCHED",
            "total_dispatched_each": total_dispatched_each,
        }
        self._event_index[("event", event_id)] = deepcopy(data)
        self._event_index[("key", idempotency_key)] = deepcopy(data)
        return deepcopy(data)

    def _dispatch_staged(self, event_id, idempotency_key, po, shipment_id):
        """Cross-dock staged PO: staging bucket -> IN_TRANSIT."""
        po_id = po["po_id"]
        staging_bucket = dc_outbound_staging_bucket(po["dc_id"])

        totals_by_sku = {}
        for line in po["lines"]:
            totals_by_sku[line["sku_id"]] = (
                totals_by_sku.get(line["sku_id"], 0) + line["quantity_each"]
            )
        for sku_id, quantity_each in totals_by_sku.items():
            available = self._ledger.balance(staging_bucket, sku_id)
            if available < quantity_each:
                raise ApiError(
                    INVALID_STATE,
                    "insufficient staged stock for sku {} on po {} "
                    "(have {}, need {})".format(
                        sku_id, po_id, available, quantity_each
                    ),
                )

        total_dispatched_each = 0
        for index, line in enumerate(po["lines"]):
            movement_id = self._ledger.unique_movement_id(
                "DISPATCH:{}:{}:{}".format(event_id, po_id, index)
            )
            self._ledger.record(
                movement_id,
                staging_bucket,
                IN_TRANSIT,
                line["sku_id"],
                line["quantity_each"],
            )
            total_dispatched_each += line["quantity_each"]

        po["status"] = "DISPATCHED"
        self._shipments.record_dispatch(po_id, shipment_id)
        po_event(
            self._outbox,
            PO_DISPATCHED,
            po,
            total_dispatched_each,
            po.get("total_cost", 0),
        )
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": po["dc_id"],
            "status": "DISPATCHED",
            "total_dispatched_each": total_dispatched_each,
        }
        self._event_index[("event", event_id)] = deepcopy(data)
        self._event_index[("key", idempotency_key)] = deepcopy(data)
        return deepcopy(data)

    def _complete_pending_dispatch(self, event_id, idempotency_key, po, shipment_id):
        """Resolve an out-of-order receipt: dispatch and receipt in one step."""
        po_id = po["po_id"]
        pending_shipment = self._shipments.pending_shipment(po_id)
        if pending_shipment != shipment_id:
            raise ApiError(
                INVALID_STATE,
                "shipment {} does not match pending receipt shipment {} for po {}".format(
                    shipment_id, pending_shipment, po_id
                ),
            )

        reserved_bucket = dc_reserved_bucket(po["dc_id"])
        store_bucket = store_on_hand_bucket(po["store_id"])

        # Validate reserved availability for every line before touching the
        # ledger so the combined dispatch + receipt is all-or-nothing.
        totals_by_sku = {}
        for line in po["lines"]:
            totals_by_sku[line["sku_id"]] = (
                totals_by_sku.get(line["sku_id"], 0) + line["quantity_each"]
            )
        for sku_id, quantity_each in totals_by_sku.items():
            available = self._ledger.balance(reserved_bucket, sku_id)
            if available < quantity_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient reserved stock for sku {} on po {} "
                    "(have {}, need {})".format(
                        sku_id, po_id, available, quantity_each
                    ),
                )

        total_dispatched_each = 0
        for index, line in enumerate(po["lines"]):
            quantity_each = line["quantity_each"]
            dispatch_movement_id = self._ledger.unique_movement_id(
                "DISPATCH:{}:{}:{}".format(event_id, po_id, index)
            )
            self._ledger.record(
                dispatch_movement_id,
                reserved_bucket,
                IN_TRANSIT,
                line["sku_id"],
                quantity_each,
            )
            receipt_movement_id = self._ledger.unique_movement_id(
                "DISPATCH-RECEIPT:{}:{}:{}".format(event_id, po_id, index)
            )
            self._ledger.record(
                receipt_movement_id,
                IN_TRANSIT,
                store_bucket,
                line["sku_id"],
                quantity_each,
            )
            total_dispatched_each += quantity_each

        self._shipments.record_dispatch(po_id, shipment_id)
        po["status"] = "DELIVERED"
        po_event(
            self._outbox,
            PO_DISPATCHED,
            po,
            total_dispatched_each,
            po.get("total_cost", 0),
        )
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": po["dc_id"],
            "status": "DELIVERED",
            "total_dispatched_each": total_dispatched_each,
        }
        self._event_index[("event", event_id)] = deepcopy(data)
        self._event_index[("key", idempotency_key)] = deepcopy(data)
        return deepcopy(data)
