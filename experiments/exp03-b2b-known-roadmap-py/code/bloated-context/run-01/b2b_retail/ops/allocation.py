"""Priority fair-share allocation of scarce DC stock across requesting stores.

Validates the request, delegates the rationing math to the pure ``fair_share``
policy, and only then reserves the granted quantities in the DC reserved
bucket so a rejection leaves zero side effects behind.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.clock import resolve_ttl_expiry
from b2b_retail.fair_share import AllocationGrant, AllocationRequest, allocate
from b2b_retail.ledger import Transfer, dc_available_bucket, dc_reserved_bucket
from b2b_retail.lookups import require_entity, require_unfrozen_position
from b2b_retail.ordering import require_order_multiple
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.uom import to_each
from b2b_retail.validation import require_non_empty_str


@dataclass(frozen=True)
class Reservation:
    """Immutable target of one allocation: DC, SKU, and allocation id."""

    allocation_id: str
    dc_id: str
    sku_id: str


def allocate_fair_share(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Ration a DC SKU pool across competing stores by tier fair share.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with allocation_id, DC, SKU, and the
            competing store requests.

    Returns:
        dict[str, Any]: Allocation summary with one entry per store in input
        order.

    Raises:
        DomainError: If identifiers are invalid or duplicated, the position is
            frozen, or the store requests are malformed.
    """
    allocation_id = require_non_empty_str(request.get("allocation_id"), "allocation_id")
    if state.allocations.exists(allocation_id):
        raise DomainError("DUPLICATE_ID", f"allocation already exists: {allocation_id}")
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    reservation = Reservation(allocation_id, dc["dc_id"], sku["sku_id"])
    require_unfrozen_position(state, reservation.dc_id, reservation.sku_id)
    expires_at = resolve_ttl_expiry(state.clock, request)
    requests = _parse_requests(state, request.get("requests"), sku)
    pool = state.ledger.balance(dc_available_bucket(reservation.dc_id), reservation.sku_id)
    multiple = state.get_order_multiple(sku["sku_id"])
    grants = _allocate_in_multiples(pool, requests, multiple)
    _reserve_granted(state, reservation, grants)
    payload = _payload(reservation, grants)
    state.allocations.save(payload, expires_at)
    return payload


def _allocate_in_multiples(
    pool_each: int,
    requests: tuple[AllocationRequest, ...],
    multiple: int,
) -> tuple[AllocationGrant, ...]:
    """Ration the pool in whole multiples of the SKU order multiple.

    Args:
        pool_each (int): Available pool expressed in EACH.
        requests (tuple[AllocationRequest, ...]): Store requests in EACH, each
            already validated as a multiple of ``multiple``.
        multiple (int): Order multiple expressed in EACH.

    Returns:
        tuple[AllocationGrant, ...]: Grants in input order whose EACH amounts
        are whole multiples of ``multiple``.

    Raises:
        None.
    """
    unit_requests = tuple(
        AllocationRequest(
            store_id=request.store_id,
            tier=request.tier,
            requested_each=request.requested_each // multiple,
        )
        for request in requests
    )
    unit_grants = allocate(max(0, pool_each) // multiple, unit_requests)
    return tuple(
        AllocationGrant(
            store_id=grant.store_id,
            tier=grant.tier,
            requested_each=grant.requested_each * multiple,
            allocated_each=grant.allocated_each * multiple,
        )
        for grant in unit_grants
    )


def _parse_requests(
    state: SystemState,
    raw_requests: Any,
    sku: dict[str, Any],
) -> tuple[AllocationRequest, ...]:
    """Validate competing store requests in input order.

    Args:
        state (SystemState): Owning system state.
        raw_requests (Any): Raw ``requests`` value of the request.
        sku (dict[str, Any]): Registered SKU used for unit conversion.

    Returns:
        tuple[AllocationRequest, ...]: Validated requests in input order.

    Raises:
        DomainError: If the list is empty, malformed, or repeats a store.
    """
    if not isinstance(raw_requests, list) or not raw_requests:
        raise DomainError("VALIDATION_ERROR", "requests must be a non-empty list.")
    parsed: list[AllocationRequest] = []
    seen: set[str] = set()
    for raw_request in raw_requests:
        store_request = _parse_request(state, raw_request, sku)
        if store_request.store_id in seen:
            raise DomainError(
                "VALIDATION_ERROR",
                f"duplicate store request: {store_request.store_id}",
            )
        seen.add(store_request.store_id)
        parsed.append(store_request)
    return tuple(parsed)


def _parse_request(
    state: SystemState,
    raw_request: Any,
    sku: dict[str, Any],
) -> AllocationRequest:
    """Validate one competing store request.

    Args:
        state (SystemState): Owning system state.
        raw_request (Any): Raw request entry of one store.
        sku (dict[str, Any]): Registered SKU used for unit conversion.

    Returns:
        AllocationRequest: Validated store request.

    Raises:
        DomainError: If the entry is malformed, the store is unknown, the
            quantity/unit is invalid, or the quantity is not a multiple of the
            SKU order multiple.
    """
    if not isinstance(raw_request, dict):
        raise DomainError("VALIDATION_ERROR", "each request must be a dict.")
    store = require_entity(state, raw_request, "store")
    quantity_each = to_each(sku, raw_request.get("quantity"), raw_request.get("unit"))
    require_order_multiple(state, sku["sku_id"], quantity_each)
    return AllocationRequest(
        store_id=store["store_id"],
        tier=store["tier"],
        requested_each=quantity_each,
    )


def _reserve_granted(
    state: SystemState,
    reservation: Reservation,
    grants: tuple[AllocationGrant, ...],
) -> None:
    """Move every granted quantity from DC available to DC reserved.

    Args:
        state (SystemState): Owning system state.
        reservation (Reservation): DC, SKU, and allocation identifier.
        grants (tuple[AllocationGrant, ...]): Grants in input order.

    Returns:
        None.

    Raises:
        None.
    """
    available = dc_available_bucket(reservation.dc_id)
    reserved = dc_reserved_bucket(reservation.dc_id)
    for grant in grants:
        if grant.allocated_each <= 0:
            continue
        state.ledger.post_transfer(
            Transfer(
                base_id=f"ALLOC:{reservation.allocation_id}:{reservation.sku_id}:{grant.store_id}",
                from_bucket=available,
                to_bucket=reserved,
                sku_id=reservation.sku_id,
                quantity_each=grant.allocated_each,
            )
        )


def _payload(
    reservation: Reservation,
    grants: tuple[AllocationGrant, ...],
) -> dict[str, Any]:
    """Render the public success payload of a fair-share allocation.

    Args:
        reservation (Reservation): DC, SKU, and allocation identifier.
        grants (tuple[AllocationGrant, ...]): Grants in input order.

    Returns:
        dict[str, Any]: Allocation summary payload.

    Raises:
        None.
    """
    return {
        "allocation_id": reservation.allocation_id,
        "dc_id": reservation.dc_id,
        "sku_id": reservation.sku_id,
        "total_allocated_each": sum(grant.allocated_each for grant in grants),
        "allocations": [grant.to_dict() for grant in grants],
    }
