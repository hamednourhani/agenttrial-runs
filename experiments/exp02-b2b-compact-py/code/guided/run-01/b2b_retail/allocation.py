from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any, Callable, Sequence

from .clock import BusinessClock, expires_at_from_ttl, resolve_as_of_date
from .contract import (
    ERROR_CONFLICT,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .dates import optional_iso_date
from .ledger import MovementRequest, StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData, Sku, Store, tier_weight
from .order_rules import OrderRules
from .reconciliation import FreezeRegistry
from .regions import RegionPolicy, allow_cross_region
from .uom import require_unit
from .validation import (
    optional_positive_int,
    require_choice,
    require_list,
    require_mapping,
    require_positive_int,
    require_text,
)

ALLOCATION_STATUS_ACTIVE = "ACTIVE"
ALLOCATION_STATUS_RELEASED = "RELEASED"
ALLOCATION_STATUS_EXPIRED = "EXPIRED"

# Fair-share weighting rules: store tier priority, or trailing consumption.
FAIR_SHARE_POLICY_TIER_WEIGHTED = "TIER_WEIGHTED"
FAIR_SHARE_POLICY_CONSUMPTION = "PROPORTIONAL_TO_CONSUMPTION"
FAIR_SHARE_POLICIES: tuple[str, ...] = (
    FAIR_SHARE_POLICY_TIER_WEIGHTED,
    FAIR_SHARE_POLICY_CONSUMPTION,
)
DEFAULT_FAIR_SHARE_POLICY = FAIR_SHARE_POLICY_TIER_WEIGHTED

# (store_id, sku_id, as_of_date) -> trailing 7-day consumption in whole EACH.
TrailingConsumption = Callable[[str, str, str], int]


def resolve_fair_share_policy(policy: Any) -> str:
    """Validate the optional fair-share weighting policy (default: tier weighted)."""
    if policy is None:
        return DEFAULT_FAIR_SHARE_POLICY
    return require_choice(policy, "policy", FAIR_SHARE_POLICIES)


@dataclass(frozen=True)
class StoreDemand:
    """One competing store's converted request, annotated with its share weight."""

    store_id: str
    tier: str
    weight: int
    requested_each: int


@dataclass(frozen=True)
class StoreAllocation:
    """The rationing outcome for one store, in input order."""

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


def allocate_fair_share(
    demands: Sequence[StoreDemand],
    pool_each: int,
    order_multiple_each: int = 1,
) -> list[StoreAllocation]:
    """Ration `pool_each` whole EACH units across stores by weighted fair share.

    Each demand carries its own `weight` (store tier, or trailing consumption).
    Allocation operates in whole multiples of `order_multiple_each`: the pool and
    each demand are expressed in units of that multiple, the weighted share and
    leftover tie-break rules apply on whole units, and each store's allocation is
    converted back to EACH. Leftover units below one multiple stay unallocated.
    """
    unit = order_multiple_each
    allocated_units = [0] * len(demands)
    remaining_units = [demand.requested_each // unit for demand in demands]
    pool_units = max(0, pool_each) // unit

    while pool_units > 0:
        active = [index for index in range(len(demands)) if remaining_units[index] > 0]
        if not active:
            break
        active_weight = sum(demands[index].weight for index in active)
        shares = {
            index: min(
                (pool_units * demands[index].weight) // active_weight,
                remaining_units[index],
            )
            for index in active
        }
        if not any(shares.values()):
            break
        for index, share in shares.items():
            allocated_units[index] += share
            remaining_units[index] -= share
            pool_units -= share

    leftover_order = sorted(
        (index for index in range(len(demands)) if remaining_units[index] > 0),
        key=lambda index: (-demands[index].weight, demands[index].store_id),
    )
    for index in leftover_order:
        if pool_units <= 0:
            break
        allocated_units[index] += 1
        remaining_units[index] -= 1
        pool_units -= 1

    return [
        StoreAllocation(
            store_id=demand.store_id,
            tier=demand.tier,
            requested_each=demand.requested_each,
            allocated_each=allocated_units[index] * unit,
        )
        for index, demand in enumerate(demands)
    ]


@dataclass(frozen=True)
class AllocationLineRequest:
    """One store's requested quantity before SKU lookup and UOM conversion."""

    store_id: str
    quantity: int
    unit: str


@dataclass(frozen=True)
class FairShareAllocation:
    """One stored fair-share allocation and its reservation lifecycle state."""

    allocation_id: str
    dc_id: str
    sku_id: str
    allocations: tuple[StoreAllocation, ...]
    status: str
    expires_at: str | None = None

    @property
    def total_allocated_each(self) -> int:
        return sum(item.allocated_each for item in self.allocations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "total_allocated_each": self.total_allocated_each,
            "allocations": [item.to_dict() for item in self.allocations],
        }


class FairShareService:
    """Priority fair-share rationing of one DC SKU into the RESERVED bucket."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        order_rules: OrderRules,
        clock: BusinessClock,
        regions: RegionPolicy,
        consumption: TrailingConsumption,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._order_rules = order_rules
        self._clock = clock
        self._regions = regions
        self._consumption = consumption
        self._allocations: dict[str, FairShareAllocation] = {}

    def allocate(
        self,
        *,
        allocation_id: str,
        dc_id: str,
        sku_id: str,
        requests: Sequence[AllocationLineRequest],
        policy: str = DEFAULT_FAIR_SHARE_POLICY,
        as_of_date: str | None = None,
        ttl_days: int | None = None,
        allow_cross_region: bool = False,
    ) -> dict[str, Any]:
        expires_at = expires_at_from_ttl(self._clock, ttl_days)
        if allocation_id in self._allocations:
            raise DomainError(
                ERROR_CONFLICT, f"Allocation '{allocation_id}' already exists."
            )
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        self._freezes.require_unfrozen(dc_id, (sku.sku_id,))
        demands = self._demands(
            sku=sku, requests=requests, policy=policy, as_of_date=as_of_date
        )
        # Regional check runs before any movement, so a rejected request leaves
        # no partial allocations behind.
        self._regions.require_stores_permitted(
            store_ids=[demand.store_id for demand in demands],
            dc_id=dc_id,
            allow_cross_region=allow_cross_region,
        )
        order_multiple_each = self._order_rules.order_multiple_each(sku.sku_id)
        for demand in demands:
            self._order_rules.require_order_multiple(sku.sku_id, demand.requested_each)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        allocations = allocate_fair_share(
            demands,
            self._ledger.balance(available_bucket, sku.sku_id),
            order_multiple_each,
        )
        # record_many validates every movement before applying any of them, so a
        # rejected allocation leaves no ledger or allocation state behind.
        self._ledger.record_many(
            [
                MovementRequest(
                    movement_id=f"ALLOC:{allocation_id}:{index}",
                    from_bucket=available_bucket,
                    to_bucket=reserved_bucket,
                    sku_id=sku.sku_id,
                    quantity_each=allocation.allocated_each,
                    cause_id=allocation_id,
                )
                for index, allocation in enumerate(allocations)
                if allocation.allocated_each > 0
            ]
        )
        stored = FairShareAllocation(
            allocation_id=allocation_id,
            dc_id=dc_id,
            sku_id=sku.sku_id,
            allocations=tuple(allocations),
            status=ALLOCATION_STATUS_ACTIVE,
            expires_at=expires_at,
        )
        self._allocations[allocation_id] = stored
        return stored.to_dict()

    # --- allocation lifecycle ---------------------------------------------

    def require_allocation(self, allocation_id: str) -> FairShareAllocation:
        allocation = self._allocations.get(allocation_id)
        if allocation is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Allocation '{allocation_id}' does not exist."
            )
        return allocation

    def release_allocation(self, allocation_id: str) -> dict[str, Any]:
        """Release an active allocation's reserved stock back to AVAILABLE."""
        allocation = self.require_allocation(allocation_id)
        if allocation.status != ALLOCATION_STATUS_ACTIVE:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Allocation '{allocation_id}' is '{allocation.status}' and cannot be released.",
            )
        released_each = self._settle(allocation, ALLOCATION_STATUS_RELEASED)
        return {
            "allocation_id": allocation.allocation_id,
            "dc_id": allocation.dc_id,
            "sku_id": allocation.sku_id,
            "released_each": released_each,
            "status": ALLOCATION_STATUS_RELEASED,
        }

    def active_due(self, as_of: str) -> tuple[tuple[str, str], ...]:
        """`(expires_at, allocation_id)` for active allocations due on or before `as_of`."""
        return tuple(
            sorted(
                (allocation.expires_at, allocation.allocation_id)
                for allocation in self._allocations.values()
                if allocation.status == ALLOCATION_STATUS_ACTIVE
                and allocation.expires_at is not None
                and allocation.expires_at <= as_of
            )
        )

    def expire_allocation(self, allocation_id: str) -> int:
        """Expire one active allocation, returning the stock it released."""
        allocation = self.require_allocation(allocation_id)
        if allocation.status != ALLOCATION_STATUS_ACTIVE:
            return 0
        return self._settle(allocation, ALLOCATION_STATUS_EXPIRED)

    def _settle(self, allocation: FairShareAllocation, status: str) -> int:
        """Move every allocated quantity from RESERVED back to AVAILABLE."""
        available_bucket = dc_available_bucket(allocation.dc_id)
        reserved_bucket = dc_reserved_bucket(allocation.dc_id)
        movements = [
            MovementRequest(
                movement_id=f"ALLOC:{allocation.allocation_id}:{status}:{index}",
                from_bucket=reserved_bucket,
                to_bucket=available_bucket,
                sku_id=allocation.sku_id,
                quantity_each=item.allocated_each,
                cause_id=allocation.allocation_id,
            )
            for index, item in enumerate(allocation.allocations)
            if item.allocated_each > 0
        ]
        self._ledger.record_many(movements)
        self._allocations[allocation.allocation_id] = replace(allocation, status=status)
        return allocation.total_allocated_each

    def _demands(
        self,
        *,
        sku: Sku,
        requests: Sequence[AllocationLineRequest],
        policy: str,
        as_of_date: str | None,
    ) -> list[StoreDemand]:
        """Validate each competing store request and convert it to whole EACH."""
        demands: list[StoreDemand] = []
        seen: set[str] = set()
        for line in requests:
            store = self._master.require_store(line.store_id)
            if store.store_id in seen:
                raise DomainError(
                    ERROR_VALIDATION,
                    f"Store '{store.store_id}' appears more than once in 'requests'.",
                )
            seen.add(store.store_id)
            demands.append(
                StoreDemand(
                    store_id=store.store_id,
                    tier=store.tier,
                    weight=self._weight(
                        store=store,
                        sku_id=sku.sku_id,
                        policy=policy,
                        as_of_date=as_of_date,
                    ),
                    requested_each=sku.to_each(line.quantity, line.unit),
                )
            )
        return demands

    def _weight(
        self,
        *,
        store: Store,
        sku_id: str,
        policy: str,
        as_of_date: str | None,
    ) -> int:
        """The single fair-share weight rule: tier weight or trailing consumption."""
        if policy == FAIR_SHARE_POLICY_TIER_WEIGHTED:
            return tier_weight(store.tier)
        return max(1, self._trailing_consumption(store.store_id, sku_id, as_of_date))

    def _trailing_consumption(
        self, store_id: str, sku_id: str, as_of_date: str | None
    ) -> int:
        """Reported consumption over `[as_of_date - 6, as_of_date]` for one store."""
        resolved = resolve_as_of_date(as_of_date, self._clock, "as_of_date")
        return self._consumption(store_id, sku_id, resolved)

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every fair-share allocation."""
        return copy.deepcopy({"allocations": self._allocations})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the allocation registry with a fresh deep copy of `snapshot`."""
        self._allocations = copy.deepcopy(snapshot["allocations"])


# --- operation handlers ---------------------------------------------------


def _parse_requests(request: Request) -> list[AllocationLineRequest]:
    raw_requests = require_list(request.get("requests"), "requests")
    if not raw_requests:
        raise DomainError(ERROR_VALIDATION, "'requests' must not be empty.")
    lines: list[AllocationLineRequest] = []
    for index, raw_line in enumerate(raw_requests):
        line = require_mapping(raw_line, f"requests[{index}]")
        lines.append(
            AllocationLineRequest(
                store_id=require_text(line.get("store_id"), f"requests[{index}].store_id"),
                quantity=require_positive_int(line.get("quantity"), f"requests[{index}].quantity"),
                unit=require_unit(line.get("unit"), f"requests[{index}].unit"),
            )
        )
    return lines


def _allocate_fair_share(service: FairShareService, request: Request) -> dict[str, Any]:
    return service.allocate(
        allocation_id=require_text(request.get("allocation_id"), "allocation_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        requests=_parse_requests(request),
        policy=resolve_fair_share_policy(request.get("policy")),
        as_of_date=optional_iso_date(request, "as_of_date"),
        ttl_days=optional_positive_int(request, "ttl_days"),
        allow_cross_region=allow_cross_region(request),
    )


def _release_allocation(service: FairShareService, request: Request) -> dict[str, Any]:
    return service.release_allocation(
        require_text(request.get("allocation_id"), "allocation_id")
    )


def handlers(service: FairShareService) -> dict[str, Handler]:
    return {
        "allocate_fair_share": lambda request: _allocate_fair_share(service, request),
        "release_allocation": lambda request: _release_allocation(service, request),
    }
