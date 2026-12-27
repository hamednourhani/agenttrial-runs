"""Stock ledger operations: stock_in, stock_out, get_balance, export_ledger."""

from .errors import DomainError
from .master_data import require_dc, require_sku
from .uom import convert_sku_quantity
from .validation import (
    EXTERNAL_VENDOR,
    OUTBOUND_CONSUMED,
    dc_available_bucket,
    get_nonempty_str,
    get_positive_int,
    get_unit,
)


def _parse_movement_request(state, request):
    """Shared validation for stock_in / stock_out requests."""
    movement_id = get_nonempty_str(request, "movement_id")
    if state.ledger.has_movement(movement_id):
        raise DomainError("DUPLICATE_ID", f"movement_id already exists: {movement_id}")
    dc_id = get_nonempty_str(request, "dc_id")
    require_dc(state, dc_id)
    sku_id = get_nonempty_str(request, "sku_id")
    sku = require_sku(state, sku_id)
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    quantity_each = convert_sku_quantity(sku, quantity, unit)
    return movement_id, dc_id, sku_id, quantity_each


def op_stock_in(state, request):
    movement_id, dc_id, sku_id, quantity_each = _parse_movement_request(state, request)
    to_bucket = dc_available_bucket(dc_id)
    state.ledger.apply(movement_id, EXTERNAL_VENDOR, to_bucket, sku_id, quantity_each)
    return {
        "movement_id": movement_id,
        "from_bucket": EXTERNAL_VENDOR,
        "to_bucket": to_bucket,
        "sku_id": sku_id,
        "quantity_each": quantity_each,
    }


def op_stock_out(state, request):
    movement_id, dc_id, sku_id, quantity_each = _parse_movement_request(state, request)
    from_bucket = dc_available_bucket(dc_id)
    available = state.ledger.balance(from_bucket, sku_id)
    if available < quantity_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {from_bucket} for {sku_id}: "
            f"available={available}, requested={quantity_each}",
        )
    state.ledger.apply(movement_id, from_bucket, OUTBOUND_CONSUMED, sku_id, quantity_each)
    return {
        "movement_id": movement_id,
        "from_bucket": from_bucket,
        "to_bucket": OUTBOUND_CONSUMED,
        "sku_id": sku_id,
        "quantity_each": quantity_each,
    }


def op_get_balance(state, request):
    bucket = get_nonempty_str(request, "bucket")
    sku_id = get_nonempty_str(request, "sku_id")
    require_sku(state, sku_id)
    return {
        "bucket": bucket,
        "sku_id": sku_id,
        "quantity_each": state.ledger.balance(bucket, sku_id),
    }


def op_export_ledger(state, request):
    return {"movements": state.ledger.export()}
