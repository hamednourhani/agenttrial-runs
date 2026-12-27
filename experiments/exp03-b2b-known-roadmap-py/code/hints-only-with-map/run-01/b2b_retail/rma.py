"""Reverse logistics (RMA): store -> DC quarantine -> restock or vendor return.

Stock leaves ``STORE:<store_id>:ON_HAND`` into ``DC:<dc_id>:QUARANTINE`` on
creation. Disposal either restocks the DC (``DC:<dc_id>:AVAILABLE``) or
returns the units to the vendor (``VENDOR_CREDIT:<supplier_id>``). Either way
the store's used credit is reversed by the RMA's total credit (floored at 0)
against the ``(store_id, supplier_id)`` bucket of the RMA's SKU.
"""

from copy import deepcopy

from . import credit, outbox
from .errors import DomainError
from .master_data import require_dc, require_sku, require_store
from .reconciliation import is_frozen
from .uom import convert_sku_quantity
from .validation import (
    dc_available_bucket,
    dc_quarantine_bucket,
    get_enum_str,
    get_non_negative_int,
    get_nonempty_str,
    get_positive_int,
    get_unit,
    store_on_hand_bucket,
    vendor_credit_bucket,
)

RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
VALID_DISPOSITIONS = (DISPOSITION_RESTOCK, DISPOSITION_RETURN_TO_VENDOR)


def _require_rma(state, rma_id):
    rma = state.rmas.get(rma_id)
    if rma is None:
        raise DomainError("NOT_FOUND", f"rma not found: {rma_id}")
    return rma


def op_create_rma(state, request):
    rma_id = get_nonempty_str(request, "rma_id")
    store_id = get_nonempty_str(request, "store_id")
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    unit_credit = get_non_negative_int(request, "unit_credit")
    reason = get_nonempty_str(request, "reason")

    if rma_id in state.rmas:
        raise DomainError("DUPLICATE_ID", f"rma already exists: {rma_id}")
    require_store(state, store_id)
    require_dc(state, dc_id)
    sku = require_sku(state, sku_id)

    quantity_each = convert_sku_quantity(sku, quantity, unit)
    store_bucket = store_on_hand_bucket(store_id)
    on_hand = state.ledger.balance(store_bucket, sku_id)
    if on_hand < quantity_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {store_bucket} for {sku_id}: "
            f"available={on_hand}, requested={quantity_each}",
        )

    movement_id = state.ledger.unique_movement_id(f"RMA:{rma_id}:QUARANTINE")
    state.ledger.apply(
        movement_id,
        store_bucket,
        dc_quarantine_bucket(dc_id),
        sku_id,
        quantity_each,
    )

    record = {
        "rma_id": rma_id,
        "store_id": store_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "quantity_each": quantity_each,
        "total_credit": quantity_each * unit_credit,
        "reason": reason,
        "status": RMA_STATUS_IN_QUARANTINE,
    }
    state.rmas[rma_id] = record
    outbox.append_event(
        state,
        outbox.EVENT_RMA_CREATED,
        rma_id,
        store_id=store_id,
        dc_id=dc_id,
        sku_id=sku_id,
        quantity_each=quantity_each,
        amount=record["total_credit"],
    )
    return deepcopy(record)


def op_dispose_rma(state, request):
    rma_id = get_nonempty_str(request, "rma_id")
    disposition = get_enum_str(request, "disposition", VALID_DISPOSITIONS)
    rma = _require_rma(state, rma_id)

    if rma["status"] != RMA_STATUS_IN_QUARANTINE:
        raise DomainError(
            "INVALID_STATE",
            f"rma {rma_id} cannot be disposed from status {rma['status']}",
        )

    dc_id = rma["dc_id"]
    sku_id = rma["sku_id"]
    quantity_each = rma["quantity_each"]
    quarantine_bucket = dc_quarantine_bucket(dc_id)
    sku = require_sku(state, sku_id)

    if disposition == DISPOSITION_RESTOCK:
        if is_frozen(state, dc_id, sku_id):
            raise DomainError(
                "INVALID_STATE",
                f"stock for sku {sku_id} at dc {dc_id} is frozen "
                f"pending reconciliation",
            )
        target_bucket = dc_available_bucket(dc_id)
        status = RMA_STATUS_RESTOCKED
    else:
        target_bucket = vendor_credit_bucket(sku["supplier_id"])
        status = RMA_STATUS_RETURNED_TO_VENDOR

    quarantined = state.ledger.balance(quarantine_bucket, sku_id)
    if quarantined < quantity_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {quarantine_bucket} for {sku_id}: "
            f"available={quarantined}, required={quantity_each}",
        )

    movement_id = state.ledger.unique_movement_id(
        f"RMA:{rma_id}:{disposition}"
    )
    state.ledger.apply(
        movement_id, quarantine_bucket, target_bucket, sku_id, quantity_each
    )

    rma["status"] = status
    credit.refund(
        state, rma["store_id"], sku["supplier_id"], rma["total_credit"]
    )
    outbox.append_event(
        state,
        outbox.EVENT_RMA_DISPOSED,
        rma_id,
        store_id=rma["store_id"],
        dc_id=dc_id,
        sku_id=sku_id,
        quantity_each=quantity_each,
        amount=rma["total_credit"],
    )

    data = deepcopy(rma)
    # Reported as the sum of credit_used across every supplier of the store.
    data["store_credit_used"] = credit.total_credit_used(state, rma["store_id"])
    return data
