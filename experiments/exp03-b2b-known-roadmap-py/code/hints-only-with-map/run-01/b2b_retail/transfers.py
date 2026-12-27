"""Inter-DC stock rebalancing transfers through an explicit transit bucket.

Stock leaves ``DC:<from_dc_id>:AVAILABLE`` into ``IN_TRANSIT_INTER_DC`` on
initiation and lands in ``DC:<to_dc_id>:AVAILABLE`` on completion.
"""

from copy import deepcopy

from .errors import DomainError
from .master_data import require_dc, require_sku
from .reconciliation import is_frozen
from .uom import convert_sku_quantity
from .validation import (
    IN_TRANSIT_INTER_DC,
    dc_available_bucket,
    get_nonempty_str,
    get_positive_int,
    get_unit,
)

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"


def _transfer_public_view(record):
    return {
        "transfer_id": record["transfer_id"],
        "from_dc_id": record["from_dc_id"],
        "to_dc_id": record["to_dc_id"],
        "sku_id": record["sku_id"],
        "quantity_each": record["quantity_each"],
        "status": record["status"],
    }


def _require_transfer(state, transfer_id):
    transfer = state.dc_transfers.get(transfer_id)
    if transfer is None:
        raise DomainError("NOT_FOUND", f"transfer not found: {transfer_id}")
    return transfer


def op_initiate_dc_transfer(state, request):
    transfer_id = get_nonempty_str(request, "transfer_id")
    from_dc_id = get_nonempty_str(request, "from_dc_id")
    to_dc_id = get_nonempty_str(request, "to_dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)

    require_dc(state, from_dc_id)
    require_dc(state, to_dc_id)
    sku = require_sku(state, sku_id)

    if from_dc_id == to_dc_id:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"from_dc_id and to_dc_id must be distinct: {from_dc_id}",
        )
    if transfer_id in state.dc_transfers:
        raise DomainError(
            "DUPLICATE_ID", f"transfer already exists: {transfer_id}"
        )

    if is_frozen(state, from_dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {from_dc_id} is frozen "
            f"pending reconciliation",
        )
    if is_frozen(state, to_dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {to_dc_id} is frozen "
            f"pending reconciliation",
        )

    quantity_each = convert_sku_quantity(sku, quantity, unit)
    from_bucket = dc_available_bucket(from_dc_id)
    available = state.ledger.balance(from_bucket, sku_id)
    if available < quantity_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {from_bucket} for {sku_id}: "
            f"available={available}, requested={quantity_each}",
        )

    movement_id = state.ledger.unique_movement_id(
        f"TRANSFER:{transfer_id}:DISPATCH"
    )
    state.ledger.apply(
        movement_id,
        from_bucket,
        IN_TRANSIT_INTER_DC,
        sku_id,
        quantity_each,
    )

    record = {
        "transfer_id": transfer_id,
        "from_dc_id": from_dc_id,
        "to_dc_id": to_dc_id,
        "sku_id": sku_id,
        "quantity_each": quantity_each,
        "status": TRANSFER_STATUS_IN_TRANSIT,
    }
    state.dc_transfers[transfer_id] = record
    return _transfer_public_view(record)


def op_complete_dc_transfer(state, request):
    transfer_id = get_nonempty_str(request, "transfer_id")
    transfer = _require_transfer(state, transfer_id)

    if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
        raise DomainError(
            "INVALID_STATE",
            f"transfer {transfer_id} cannot be completed from status "
            f"{transfer['status']}",
        )

    to_dc_id = transfer["to_dc_id"]
    sku_id = transfer["sku_id"]
    if is_frozen(state, to_dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {to_dc_id} is frozen "
            f"pending reconciliation",
        )

    quantity_each = transfer["quantity_each"]
    in_transit = state.ledger.balance(IN_TRANSIT_INTER_DC, sku_id)
    if in_transit < quantity_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {IN_TRANSIT_INTER_DC} for {sku_id}: "
            f"available={in_transit}, required={quantity_each}",
        )

    movement_id = state.ledger.unique_movement_id(
        f"TRANSFER:{transfer_id}:RECEIVE"
    )
    state.ledger.apply(
        movement_id,
        IN_TRANSIT_INTER_DC,
        dc_available_bucket(to_dc_id),
        sku_id,
        quantity_each,
    )

    transfer["status"] = TRANSFER_STATUS_COMPLETED
    return _transfer_public_view(transfer)


def op_get_transfer(state, request):
    transfer_id = get_nonempty_str(request, "transfer_id")
    transfer = _require_transfer(state, transfer_id)
    return deepcopy(_transfer_public_view(transfer))
