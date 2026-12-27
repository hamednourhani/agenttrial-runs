"""Deterministic tier-weighted fair-share rationing of scarce DC stock."""

import copy

from .clock import resolve_expiry
from .constants import (
    ALLOCATION_STATUS_ACTIVE,
    ALLOCATION_STATUS_EXPIRED,
    ALLOCATION_STATUS_RELEASED,
    TIER_WEIGHTS,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .ledger import move_lines
from .master_data import convert_to_each
from .reconciliation import require_unfrozen
from .validation import (
    DomainError,
    require_dict,
    require_field,
    require_int_field,
    require_lookup,
    require_str_field,
    require_unique,
)


def allocate_units(entries, available_units):
    """Split ``available_units`` across competing stores in whole units.

    ``entries`` is a list of mappings carrying ``store_id``, ``tier_weight``
    and ``need`` (the requested number of allocation units).  Returns the
    granted units in the same order as ``entries``.
    """
    if sum(entry["need"] for entry in entries) <= available_units:
        return [entry["need"] for entry in entries]

    granted = [0] * len(entries)
    needs = [entry["need"] for entry in entries]
    pool = available_units

    # Iterative proportional rationing: each pass hands out the integer floor
    # of every active store's weighted share of the remaining pool.
    while pool > 0:
        active = [index for index, need in enumerate(needs) if need > 0]
        if not active:
            break
        weight_sum = sum(entries[index]["tier_weight"] for index in active)
        shares = {
            index: min(
                (pool * entries[index]["tier_weight"]) // weight_sum,
                needs[index],
            )
            for index in active
        }
        distributed = sum(shares.values())
        if distributed == 0:
            break
        for index, share in shares.items():
            granted[index] += share
            needs[index] -= share
            pool -= share

    # Leftover single units go to unsatisfied stores in priority order.
    priority = sorted(
        range(len(entries)),
        key=lambda index: (-entries[index]["tier_weight"], entries[index]["store_id"]),
    )
    while pool > 0:
        progressed = False
        for index in priority:
            if pool == 0:
                break
            if needs[index] > 0:
                granted[index] += 1
                needs[index] -= 1
                pool -= 1
                progressed = True
        if not progressed:
            break

    return granted


class AllocationService:
    """Priority fair-share allocation of one SKU's DC available stock."""

    def __init__(self, master_data, ledger, freezes, clock):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._clock = clock
        self._allocations = {}

    def allocate_fair_share(self, request):
        allocation_id = require_str_field(request, "allocation_id")
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        raw_requests = require_field(request, "requests")
        expires_at = resolve_expiry(request, self._clock)

        require_unique(
            self._allocations, allocation_id, "allocation", "DUPLICATE_ALLOCATION"
        )
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        require_unfrozen(self._freezes, dc_id, sku_id)

        entries = self._parse_requests(raw_requests, sku)
        multiple = self._master.order_multiple_each(sku_id)
        for entry in entries:
            self._master.require_order_multiple(
                sku_id, entry["requested_each"], "requested_each"
            )

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_units = (
            self._ledger.get_balance(available_bucket, sku_id) // multiple
        )
        unit_grants = allocate_units(
            [
                {
                    "store_id": entry["store_id"],
                    "tier_weight": entry["tier_weight"],
                    "need": entry["requested_each"] // multiple,
                }
                for entry in entries
            ],
            available_units,
        )

        allocations = []
        total_allocated = 0
        for entry, allocated_units in zip(entries, unit_grants):
            allocated_each = allocated_units * multiple
            if allocated_each > 0:
                self._ledger.record_internal(
                    f"ALLOC:{allocation_id}:{entry['store_id']}",
                    available_bucket,
                    reserved_bucket,
                    sku_id,
                    allocated_each,
                )
            allocations.append(
                {
                    "store_id": entry["store_id"],
                    "tier": entry["tier"],
                    "requested_each": entry["requested_each"],
                    "allocated_each": allocated_each,
                }
            )
            total_allocated += allocated_each

        allocation = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated,
            "allocations": allocations,
        }
        self._allocations[allocation_id] = {
            **copy.deepcopy(allocation),
            "status": ALLOCATION_STATUS_ACTIVE,
            "expires_at": expires_at,
        }
        return allocation

    def release_allocation(self, request):
        """Return an active allocation's reserved stock to its DC."""
        allocation_id = require_str_field(request, "allocation_id")
        allocation = require_lookup(
            self._allocations, allocation_id, "allocation"
        )
        if allocation["status"] != ALLOCATION_STATUS_ACTIVE:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"allocation '{allocation_id}' in status "
                f"'{allocation['status']}' cannot be released",
            )
        released_each = self._release_stock(allocation)
        allocation["status"] = ALLOCATION_STATUS_RELEASED
        return {
            "allocation_id": allocation_id,
            "dc_id": allocation["dc_id"],
            "sku_id": allocation["sku_id"],
            "released_each": released_each,
            "status": allocation["status"],
        }

    # ------------------------------------------------------------------
    # Reservation TTL support
    # ------------------------------------------------------------------
    def due_allocations(self, as_of_date):
        """Active allocations whose expiry has been reached on ``as_of_date``."""
        return [
            allocation
            for allocation in self._allocations.values()
            if allocation["status"] == ALLOCATION_STATUS_ACTIVE
            and allocation["expires_at"] is not None
            and allocation["expires_at"] <= as_of_date
        ]

    def expire(self, allocation_id):
        """Expire one active allocation, releasing its stock; return Each."""
        allocation = self._allocations[allocation_id]
        released_each = self._release_stock(allocation)
        allocation["status"] = ALLOCATION_STATUS_EXPIRED
        return released_each

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _release_stock(self, allocation):
        """Move every store's allocation back from reserved to available."""
        dc_id = allocation["dc_id"]
        sku_id = allocation["sku_id"]
        released_each = 0
        for entry in allocation["allocations"]:
            allocated_each = entry["allocated_each"]
            if allocated_each <= 0:
                continue
            released_each += move_lines(
                self._ledger,
                f"ALLOC:{allocation['allocation_id']}:RELEASE:{entry['store_id']}",
                dc_reserved_bucket(dc_id),
                dc_available_bucket(dc_id),
                [(sku_id, allocated_each)],
            )
        return released_each

    def _parse_requests(self, raw_requests, sku):
        """Validate competing store requests, preserving input order."""
        if not isinstance(raw_requests, list) or not raw_requests:
            raise DomainError(
                "INVALID_REQUESTS", "requests must be a non-empty list"
            )
        entries = []
        seen_stores = set()
        for index, raw_request in enumerate(raw_requests):
            line = require_dict(raw_request, f"requests[{index}]")
            store_id = require_str_field(line, "store_id")
            quantity = require_int_field(line, "quantity", minimum=1)
            unit = require_field(line, "unit")
            store = self._master.require_store(store_id)
            if store_id in seen_stores:
                raise DomainError(
                    "INVALID_REQUESTS",
                    f"requests list store '{store_id}' more than once",
                )
            seen_stores.add(store_id)
            tier = store["tier"]
            entries.append(
                {
                    "store_id": store_id,
                    "tier": tier,
                    "tier_weight": TIER_WEIGHTS[tier],
                    "requested_each": convert_to_each(sku, quantity, unit),
                }
            )
        return entries
