"""Deterministic tier-weighted fair-share rationing of scarce DC stock."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .clock import BusinessClock
from .contract import DomainError
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import UNITS, MasterData
from .order_rules import OrderRules
from .reconciliation import FreezeRegistry
from .validation import (
    optional_positive_int,
    require_enum,
    require_list,
    require_mapping,
    require_non_empty_text,
    require_positive_int,
)

TIER_WEIGHTS: dict[str, int] = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

STATUS_ACTIVE = "ACTIVE"
STATUS_RELEASED = "RELEASED"
STATUS_EXPIRED = "EXPIRED"

DUPLICATE_ENTITY = "DUPLICATE_ENTITY"
INVALID_ARGUMENT = "INVALID_ARGUMENT"
INVALID_STATE = "INVALID_STATE"
NOT_FOUND = "NOT_FOUND"
ORDER_MULTIPLE_VIOLATION = "ORDER_MULTIPLE_VIOLATION"


@dataclass(frozen=True)
class AllocationLine:
    store_id: str
    tier: str
    weight: int
    requested_each: int


@dataclass(frozen=True)
class AllocationGrant:
    """One store's slice of a fair-share allocation."""

    store_id: str
    tier: str
    requested_each: int
    allocated_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "tier": self.tier,
            "requested_each": self.requested_each,
            "allocated_each": self.allocated_each,
        }


@dataclass(frozen=True)
class FairShareAllocation:
    """An `allocate_fair_share` record: the reserved grants and their lifecycle status."""

    allocation_id: str
    dc_id: str
    sku_id: str
    grants: tuple[AllocationGrant, ...]
    status: str = STATUS_ACTIVE
    expires_at: str | None = None


def allocate_scarce(lines: list[AllocationLine], pool_each: int) -> dict[str, int]:
    """Ration a scarce integral pool proportionally to tier weight (whole units only)."""
    allocated: dict[str, int] = {line.store_id: 0 for line in lines}
    remaining_need: dict[str, int] = {line.store_id: line.requested_each for line in lines}
    weight_by_store: dict[str, int] = {line.store_id: line.weight for line in lines}
    pool = pool_each

    while pool > 0:
        active = [line.store_id for line in lines if remaining_need[line.store_id] > 0]
        if not active:
            break
        active_weight_sum = sum(weight_by_store[store_id] for store_id in active)
        grants: dict[str, int] = {}
        for store_id in active:
            share = (pool * weight_by_store[store_id]) // active_weight_sum
            grant = min(share, remaining_need[store_id])
            if grant > 0:
                grants[store_id] = grant
        if not grants:
            break
        for store_id, grant in grants.items():
            allocated[store_id] += grant
            remaining_need[store_id] -= grant
            pool -= grant

    while pool > 0:
        unsatisfied = [line.store_id for line in lines if remaining_need[line.store_id] > 0]
        if not unsatisfied:
            break
        unsatisfied.sort(key=lambda store_id: (-weight_by_store[store_id], store_id))
        for store_id in unsatisfied:
            if pool == 0:
                break
            allocated[store_id] += 1
            remaining_need[store_id] -= 1
            pool -= 1

    return allocated


class FairShareService:
    """Owns priority fair-share allocations expressed as RESERVED stock movements."""

    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        rules: OrderRules,
        clock: BusinessClock,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._freezes = freezes
        self._rules = rules
        self._clock = clock
        self._allocations: dict[str, FairShareAllocation] = {}

    def allocate_fair_share(self, request: dict[str, Any]) -> dict[str, Any]:
        allocation_id = require_non_empty_text(request, "allocation_id")
        if allocation_id in self._allocations:
            raise DomainError(
                DUPLICATE_ENTITY, f"Allocation '{allocation_id}' already exists."
            )
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        self._freezes.require_unfrozen(dc_id, (sku_id,))
        ttl_days = optional_positive_int(request, "ttl_days")
        expires_at = self._clock.expiry_for(ttl_days) if ttl_days is not None else None

        lines = self._parse_requests(request, sku_id)
        mult = self._rules.order_multiple_each(sku_id)
        for line in lines:
            if line.requested_each % mult != 0:
                raise DomainError(
                    ORDER_MULTIPLE_VIOLATION,
                    f"Store '{line.store_id}' request {line.requested_each} is not a "
                    f"multiple of {mult} for SKU '{sku_id}'.",
                )
        unit_lines = [
            AllocationLine(
                store_id=line.store_id,
                tier=line.tier,
                weight=line.weight,
                requested_each=line.requested_each // mult,
            )
            for line in lines
        ]
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_each = max(0, self._ledger.balance(available_bucket, sku_id))
        pool_units = available_each // mult
        total_requested_units = sum(line.requested_each for line in unit_lines)
        if total_requested_units <= pool_units:
            allocated_units = {line.store_id: line.requested_each for line in unit_lines}
        else:
            allocated_units = allocate_scarce(unit_lines, pool_units)
        allocated = {
            store_id: units * mult for store_id, units in allocated_units.items()
        }

        total_allocated = sum(allocated[line.store_id] for line in lines)
        self._ledger.require_available(available_bucket, sku_id, total_allocated)

        allocations: list[dict[str, Any]] = []
        grants: list[AllocationGrant] = []
        for index, line in enumerate(lines, start=1):
            granted = allocated[line.store_id]
            grants.append(
                AllocationGrant(
                    store_id=line.store_id,
                    tier=line.tier,
                    requested_each=line.requested_each,
                    allocated_each=granted,
                )
            )
            allocations.append(grants[-1].to_dict())
            if granted > 0:
                self._ledger.post(
                    f"ALLOCATION:{allocation_id}:LINE:{index}",
                    available_bucket,
                    reserved_bucket,
                    sku_id,
                    granted,
                )
        self._allocations[allocation_id] = FairShareAllocation(
            allocation_id=allocation_id,
            dc_id=dc_id,
            sku_id=sku_id,
            grants=tuple(grants),
            expires_at=expires_at,
        )
        return {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated,
            "allocations": allocations,
        }

    def release_allocation(self, request: dict[str, Any]) -> dict[str, Any]:
        """Return an active allocation's reserved stock to `AVAILABLE` and close it."""
        allocation_id = require_non_empty_text(request, "allocation_id")
        allocation = self._require_active(allocation_id)
        released_each = self._close(allocation, STATUS_RELEASED)
        return {
            "allocation_id": allocation.allocation_id,
            "dc_id": allocation.dc_id,
            "sku_id": allocation.sku_id,
            "released_each": released_each,
            "status": STATUS_RELEASED,
        }

    # --- allocation lifecycle (shared with the business clock) -----------

    def active_allocations(self) -> tuple[FairShareAllocation, ...]:
        """Every `ACTIVE` allocation, in creation order."""
        return tuple(
            allocation
            for allocation in self._allocations.values()
            if allocation.status == STATUS_ACTIVE
        )

    def require_releasable(self, allocation_id: str) -> None:
        """Reject before any effect when the reserved pool cannot cover the grants."""
        allocation = self._require_active(allocation_id)
        reserved_bucket = dc_reserved_bucket(allocation.dc_id)
        for grant in allocation.grants:
            if grant.allocated_each > 0:
                self._ledger.require_available(
                    reserved_bucket, allocation.sku_id, grant.allocated_each
                )

    def expire_allocation(self, allocation_id: str) -> int:
        """Expire an active allocation, releasing its reserved stock; return released EACH."""
        allocation = self._require_active(allocation_id)
        return self._close(allocation, STATUS_EXPIRED)

    def _require_active(self, allocation_id: str) -> FairShareAllocation:
        allocation = self._allocations.get(allocation_id)
        if allocation is None:
            raise DomainError(NOT_FOUND, f"Unknown allocation: '{allocation_id}'.")
        if allocation.status != STATUS_ACTIVE:
            raise DomainError(
                INVALID_STATE,
                f"Allocation '{allocation_id}' is in status '{allocation.status}', "
                f"expected '{STATUS_ACTIVE}'.",
            )
        return allocation

    def _close(self, allocation: FairShareAllocation, new_status: str) -> int:
        """Move every grant out of `RESERVED` back to `AVAILABLE` and set the new status."""
        reserved_bucket = dc_reserved_bucket(allocation.dc_id)
        available_bucket = dc_available_bucket(allocation.dc_id)
        released_each = 0
        for index, grant in enumerate(allocation.grants, start=1):
            if grant.allocated_each <= 0:
                continue
            self._ledger.post(
                f"ALLOCATION:{allocation.allocation_id}:{new_status}:LINE:{index}",
                reserved_bucket,
                available_bucket,
                allocation.sku_id,
                grant.allocated_each,
            )
            released_each += grant.allocated_each
        self._allocations[allocation.allocation_id] = replace(
            allocation, status=new_status
        )
        return released_each

    def _parse_requests(self, request: dict[str, Any], sku_id: str) -> list[AllocationLine]:
        raw_requests = require_list(request, "requests")
        if not raw_requests:
            raise DomainError(INVALID_ARGUMENT, "'requests' must be a non-empty list.")
        lines: list[AllocationLine] = []
        seen_store_ids: set[str] = set()
        for index, raw_request in enumerate(raw_requests):
            entry = require_mapping(raw_request, f"requests[{index}]")
            store_id = require_non_empty_text(entry, "store_id")
            if store_id in seen_store_ids:
                raise DomainError(
                    INVALID_ARGUMENT, f"'requests' contains duplicate store '{store_id}'."
                )
            store = self._master.require_store(store_id)
            quantity = require_positive_int(entry, "quantity")
            unit = require_enum(entry, "unit", UNITS)
            lines.append(
                AllocationLine(
                    store_id=store_id,
                    tier=store.tier,
                    weight=TIER_WEIGHTS[store.tier],
                    requested_each=self._master.to_each(sku_id, quantity, unit),
                )
            )
            seen_store_ids.add(store_id)
        return lines
