"""Priority fair-share allocation of scarce DC stock across competing stores."""

from .errors import DomainError
from .ledger import dc_available, dc_reserved
from .validation import (
    optional_ttl_expiry,
    require_positive_int,
    require_str,
    require_unit,
)

TIER_WEIGHTS = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

ACTIVE = "ACTIVE"
RELEASED = "RELEASED"
EXPIRED = "EXPIRED"


def _fair_share(entries, available_each):
    """Return the integral EACH allocation granted to each request entry.

    When stock covers every request, each store receives its full request.
    Otherwise whole EACH units are iteratively granted in proportion to tier
    weights (integer floor, capped at the store's remaining need) across the
    currently unsatisfied stores; any leftover single units then go one at a
    time to the highest-priority unsatisfied stores ordered by
    ``(-tier_weight, store_id)``.
    """
    count = len(entries)
    remaining = [entry["requested_each"] for entry in entries]
    allocated = [0] * count
    pool = available_each if available_each > 0 else 0

    if pool >= sum(remaining):
        return list(remaining)

    # Weighted whole-unit rounds.
    while pool > 0:
        active = [i for i in range(count) if remaining[i] > 0]
        if not active:
            break
        weight_sum = sum(entries[i]["weight"] for i in active)
        snapshot = pool
        grants = []
        for i in active:
            share = (snapshot * entries[i]["weight"]) // weight_sum
            grant = min(share, remaining[i])
            if grant > 0:
                grants.append((i, grant))
        if not grants:
            break
        for i, grant in grants:
            allocated[i] += grant
            remaining[i] -= grant
            pool -= grant

    # Leftover single-EACH distribution in priority order.
    unsatisfied = [i for i in range(count) if remaining[i] > 0]
    unsatisfied.sort(key=lambda i: (-entries[i]["weight"], entries[i]["store_id"]))
    for i in unsatisfied:
        if pool <= 0:
            break
        grant = min(pool, remaining[i])
        allocated[i] += grant
        remaining[i] -= grant
        pool -= grant

    return allocated


def _copy_allocation(allocation):
    return {
        "allocation_id": allocation["allocation_id"],
        "dc_id": allocation["dc_id"],
        "sku_id": allocation["sku_id"],
        "total_allocated_each": allocation["total_allocated_each"],
        "allocations": [dict(row) for row in allocation["allocations"]],
    }


class FairShareService:
    """Deterministic tier-weighted rationing of limited DC stock."""

    def __init__(self, master, ledger, reconciliation, clock=None):
        self.master = master
        self.ledger = ledger
        self.reconciliation = reconciliation
        self.clock = clock
        self.allocations = {}

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _parse_requests(self, raw_requests, sku):
        entries = []
        seen = set()
        for index, raw in enumerate(raw_requests):
            if not isinstance(raw, dict):
                raise DomainError(
                    "VALIDATION_ERROR", f"requests[{index}] must be an object"
                )
            store_id = require_str(
                raw, "store_id", label=f"requests[{index}].store_id"
            )
            quantity = require_positive_int(
                raw, "quantity", label=f"requests[{index}].quantity"
            )
            unit = require_unit(raw, label=f"requests[{index}].unit")
            if store_id in seen:
                raise DomainError(
                    "VALIDATION_ERROR",
                    f"duplicate store_id in requests: {store_id}",
                )
            seen.add(store_id)
            store = self.master.get_store(store_id)
            tier = store["tier"]
            entries.append(
                {
                    "store_id": store_id,
                    "tier": tier,
                    "weight": TIER_WEIGHTS[tier],
                    "requested_each": self.master.to_each(sku, quantity, unit),
                }
            )
        return entries

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def allocate_fair_share(self, request):
        allocation_id = require_str(request, "allocation_id")
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        raw_requests = request.get("requests")

        if allocation_id in self.allocations:
            raise DomainError(
                "DUPLICATE", f"allocation_id already exists: {allocation_id}"
            )
        expires_at = optional_ttl_expiry(request, self.clock)
        if not isinstance(raw_requests, list) or not raw_requests:
            raise DomainError(
                "VALIDATION_ERROR", "requests must be a non-empty list"
            )
        self.master.get_dc(dc_id)
        sku = self.master.get_sku(sku_id)
        if self.reconciliation.is_frozen(dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN", f"sku {sku_id} is frozen at {dc_id}"
            )

        entries = self._parse_requests(raw_requests, sku)

        # Order multiple invariant: every request must be a whole number of
        # multiples, and allocation itself happens in whole multiples.
        mult = self.master.get_order_multiple(sku_id)
        for entry in entries:
            if entry["requested_each"] % mult != 0:
                raise DomainError(
                    "VALIDATION_ERROR",
                    f"requested_each {entry['requested_each']} for store "
                    f"{entry['store_id']} must be a multiple of {mult}",
                )

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        available_each = self.ledger.balance(available_bucket, sku_id)
        pool_units = max(0, available_each) // mult
        unit_entries = [
            {
                "store_id": entry["store_id"],
                "weight": entry["weight"],
                "requested_each": entry["requested_each"] // mult,
            }
            for entry in entries
        ]
        allocated = [
            units * mult for units in _fair_share(unit_entries, pool_units)
        ]

        for entry, grant in zip(entries, allocated):
            if grant <= 0:
                continue
            movement_id = self.ledger.next_movement_id(f"ALLOC:{allocation_id}")
            self.ledger.apply(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                grant,
            )

        result = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": sum(allocated),
            "allocations": [
                {
                    "store_id": entry["store_id"],
                    "tier": entry["tier"],
                    "requested_each": entry["requested_each"],
                    "allocated_each": grant,
                }
                for entry, grant in zip(entries, allocated)
            ],
        }
        self.allocations[allocation_id] = _copy_allocation(result)
        self.allocations[allocation_id]["status"] = ACTIVE
        self.allocations[allocation_id]["expires_at"] = expires_at
        return result

    # ------------------------------------------------------------------
    # Release 8 - allocation release & TTL expiry
    # ------------------------------------------------------------------
    def _release_allocated_stock(self, allocation):
        """Move every store's granted EACH from RESERVED back to AVAILABLE."""
        dc_id = allocation["dc_id"]
        sku_id = allocation["sku_id"]
        reserved_bucket = dc_reserved(dc_id)
        available_bucket = dc_available(dc_id)
        total = sum(row["allocated_each"] for row in allocation["allocations"])
        if total > 0 and self.ledger.balance(reserved_bucket, sku_id) < total:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient reserved stock for {sku_id} in {dc_id}",
            )
        released = 0
        for row in allocation["allocations"]:
            grant = row["allocated_each"]
            if grant <= 0:
                continue
            movement_id = self.ledger.next_movement_id(
                f"ALLOC_RELEASE:{allocation['allocation_id']}"
            )
            self.ledger.apply(
                movement_id, reserved_bucket, available_bucket, sku_id, grant
            )
            released += grant
        return released

    def _get_allocation_record(self, allocation_id):
        allocation = self.allocations.get(allocation_id)
        if allocation is None:
            raise DomainError(
                "NOT_FOUND", f"unknown allocation_id: {allocation_id}"
            )
        return allocation

    def release_allocation(self, request):
        allocation_id = require_str(request, "allocation_id")
        allocation = self._get_allocation_record(allocation_id)
        if allocation.get("status") != ACTIVE:
            raise DomainError(
                "INVALID_STATE",
                f"allocation {allocation_id} cannot be released from status "
                f"{allocation.get('status')}",
            )
        released = self._release_allocated_stock(allocation)
        allocation["status"] = RELEASED
        return {
            "allocation_id": allocation_id,
            "dc_id": allocation["dc_id"],
            "sku_id": allocation["sku_id"],
            "released_each": released,
            "status": RELEASED,
        }

    def expire_allocation(self, allocation_id):
        """Expire a TTL allocation, releasing its reserved stock."""
        allocation = self._get_allocation_record(allocation_id)
        if allocation.get("status") != ACTIVE:
            raise DomainError(
                "INVALID_STATE",
                f"allocation {allocation_id} cannot expire from status "
                f"{allocation.get('status')}",
            )
        released = self._release_allocated_stock(allocation)
        allocation["status"] = EXPIRED
        return released
