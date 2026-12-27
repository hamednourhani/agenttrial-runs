"""Store receipt ingestion (idempotent, order-independent) and discrepancies.

``ingest_store_receipt`` may arrive either after a WMS dispatch (normal order)
or before it (out of order). In the out-of-order case the receipt is parked
with **zero** ledger movements and the PO moves to
``RECEIPT_PENDING_DISPATCH``; the later ``ingest_wms_dispatch`` then executes
both ledger legs, so the final balances are identical to the normal order.
"""

from copy import deepcopy

from . import outbox
from .errors import DomainError
from .validation import (
    IN_TRANSIT,
    LOSS_UNSELLABLE,
    get_non_negative_int,
    get_nonempty_str,
    store_on_hand_bucket,
)

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"

ANOMALY_OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"


def _po_total_each(po):
    return sum(line["quantity_each"] for line in po["lines"])


def _shipped_each_for(po, sku_id):
    """Total ``Each`` quantity of *sku_id* across the PO lines, or ``None``."""
    total = 0
    found = False
    for line in po["lines"]:
        if line["sku_id"] == sku_id:
            total += line["quantity_each"]
            found = True
    return total if found else None


# --- Idempotent store receipt ingestion -------------------------------------
def op_ingest_store_receipt(state, request):
    event_id = get_nonempty_str(request, "event_id")
    idempotency_key = get_nonempty_str(request, "idempotency_key")
    po_id = get_nonempty_str(request, "po_id")
    shipment_id = get_nonempty_str(request, "shipment_id")

    # Idempotency invariant: replay the exact original success response.
    cached = state.store_receipt_by_event_id.get(event_id)
    if cached is None:
        cached = state.store_receipt_by_idempotency_key.get(idempotency_key)
    if cached is not None:
        return deepcopy(cached)

    po = state.pos.get(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {po_id}")

    status = po["status"]
    store_id = po["store_id"]

    if status == PO_STATUS_DISPATCHED:
        expected_shipment = state.po_shipment_ids.get(po_id)
        if expected_shipment != shipment_id:
            raise DomainError(
                "INVALID_ARGUMENT",
                f"shipment_id mismatch for po {po_id}: "
                f"expected {expected_shipment!r}, got {shipment_id!r}",
            )
        # Conservation guard: never let IN_TRANSIT go negative.
        for line in po["lines"]:
            in_transit = state.ledger.balance(IN_TRANSIT, line["sku_id"])
            if in_transit < line["quantity_each"]:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    f"insufficient stock in {IN_TRANSIT} for {line['sku_id']}: "
                    f"available={in_transit}, required={line['quantity_each']}",
                )

        store_bucket = store_on_hand_bucket(store_id)
        total_received = 0
        for index, line in enumerate(po["lines"]):
            movement_id = state.ledger.unique_movement_id(
                f"RECEIPT:{event_id}:LINE:{index + 1}"
            )
            state.ledger.apply(
                movement_id,
                IN_TRANSIT,
                store_bucket,
                line["sku_id"],
                line["quantity_each"],
            )
            total_received += line["quantity_each"]
        po["status"] = PO_STATUS_DELIVERED
        outbox.emit_po_event(
            state,
            outbox.EVENT_GOODS_RECEIVED,
            po_id,
            po,
            total_received,
            po["total_cost"],
        )
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": store_id,
            "status": PO_STATUS_DELIVERED,
            "total_received_each": total_received,
            "anomaly": None,
        }
    elif status == PO_STATUS_RESERVED:
        # Out of order: park the receipt, append no ledger movement.
        total_received = _po_total_each(po)
        state.pending_receipts[po_id] = {
            "po_id": po_id,
            "shipment_id": shipment_id,
        }
        po["status"] = PO_STATUS_RECEIPT_PENDING_DISPATCH
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "store_id": store_id,
            "status": PO_STATUS_RECEIPT_PENDING_DISPATCH,
            "total_received_each": total_received,
            "anomaly": ANOMALY_OUT_OF_ORDER_RECEIPT,
        }
    else:
        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot accept a store receipt from status {status}",
        )

    state.store_receipt_by_event_id[event_id] = deepcopy(data)
    state.store_receipt_by_idempotency_key[idempotency_key] = deepcopy(data)
    return data


# --- Store receipt discrepancies --------------------------------------------
def op_record_store_discrepancy_receipt(state, request):
    receipt_id = get_nonempty_str(request, "receipt_id")
    po_id = get_nonempty_str(request, "po_id")
    sku_id = get_nonempty_str(request, "sku_id")
    good_each = get_non_negative_int(request, "good_each")
    damaged_each = get_non_negative_int(request, "damaged_each")

    if receipt_id in state.discrepancy_receipts:
        raise DomainError(
            "DUPLICATE_ID", f"receipt already recorded: {receipt_id}"
        )
    po = state.pos.get(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {po_id}")
    if po["status"] != PO_STATUS_DISPATCHED:
        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot record a discrepancy receipt from status "
            f"{po['status']}",
        )

    shipped_each = _shipped_each_for(po, sku_id)
    if shipped_each is None:
        raise DomainError(
            "NOT_FOUND", f"po {po_id} has no line for sku {sku_id}"
        )
    if good_each + damaged_each > shipped_each:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"good_each + damaged_each ({good_each + damaged_each}) exceeds "
            f"shipped_each ({shipped_each}) for po {po_id}",
        )
    short_each = shipped_each - good_each - damaged_each
    loss_each = damaged_each + short_each

    # Conservation guard: the shipped units must be sitting in IN_TRANSIT.
    in_transit = state.ledger.balance(IN_TRANSIT, sku_id)
    if in_transit < good_each + loss_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {IN_TRANSIT} for {sku_id}: "
            f"available={in_transit}, required={good_each + loss_each}",
        )

    store_id = po["store_id"]
    if good_each > 0:
        movement_id = state.ledger.unique_movement_id(
            f"RECEIPT:{receipt_id}:GOOD"
        )
        state.ledger.apply(
            movement_id,
            IN_TRANSIT,
            store_on_hand_bucket(store_id),
            sku_id,
            good_each,
        )
    if loss_each > 0:
        movement_id = state.ledger.unique_movement_id(
            f"RECEIPT:{receipt_id}:LOSS"
        )
        state.ledger.apply(
            movement_id,
            IN_TRANSIT,
            LOSS_UNSELLABLE,
            sku_id,
            loss_each,
        )

    status = (
        PO_STATUS_DELIVERED_WITH_DISCREPANCY
        if loss_each > 0
        else PO_STATUS_DELIVERED
    )
    po["status"] = status
    record = {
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
    state.discrepancy_receipts[receipt_id] = record
    unit_price = state.po_unit_prices.get(po_id, 0)
    outbox.append_event(
        state,
        outbox.EVENT_DISCREPANCY_RECORDED,
        po_id,
        store_id=store_id,
        dc_id=po["dc_id"],
        sku_id=sku_id,
        quantity_each=loss_each,
        amount=loss_each * unit_price,
    )
    return deepcopy(record)
