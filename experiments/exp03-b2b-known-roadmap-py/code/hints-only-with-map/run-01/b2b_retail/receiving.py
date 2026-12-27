"""Inbound supplier receiving: supplier POs (EDI 855) and DC GRNs."""

from copy import deepcopy

from . import outbox
from .errors import DomainError
from .master_data import require_dc, require_sku, require_supplier
from .order_rules import moq_for
from .uom import (
    convert_supplier_quantity,
    is_valid_supplier_for_sku,
    pack_for_supplier,
)
from .validation import (
    EXTERNAL_VENDOR,
    dc_available_bucket,
    get_nonempty_str,
    get_positive_int,
    get_unit,
)

SPO_CREATED = "CREATED"
SPO_ACKNOWLEDGED = "ACKNOWLEDGED"
SPO_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SPO_RECEIVED = "RECEIVED"

RECEIVABLE_STATUSES = (SPO_ACKNOWLEDGED, SPO_PARTIALLY_RECEIVED)


def op_create_supplier_po(state, request):
    spo_id = get_nonempty_str(request, "spo_id")
    supplier_id = get_nonempty_str(request, "supplier_id")
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    require_supplier(state, supplier_id)
    require_dc(state, dc_id)
    sku = require_sku(state, sku_id)
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    if spo_id in state.supplier_pos:
        raise DomainError("DUPLICATE_ID", f"supplier po already exists: {spo_id}")
    if not is_valid_supplier_for_sku(state, sku, supplier_id):
        raise DomainError(
            "SUPPLIER_MISMATCH",
            f"sku {sku_id} is supplied by {sku['supplier_id']}, not {supplier_id}",
        )
    ordered_each = convert_supplier_quantity(state, sku, quantity, unit, supplier_id)

    # Supplier case rule: whole cases of that supplier's pack only.
    units_per_case, _ = pack_for_supplier(state, sku, supplier_id)
    if ordered_each % units_per_case != 0:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"ordered quantity {ordered_each} for sku {sku_id} from {supplier_id} "
            f"must be a whole number of cases (units_per_case={units_per_case})",
        )

    # Per-(sku, supplier) minimum order quantity.
    moq_each = moq_for(state, sku_id, supplier_id)
    if ordered_each < moq_each:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"ordered quantity {ordered_each} for sku {sku_id} from {supplier_id} "
            f"is below moq_each={moq_each}",
        )
    record = {
        "spo_id": spo_id,
        "supplier_id": supplier_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "ordered_each": ordered_each,
        "received_each": 0,
        "status": SPO_CREATED,
    }
    state.supplier_pos[spo_id] = record
    return deepcopy(record)


def op_acknowledge_supplier_po(state, request):
    spo_id = get_nonempty_str(request, "spo_id")
    spo = state.supplier_pos.get(spo_id)
    if spo is None:
        raise DomainError("NOT_FOUND", f"supplier po not found: {spo_id}")
    if spo["status"] != SPO_CREATED:
        raise DomainError(
            "INVALID_STATE",
            f"supplier po {spo_id} cannot be acknowledged from status {spo['status']}",
        )
    spo["status"] = SPO_ACKNOWLEDGED
    return deepcopy(spo)


def op_receive_supplier_goods(state, request):
    grn_id = get_nonempty_str(request, "grn_id")
    spo_id = get_nonempty_str(request, "spo_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)

    if grn_id in state.grn_ids:
        raise DomainError("DUPLICATE_ID", f"grn already recorded: {grn_id}")
    spo = state.supplier_pos.get(spo_id)
    if spo is None:
        raise DomainError("NOT_FOUND", f"supplier po not found: {spo_id}")
    if spo["status"] not in RECEIVABLE_STATUSES:
        raise DomainError(
            "INVALID_STATE",
            f"supplier po {spo_id} cannot be received from status {spo['status']}",
        )
    sku = require_sku(state, spo["sku_id"])
    quantity_each = convert_supplier_quantity(
        state, sku, quantity, unit, spo["supplier_id"]
    )

    # Over-receipt invariant: checked before any ledger/state mutation.
    total_received = spo["received_each"] + quantity_each
    if total_received > spo["ordered_each"]:
        raise DomainError(
            "OVER_RECEIPT",
            f"receipt of {quantity_each} exceeds ordered {spo['ordered_each']} "
            f"for supplier po {spo_id} (already received {spo['received_each']})",
        )

    dc_id = spo["dc_id"]
    movement_id = state.ledger.unique_movement_id(f"GRN:{grn_id}")
    state.ledger.apply(
        movement_id,
        EXTERNAL_VENDOR,
        dc_available_bucket(dc_id),
        spo["sku_id"],
        quantity_each,
    )
    state.grn_ids.add(grn_id)
    spo["received_each"] = total_received
    spo["status"] = SPO_RECEIVED if total_received == spo["ordered_each"] else SPO_PARTIALLY_RECEIVED
    outbox.append_event(
        state,
        outbox.EVENT_SPO_RECEIVED,
        spo_id,
        store_id=None,
        dc_id=dc_id,
        sku_id=spo["sku_id"],
        quantity_each=quantity_each,
        amount=0,
    )

    return {
        "grn_id": grn_id,
        "spo_id": spo_id,
        "dc_id": dc_id,
        "sku_id": spo["sku_id"],
        "received_each": quantity_each,
        "total_received_each": total_received,
        "status": spo["status"],
    }
