"""Inter-DC stock rebalancing transfers through an in-transit bucket.

A transfer moves stock out of the source DC available bucket into
``IN_TRANSIT_INTER_DC`` and back into the destination DC available bucket on
completion, so stock in flight is never counted at either DC.

Module Attributes:
    IN_TRANSIT_STATUS (str): Status of a transfer still in flight.
    COMPLETED_STATUS (str): Status of a fully received transfer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.ledger import (
    IN_TRANSIT_INTER_DC,
    BucketStock,
    Transfer,
    dc_available_bucket,
)
from b2b_retail.lookups import require_entity, require_unfrozen_position
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.uom import to_each
from b2b_retail.validation import require_non_empty_str

IN_TRANSIT_STATUS = "IN_TRANSIT"
COMPLETED_STATUS = "COMPLETED"


@dataclass(frozen=True)
class DcRoute:
    """Immutable ordered pair of distinct distribution centers."""

    from_dc_id: str
    to_dc_id: str


def initiate_dc_transfer(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Start a transfer of stock from one DC to another.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with transfer, source and target DC,
            SKU, and quantity/unit.

    Returns:
        dict[str, Any]: The stored transfer dictionary in IN_TRANSIT status.

    Raises:
        DomainError: If identifiers are invalid or duplicated, the DCs match,
            a position is frozen, or the source DC lacks available stock.
    """
    transfer_id = require_non_empty_str(request.get("transfer_id"), "transfer_id")
    if state.transfers.exists(transfer_id):
        raise DomainError("DUPLICATE_ID", f"transfer already exists: {transfer_id}")
    route = _require_route(state, request)
    sku = require_entity(state, request, "sku")
    quantity_each = to_each(sku, request.get("quantity"), request.get("unit"))
    _require_unfrozen(state, route, sku["sku_id"])
    source = dc_available_bucket(route.from_dc_id)
    state.ledger.require_balance(BucketStock(source, sku["sku_id"]), quantity_each)
    record = _transfer_record(transfer_id, route, sku["sku_id"], quantity_each)
    state.ledger.post_transfer(
        Transfer(
            base_id=f"DCT:{transfer_id}:OUT",
            from_bucket=source,
            to_bucket=IN_TRANSIT_INTER_DC,
            sku_id=sku["sku_id"],
            quantity_each=quantity_each,
        )
    )
    return state.transfers.save(record)


def complete_dc_transfer(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Receive an in-flight transfer into the destination DC available bucket.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the transfer_id.

    Returns:
        dict[str, Any]: The updated transfer dictionary in COMPLETED status.

    Raises:
        DomainError: If the transfer is unknown, already completed, or the
            destination position is frozen.
    """
    transfer = _require_transfer(state, request)
    if transfer["status"] != IN_TRANSIT_STATUS:
        raise DomainError(
            "INVALID_STATUS",
            f"transfer {transfer['transfer_id']} cannot be completed from {transfer['status']}.",
        )
    require_unfrozen_position(state, transfer["to_dc_id"], transfer["sku_id"])
    state.ledger.require_balance(
        BucketStock(IN_TRANSIT_INTER_DC, transfer["sku_id"]),
        transfer["quantity_each"],
    )
    state.ledger.post_transfer(
        Transfer(
            base_id=f"DCT:{transfer['transfer_id']}:IN",
            from_bucket=IN_TRANSIT_INTER_DC,
            to_bucket=dc_available_bucket(transfer["to_dc_id"]),
            sku_id=transfer["sku_id"],
            quantity_each=transfer["quantity_each"],
        )
    )
    return state.transfers.set_status(transfer["transfer_id"], COMPLETED_STATUS)


def get_transfer(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Return a previously initiated inter-DC transfer.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the transfer_id.

    Returns:
        dict[str, Any]: Copy of the stored transfer dictionary.

    Raises:
        DomainError: If the transfer identifier is invalid or unknown.
    """
    return _require_transfer(state, request)


def _require_route(state: SystemState, request: dict[str, Any]) -> DcRoute:
    """Validate both DC identifiers and require them to differ.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying from_dc_id and to_dc_id.

    Returns:
        DcRoute: Registered source and destination DC identifiers.

    Raises:
        DomainError: If either DC is unknown or both are the same DC.
    """
    from_dc = require_entity(state, {"dc_id": request.get("from_dc_id")}, "dc")
    to_dc = require_entity(state, {"dc_id": request.get("to_dc_id")}, "dc")
    if from_dc["dc_id"] == to_dc["dc_id"]:
        raise DomainError(
            "VALIDATION_ERROR",
            f"from_dc_id and to_dc_id must differ: {from_dc['dc_id']}.",
        )
    return DcRoute(from_dc["dc_id"], to_dc["dc_id"])


def _require_unfrozen(state: SystemState, route: DcRoute, sku_id: str) -> None:
    """Reject a transfer touching a frozen position at either DC.

    Args:
        state (SystemState): Owning system state.
        route (DcRoute): Source and destination DC identifiers.
        sku_id (str): SKU identifier being moved.

    Returns:
        None.

    Raises:
        DomainError: If either DC and SKU pair is frozen.
    """
    for dc_id in (route.from_dc_id, route.to_dc_id):
        require_unfrozen_position(state, dc_id, sku_id)


def _require_transfer(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Load a stored inter-DC transfer referenced by a request.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the transfer_id.

    Returns:
        dict[str, Any]: Copy of the stored transfer dictionary.

    Raises:
        DomainError: If the transfer identifier is invalid or unknown.
    """
    transfer_id = require_non_empty_str(request.get("transfer_id"), "transfer_id")
    transfer = state.transfers.get(transfer_id)
    if transfer is None:
        raise DomainError("NOT_FOUND", f"Unknown transfer: {transfer_id}")
    return transfer


def _transfer_record(
    transfer_id: str,
    route: DcRoute,
    sku_id: str,
    quantity_each: int,
) -> dict[str, Any]:
    """Build the public transfer record stored for a new transfer.

    Args:
        transfer_id (str): Unique transfer identifier.
        route (DcRoute): Source and destination DC identifiers.
        sku_id (str): SKU identifier being moved.
        quantity_each (int): Integral quantity moved in EACH.

    Returns:
        dict[str, Any]: New transfer record in IN_TRANSIT status.

    Raises:
        None.
    """
    return {
        "transfer_id": transfer_id,
        "from_dc_id": route.from_dc_id,
        "to_dc_id": route.to_dc_id,
        "sku_id": sku_id,
        "quantity_each": quantity_each,
        "status": IN_TRANSIT_STATUS,
    }
