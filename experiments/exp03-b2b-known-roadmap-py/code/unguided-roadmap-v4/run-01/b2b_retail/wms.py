"""Idempotent ingestion of WMS dispatch notifications.

A WMS dispatch either moves reserved DC stock into ``IN_TRANSIT`` (normal
order) or, when a store receipt already arrived ahead of the dispatch, closes
both ledger legs and the PO in a single step (out-of-order handling).
"""

from .errors import DomainError
from .ledger import IN_TRANSIT, dc_outbound_staging, dc_reserved, store_on_hand
from .orders import (
    DELIVERED,
    DISPATCHED,
    RECEIPT_PENDING_DISPATCH,
    RESERVED,
    STAGED,
)
from .validation import require_str


def _copy_dispatch(data):
    return {
        "event_id": data["event_id"],
        "idempotency_key": data["idempotency_key"],
        "po_id": data["po_id"],
        "shipment_id": data["shipment_id"],
        "dc_id": data["dc_id"],
        "status": data["status"],
        "total_dispatched_each": data["total_dispatched_each"],
    }


class ShipmentState:
    """Shared cross-event state linking dispatches with store receipts."""

    def __init__(self):
        # po_id -> shipment_id carried by the WMS dispatch notification.
        self.dispatched_shipments = {}
        # po_id -> shipment_id of a store receipt that arrived before dispatch.
        self.pending_receipts = {}


class DispatchService:
    """Moves reserved DC stock to IN_TRANSIT exactly once per dispatch event."""

    def __init__(self, master, ledger, orders, state=None, outbox=None):
        self.master = master
        self.ledger = ledger
        self.orders = orders
        self.state = state if state is not None else ShipmentState()
        self.outbox = outbox
        # Single idempotency namespace: both event_id and idempotency_key map to
        # the original success response of a previously succeeded dispatch.
        self._responses = {}

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _emit_dispatched(self, po, total_dispatched):
        """Append the PO_DISPATCHED outbox event (Release 11)."""
        if self.outbox is None:
            return
        self.outbox.append_po(
            "PO_DISPATCHED", po, total_dispatched, po.get("total_cost", 0)
        )

    def _cache(self, event_id, idempotency_key, data):
        stored = dict(data)
        self._responses[event_id] = stored
        self._responses[idempotency_key] = stored
        return _copy_dispatch(stored)

    def _dispatch_reserved(self, po, po_id, event_id, idempotency_key, shipment_id):
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved(dc_id)

        # Validate every line before touching the ledger (atomicity).
        for line in po["lines"]:
            if self.ledger.balance(reserved_bucket, line["sku_id"]) < line[
                "quantity_each"
            ]:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    f"insufficient reserved stock for {line['sku_id']} in {dc_id}",
                )

        total_dispatched = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            movement_id = self.ledger.next_movement_id(f"WMS:{event_id}")
            self.ledger.apply(
                movement_id,
                reserved_bucket,
                IN_TRANSIT,
                line["sku_id"],
                quantity_each,
            )
            total_dispatched += quantity_each

        self.orders.set_status(po_id, DISPATCHED)
        self.state.dispatched_shipments[po_id] = shipment_id

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": DISPATCHED,
            "total_dispatched_each": total_dispatched,
        }
        self._emit_dispatched(po, total_dispatched)
        return self._cache(event_id, idempotency_key, data)

    def _dispatch_staged(self, po, po_id, event_id, idempotency_key, shipment_id):
        """Cross-docked PO: OUTBOUND_STAGING -> IN_TRANSIT."""
        dc_id = po["dc_id"]
        staging_bucket = dc_outbound_staging(dc_id)

        # Validate every line before touching the ledger (atomicity).
        for line in po["lines"]:
            if self.ledger.balance(staging_bucket, line["sku_id"]) < line[
                "quantity_each"
            ]:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    f"insufficient staged stock for {line['sku_id']} in {dc_id}",
                )

        total_dispatched = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            movement_id = self.ledger.next_movement_id(f"WMS:{event_id}")
            self.ledger.apply(
                movement_id,
                staging_bucket,
                IN_TRANSIT,
                line["sku_id"],
                quantity_each,
            )
            total_dispatched += quantity_each

        self.orders.set_status(po_id, DISPATCHED)
        self.state.dispatched_shipments[po_id] = shipment_id

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": DISPATCHED,
            "total_dispatched_each": total_dispatched,
        }
        self._emit_dispatched(po, total_dispatched)
        return self._cache(event_id, idempotency_key, data)

    def _dispatch_pending_receipt(
        self, po, po_id, event_id, idempotency_key, shipment_id
    ):
        pending_shipment = self.state.pending_receipts.get(po_id)
        if shipment_id != pending_shipment:
            raise DomainError(
                "SHIPMENT_MISMATCH",
                f"shipment_id {shipment_id} does not match pending receipt "
                f"shipment {pending_shipment} for po {po_id}",
            )

        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved(dc_id)
        store_bucket = store_on_hand(po["store_id"])

        # Validate every line before touching the ledger (atomicity).
        for line in po["lines"]:
            if self.ledger.balance(reserved_bucket, line["sku_id"]) < line[
                "quantity_each"
            ]:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    f"insufficient reserved stock for {line['sku_id']} in {dc_id}",
                )

        # Both ledger legs execute together so IN_TRANSIT never goes negative.
        total_dispatched = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            sku_id = line["sku_id"]
            movement_id = self.ledger.next_movement_id(f"WMS:{event_id}")
            self.ledger.apply(
                movement_id, reserved_bucket, IN_TRANSIT, sku_id, quantity_each
            )
            movement_id = self.ledger.next_movement_id(f"WMS:{event_id}")
            self.ledger.apply(
                movement_id, IN_TRANSIT, store_bucket, sku_id, quantity_each
            )
            total_dispatched += quantity_each

        self.orders.set_status(po_id, DELIVERED)
        self.state.dispatched_shipments[po_id] = shipment_id
        self.state.pending_receipts.pop(po_id, None)

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": DELIVERED,
            "total_dispatched_each": total_dispatched,
        }
        self._emit_dispatched(po, total_dispatched)
        return self._cache(event_id, idempotency_key, data)

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def ingest_wms_dispatch(self, request):
        event_id = require_str(request, "event_id")
        idempotency_key = require_str(request, "idempotency_key")
        po_id = require_str(request, "po_id")
        shipment_id = require_str(request, "shipment_id")

        # Idempotency invariant: replay the original success untouched.
        cached = self._responses.get(event_id)
        if cached is not None:
            return _copy_dispatch(cached)
        cached = self._responses.get(idempotency_key)
        if cached is not None:
            return _copy_dispatch(cached)

        po = self.orders.get_po_record(po_id)
        status = po["status"]

        if status == RESERVED:
            return self._dispatch_reserved(
                po, po_id, event_id, idempotency_key, shipment_id
            )
        if status == STAGED:
            return self._dispatch_staged(
                po, po_id, event_id, idempotency_key, shipment_id
            )
        if status == RECEIPT_PENDING_DISPATCH:
            return self._dispatch_pending_receipt(
                po, po_id, event_id, idempotency_key, shipment_id
            )

        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot be dispatched from status {status}",
        )
