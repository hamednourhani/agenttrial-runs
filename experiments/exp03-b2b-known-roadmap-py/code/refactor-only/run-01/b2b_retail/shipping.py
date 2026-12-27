"""WMS shipment event ingestion with idempotency (Part 5).

Also converges out-of-order store receipts: when a store receipt arrives
before its dispatch, the PO parks in ``RECEIPT_PENDING_DISPATCH`` and the
dispatch then executes both ledger legs (reserved -> in transit -> store).

Cross-docked POs are staged in ``OUTBOUND_STAGING`` instead of ``RESERVED``;
both statuses dispatch through the same movement path.
"""

from .constants import (
    IN_TRANSIT,
    PO_STATUS_DELIVERED,
    PO_STATUS_DISPATCHED,
    PO_STATUS_RECEIPT_PENDING_DISPATCH,
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .idempotency import IdempotencyLog
from .ledger import move_lines
from .outbox import (
    EVENT_PO_DISPATCHED,
    emit_goods_received,
    emit_po_event,
    po_sku_id,
)
from .purchasing import po_line_entries, po_total_each
from .validation import DomainError, require_str_field

# PO statuses that hold outbound stock ready to leave the DC, mapped to the
# bucket that stock awaits dispatch in.
_DISPATCH_SOURCE_BUCKETS = {
    PO_STATUS_RESERVED: dc_reserved_bucket,
    PO_STATUS_STAGED: dc_outbound_staging_bucket,
}


def dispatch_source_bucket(po):
    """Bucket a PO's outbound stock leaves from, or ``None`` if not dispatchable."""
    bucket_for_dc = _DISPATCH_SOURCE_BUCKETS.get(po["status"])
    return None if bucket_for_dc is None else bucket_for_dc(po["dc_id"])


class ShippingService:
    """Idempotent dispatch ingestion moving waiting stock to ``IN_TRANSIT``."""

    def __init__(self, replenishment, ledger, outbox):
        self._replenishment = replenishment
        self._ledger = ledger
        self._outbox = outbox
        self._log = IdempotencyLog()

    def ingest_wms_dispatch(self, request):
        event_id = require_str_field(request, "event_id")
        idempotency_key = require_str_field(request, "idempotency_key")
        po_id = require_str_field(request, "po_id")
        shipment_id = require_str_field(request, "shipment_id")

        cached = self._log.lookup(event_id, idempotency_key)
        if cached is not None:
            return cached

        po = self._replenishment.require_po(po_id)
        if po["status"] == PO_STATUS_RECEIPT_PENDING_DISPATCH:
            return self._converge_pending_receipt(
                po, shipment_id, event_id, idempotency_key
            )
        source_bucket = dispatch_source_bucket(po)
        if source_bucket is None:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{po_id}' in status '{po['status']}' cannot be dispatched",
            )

        total_dispatched_each = self._dispatch_leg(po, source_bucket)
        self._replenishment.record_dispatch_shipment(po_id, shipment_id)
        self._replenishment.set_po_status(po_id, PO_STATUS_DISPATCHED)
        self._emit_dispatched(po, total_dispatched_each)
        return self._remember(
            event_id,
            idempotency_key,
            po,
            shipment_id,
            PO_STATUS_DISPATCHED,
            total_dispatched_each,
        )

    def _converge_pending_receipt(self, po, shipment_id, event_id, idempotency_key):
        """Execute both ledger legs for a receipt that arrived out of order."""
        po_id = po["po_id"]
        pending_shipment_id = self._replenishment.pending_receipt_shipment_id(po_id)
        if shipment_id != pending_shipment_id:
            raise DomainError(
                "SHIPMENT_MISMATCH",
                f"dispatch shipment '{shipment_id}' does not match pending "
                f"receipt shipment '{pending_shipment_id}' for PO '{po_id}'",
            )

        total_dispatched_each = self._dispatch_leg(
            po, dc_reserved_bucket(po["dc_id"])
        )
        move_lines(
            self._ledger,
            f"PO:{po_id}:RECEIVE",
            IN_TRANSIT,
            store_on_hand_bucket(po["store_id"]),
            po_line_entries(po),
        )
        self._replenishment.record_dispatch_shipment(po_id, shipment_id)
        self._replenishment.clear_pending_receipt(po_id)
        self._replenishment.set_po_status(po_id, PO_STATUS_DELIVERED)
        self._emit_dispatched(po, total_dispatched_each)
        emit_goods_received(self._outbox, po, po_total_each(po))
        return self._remember(
            event_id,
            idempotency_key,
            po,
            shipment_id,
            PO_STATUS_DELIVERED,
            total_dispatched_each,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _emit_dispatched(self, po, total_dispatched_each):
        """Append the ``PO_DISPATCHED`` event for a PO leaving the DC."""
        emit_po_event(
            self._outbox,
            EVENT_PO_DISPATCHED,
            po,
            po_sku_id(po),
            total_dispatched_each,
            po["total_cost"],
        )

    def _dispatch_leg(self, po, source_bucket):
        """Move every line of ``po`` into ``IN_TRANSIT``; return total Each."""
        return move_lines(
            self._ledger,
            f"PO:{po['po_id']}:DISPATCH",
            source_bucket,
            IN_TRANSIT,
            po_line_entries(po),
        )

    def _remember(
        self, event_id, idempotency_key, po, shipment_id, status, total_dispatched_each
    ):
        """Shape the dispatch response and cache it under both identifiers."""
        return self._log.remember(
            event_id,
            idempotency_key,
            {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po["po_id"],
                "shipment_id": shipment_id,
                "dc_id": po["dc_id"],
                "status": status,
                "total_dispatched_each": total_dispatched_each,
            },
        )

