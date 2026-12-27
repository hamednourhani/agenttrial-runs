"""WMS shipment event ingestion with idempotent dispatch handling.

Normal flow: a ``RESERVED`` PO moves ``DC:<dc>:RESERVED`` -> ``IN_TRANSIT``
and becomes ``DISPATCHED``. If the store receipt arrived first the PO is
``RECEIPT_PENDING_DISPATCH``; the dispatch then executes both ledger legs
(``RESERVED`` -> ``IN_TRANSIT`` -> ``STORE:<store>:ON_HAND``) and the PO
lands directly in ``DELIVERED``, converging to the normal-order balances.
"""

from copy import deepcopy

from . import outbox
from .errors import DomainError
from .validation import (
    IN_TRANSIT,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    get_nonempty_str,
    store_on_hand_bucket,
)

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"


def op_ingest_wms_dispatch(state, request):
    event_id = get_nonempty_str(request, "event_id")
    idempotency_key = get_nonempty_str(request, "idempotency_key")
    po_id = get_nonempty_str(request, "po_id")
    shipment_id = get_nonempty_str(request, "shipment_id")

    # Idempotency invariant: replay the exact original success response.
    cached = state.wms_by_event_id.get(event_id)
    if cached is None:
        cached = state.wms_by_idempotency_key.get(idempotency_key)
    if cached is not None:
        return deepcopy(cached)

    po = state.pos.get(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {po_id}")

    status = po["status"]
    if status == PO_STATUS_RESERVED:
        data = _dispatch_reserved(
            state, po, po_id, event_id, idempotency_key, shipment_id
        )
    elif status == PO_STATUS_RECEIPT_PENDING_DISPATCH:
        data = _dispatch_pending_receipt(
            state, po, po_id, event_id, idempotency_key, shipment_id
        )
    elif status == PO_STATUS_STAGED:
        data = _dispatch_staged(
            state, po, po_id, event_id, idempotency_key, shipment_id
        )
    else:
        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot be dispatched from status {status}",
        )

    state.wms_by_event_id[event_id] = deepcopy(data)
    state.wms_by_idempotency_key[idempotency_key] = deepcopy(data)
    return data


def _reserve_line_balances(state, po, reserved_bucket):
    """Verify every line has its reserved stock before any mutation."""
    for line in po["lines"]:
        reserved = state.ledger.balance(reserved_bucket, line["sku_id"])
        if reserved < line["quantity_each"]:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient reserved stock in {reserved_bucket} for "
                f"{line['sku_id']}: reserved={reserved}, "
                f"required={line['quantity_each']}",
            )


def _dispatch_reserved(state, po, po_id, event_id, idempotency_key, shipment_id):
    dc_id = po["dc_id"]
    reserved_bucket = dc_reserved_bucket(dc_id)
    _reserve_line_balances(state, po, reserved_bucket)

    total_dispatched = 0
    for index, line in enumerate(po["lines"]):
        movement_id = state.ledger.unique_movement_id(
            f"WMS:{event_id}:LINE:{index + 1}"
        )
        state.ledger.apply(
            movement_id,
            reserved_bucket,
            IN_TRANSIT,
            line["sku_id"],
            line["quantity_each"],
        )
        total_dispatched += line["quantity_each"]

    po["status"] = PO_STATUS_DISPATCHED
    state.po_shipment_ids[po_id] = shipment_id
    outbox.emit_po_event(
        state,
        outbox.EVENT_PO_DISPATCHED,
        po_id,
        po,
        total_dispatched,
        po["total_cost"],
    )
    return {
        "event_id": event_id,
        "idempotency_key": idempotency_key,
        "po_id": po_id,
        "shipment_id": shipment_id,
        "dc_id": dc_id,
        "status": PO_STATUS_DISPATCHED,
        "total_dispatched_each": total_dispatched,
    }


def _dispatch_staged(state, po, po_id, event_id, idempotency_key, shipment_id):
    """Cross-docked PO: ship straight from outbound staging to ``IN_TRANSIT``."""
    dc_id = po["dc_id"]
    staging_bucket = dc_outbound_staging_bucket(dc_id)
    _reserve_line_balances(state, po, staging_bucket)

    total_dispatched = 0
    for index, line in enumerate(po["lines"]):
        movement_id = state.ledger.unique_movement_id(
            f"WMS:{event_id}:LINE:{index + 1}"
        )
        state.ledger.apply(
            movement_id,
            staging_bucket,
            IN_TRANSIT,
            line["sku_id"],
            line["quantity_each"],
        )
        total_dispatched += line["quantity_each"]

    po["status"] = PO_STATUS_DISPATCHED
    state.po_shipment_ids[po_id] = shipment_id
    outbox.emit_po_event(
        state,
        outbox.EVENT_PO_DISPATCHED,
        po_id,
        po,
        total_dispatched,
        po["total_cost"],
    )
    return {
        "event_id": event_id,
        "idempotency_key": idempotency_key,
        "po_id": po_id,
        "shipment_id": shipment_id,
        "dc_id": dc_id,
        "status": PO_STATUS_DISPATCHED,
        "total_dispatched_each": total_dispatched,
    }


def _dispatch_pending_receipt(
    state, po, po_id, event_id, idempotency_key, shipment_id
):
    pending = state.pending_receipts.get(po_id)
    expected_shipment = pending["shipment_id"] if pending is not None else None
    if expected_shipment != shipment_id:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"shipment_id mismatch for po {po_id}: pending receipt expects "
            f"{expected_shipment!r}, got {shipment_id!r}",
        )

    dc_id = po["dc_id"]
    store_id = po["store_id"]
    reserved_bucket = dc_reserved_bucket(dc_id)
    store_bucket = store_on_hand_bucket(store_id)
    _reserve_line_balances(state, po, reserved_bucket)

    total_dispatched = 0
    for index, line in enumerate(po["lines"]):
        quantity_each = line["quantity_each"]
        sku_id = line["sku_id"]
        state.ledger.apply(
            state.ledger.unique_movement_id(
                f"WMS:{event_id}:LINE:{index + 1}:RESERVED_TO_TRANSIT"
            ),
            reserved_bucket,
            IN_TRANSIT,
            sku_id,
            quantity_each,
        )
        state.ledger.apply(
            state.ledger.unique_movement_id(
                f"WMS:{event_id}:LINE:{index + 1}:TRANSIT_TO_STORE"
            ),
            IN_TRANSIT,
            store_bucket,
            sku_id,
            quantity_each,
        )
        total_dispatched += quantity_each

    po["status"] = PO_STATUS_DELIVERED
    state.po_shipment_ids[po_id] = shipment_id
    outbox.emit_po_event(
        state,
        outbox.EVENT_PO_DISPATCHED,
        po_id,
        po,
        total_dispatched,
        po["total_cost"],
    )
    return {
        "event_id": event_id,
        "idempotency_key": idempotency_key,
        "po_id": po_id,
        "shipment_id": shipment_id,
        "dc_id": dc_id,
        "status": PO_STATUS_DELIVERED,
        "total_dispatched_each": total_dispatched,
    }
