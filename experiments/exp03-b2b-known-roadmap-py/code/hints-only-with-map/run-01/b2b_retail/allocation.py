"""Deterministic tier-based priority fair-share allocation of scarce DC stock.

Rationing happens in whole order-multiple units: proportional to tier weights
(with integer floors) iteratively until no active store earns a weighted unit,
then leftover single units go to the highest-priority stores ordered by
``(-tier_weight, store_id)``. With the default ``order_multiple_each = 1`` the
unit is a single ``Each``; with a larger multiple, ``pool_units =
available_each // mult`` and ``req_units = requested_each // mult``, so any
remainder below one multiple stays in ``DC:<dc_id>:AVAILABLE``.
"""

from . import release
from .clock import resolve_expiry
from .errors import DomainError
from .master_data import require_dc, require_sku, require_store
from .order_rules import order_multiple_for, require_multiple
from .reconciliation import is_frozen
from .uom import convert_sku_quantity
from .validation import (
    TIER_WEIGHTS,
    dc_available_bucket,
    dc_reserved_bucket,
    get_nonempty_str,
    get_positive_int,
    get_unit,
)

ALLOCATION_ACTIVE = release.ALLOCATION_ACTIVE
ALLOCATION_RELEASED = release.ALLOCATION_RELEASED


def _parse_requests(state, raw_requests):
    """Validate fair-share requests, preserving input order."""
    if not isinstance(raw_requests, list) or not raw_requests:
        raise DomainError(
            "INVALID_ARGUMENT", "requests must be a non-empty list"
        )

    parsed = []
    seen_store_ids = set()
    for index, raw in enumerate(raw_requests):
        if not isinstance(raw, dict):
            raise DomainError(
                "INVALID_ARGUMENT", f"requests[{index}] must be a dict"
            )
        store_id = get_nonempty_str(raw, "store_id")
        store = require_store(state, store_id)
        if store_id in seen_store_ids:
            raise DomainError(
                "INVALID_ARGUMENT",
                f"duplicate store_id in requests: {store_id}",
            )
        seen_store_ids.add(store_id)
        quantity = get_positive_int(raw, "quantity")
        unit = get_unit(raw)
        parsed.append(
            {
                "store_id": store_id,
                "tier": store["tier"],
                "weight": TIER_WEIGHTS[store["tier"]],
                "quantity": quantity,
                "unit": unit,
            }
        )
    return parsed


def _proportional_rounds(need, weights, pool):
    """Distribute *pool* proportionally by weight in whole-unit rounds."""
    count = len(need)
    allocated = [0] * count
    remaining_pool = pool

    while remaining_pool > 0:
        active = [
            index
            for index in range(count)
            if allocated[index] < need[index]
        ]
        if not active:
            break
        active_weight_sum = sum(weights[index] for index in active)
        distributed = 0
        for index in active:
            share = (remaining_pool * weights[index]) // active_weight_sum
            grant = min(share, need[index] - allocated[index])
            if grant > 0:
                allocated[index] += grant
                distributed += grant
        if distributed == 0:
            break
        remaining_pool -= distributed

    return allocated, remaining_pool


def op_allocate_fair_share(state, request):
    allocation_id = get_nonempty_str(request, "allocation_id")
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    expires_at = resolve_expiry(state, request)

    require_dc(state, dc_id)
    sku = require_sku(state, sku_id)
    if allocation_id in state.allocations:
        raise DomainError(
            "DUPLICATE_ID", f"allocation already exists: {allocation_id}"
        )
    if is_frozen(state, dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {dc_id} is frozen "
            f"pending reconciliation",
        )

    raw_requests = request.get("requests")
    parsed = _parse_requests(state, raw_requests)

    need = []
    tiers = []
    weights = []
    store_ids = []
    for item in parsed:
        need.append(convert_sku_quantity(sku, item["quantity"], item["unit"]))
        tiers.append(item["tier"])
        weight = item["weight"]
        weights.append(weight)
        store_ids.append(item["store_id"])

    # Order-multiple enforcement: rationing happens in whole multiples.
    multiple = order_multiple_for(state, sku_id)
    for index, quantity_each in enumerate(need):
        require_multiple(
            multiple, quantity_each, sku_id, f"fair-share request for {store_ids[index]}"
        )

    available_bucket = dc_available_bucket(dc_id)
    available = state.ledger.balance(available_bucket, sku_id)
    pool = max(0, available)
    pool_units = pool // multiple
    need_units = [quantity_each // multiple for quantity_each in need]

    if sum(need_units) <= pool_units:
        allocated_units = list(need_units)
    else:
        allocated_units, leftover_units = _proportional_rounds(
            need_units, weights, pool_units
        )
        order = sorted(
            range(len(need_units)),
            key=lambda index: (-weights[index], store_ids[index]),
        )
        while leftover_units > 0:
            progressed = False
            for index in order:
                if leftover_units <= 0:
                    break
                if allocated_units[index] >= need_units[index]:
                    continue
                allocated_units[index] += 1
                leftover_units -= 1
                progressed = True
            if not progressed:
                break

    allocated = [units * multiple for units in allocated_units]

    reserved_bucket = dc_reserved_bucket(dc_id)
    for index, store_id in enumerate(store_ids):
        quantity_each = allocated[index]
        if quantity_each <= 0:
            continue
        movement_id = state.ledger.unique_movement_id(
            f"ALLOC:{allocation_id}:{store_id}"
        )
        state.ledger.apply(
            movement_id,
            available_bucket,
            reserved_bucket,
            sku_id,
            quantity_each,
        )

    allocations = [
        {
            "store_id": store_ids[index],
            "tier": tiers[index],
            "requested_each": need[index],
            "allocated_each": allocated[index],
        }
        for index in range(len(store_ids))
    ]
    result = {
        "allocation_id": allocation_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "total_allocated_each": sum(allocated),
        "allocations": allocations,
    }
    state.allocations[allocation_id] = {
        "allocation_id": allocation_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "status": ALLOCATION_ACTIVE,
        "expires_at": expires_at,
        "total_allocated_each": result["total_allocated_each"],
        "allocations": [dict(item) for item in allocations],
    }
    return result


def op_release_allocation(state, request):
    """Return an active fair-share allocation's reserved stock to AVAILABLE."""
    allocation_id = get_nonempty_str(request, "allocation_id")
    allocation = state.allocations.get(allocation_id)
    if allocation is None:
        raise DomainError(
            "NOT_FOUND", f"allocation not found: {allocation_id}"
        )
    if allocation.get("status") != ALLOCATION_ACTIVE:
        raise DomainError(
            "INVALID_STATE",
            f"allocation {allocation_id} is {allocation.get('status')} and "
            f"cannot be released",
        )

    released_each = release.release_allocation(
        state, allocation, f"ALLOCATE_RELEASE:{allocation_id}"
    )
    allocation["status"] = ALLOCATION_RELEASED
    return {
        "allocation_id": allocation_id,
        "dc_id": allocation["dc_id"],
        "sku_id": allocation["sku_id"],
        "released_each": released_each,
        "status": ALLOCATION_RELEASED,
    }
