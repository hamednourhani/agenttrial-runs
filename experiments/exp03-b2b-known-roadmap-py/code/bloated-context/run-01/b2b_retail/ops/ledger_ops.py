"""Stock ledger operations: stock-in, stock-out, balances, and export.

All quantities are converted to integral EACH before touching the ledger.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.ledger import (
    EXTERNAL_VENDOR,
    OUTBOUND_CONSUMED,
    BucketStock,
    Movement,
    dc_available_bucket,
)
from b2b_retail.lookups import require_entity
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.uom import to_each
from b2b_retail.validation import require_non_empty_str


def stock_in(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Record an inbound movement from the external vendor into DC stock.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Movement request with quantity and unit.

    Returns:
        dict[str, Any]: The recorded movement summary.

    Raises:
        DomainError: If any field is invalid or the movement id is reused.
    """
    movement_id, dc_id, sku_id, quantity_each = _parse_movement(state, request)
    movement = Movement(
        movement_id=movement_id,
        from_bucket=EXTERNAL_VENDOR,
        to_bucket=dc_available_bucket(dc_id),
        sku_id=sku_id,
        quantity_each=quantity_each,
    )
    return state.ledger.post_movement(movement)


def stock_out(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Record an outbound movement consuming DC available stock.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Movement request with quantity and unit.

    Returns:
        dict[str, Any]: The recorded movement summary.

    Raises:
        DomainError: If a field is invalid, stock is insufficient, or id repeats.
    """
    movement_id, dc_id, sku_id, quantity_each = _parse_movement(state, request)
    from_bucket = dc_available_bucket(dc_id)
    state.ledger.require_balance(BucketStock(from_bucket, sku_id), quantity_each)
    movement = Movement(
        movement_id=movement_id,
        from_bucket=from_bucket,
        to_bucket=OUTBOUND_CONSUMED,
        sku_id=sku_id,
        quantity_each=quantity_each,
    )
    return state.ledger.post_movement(movement)


def get_balance(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Return the balance of a bucket for one registered SKU.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with bucket and sku_id.

    Returns:
        dict[str, Any]: Bucket balance expressed in EACH.

    Raises:
        DomainError: If the bucket or SKU is invalid.
    """
    bucket = require_non_empty_str(request.get("bucket"), "bucket")
    sku = require_entity(state, request, "sku")
    quantity = state.ledger.balance(bucket, sku["sku_id"])
    return {"bucket": bucket, "sku_id": sku["sku_id"], "quantity_each": quantity}


def export_ledger(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Export every recorded movement in append order.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with no required fields.

    Returns:
        dict[str, Any]: Payload containing the ordered movement list.

    Raises:
        None.
    """
    return {"movements": state.ledger.export_movements()}


def _parse_movement(state: SystemState, request: dict[str, Any]) -> tuple[str, str, str, int]:
    """Validate a movement request and convert its quantity to EACH.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Movement request.

    Returns:
        tuple[str, str, str, int]: Movement id, DC id, SKU id, and EACH quantity.

    Raises:
        DomainError: If any field is invalid or the movement id already exists.
    """
    movement_id = require_non_empty_str(request.get("movement_id"), "movement_id")
    if state.ledger.has_movement(movement_id):
        raise DomainError("DUPLICATE_ID", f"Movement already exists: {movement_id}")
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    quantity_each = to_each(sku, request.get("quantity"), request.get("unit"))
    return movement_id, dc["dc_id"], sku["sku_id"], quantity_each
