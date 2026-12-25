"""Priority fair-share rationing of one SKU's scarce DC stock across stores.

Competing stores are rationed by one of two weighting policies: the
tier-weighted default (`FLAGSHIP` > `STANDARD` > `OUTLET`) or a policy that
weighs each store by its trailing-week consumption of the SKU. Either way the
same `ration_each` arithmetic hands out whole `order_multiple_each` units.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Protocol, Sequence

from b2b_retail.clock import BusinessClock, resolve_as_of_date
from b2b_retail.errors import (
    duplicate_id,
    invalid_request,
    invalid_state,
    location_frozen,
    not_found,
)
from b2b_retail.ledger import MovementStamp, StockLedger, dc_available_bucket
from b2b_retail.master_data import MasterData, Sku
from b2b_retail.order_rules import OrderRulesService, require_exact_multiple
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.regions import StoreRegionBook, require_store_region_access
from b2b_retail.tiers import tier_weight
from b2b_retail.uom import convert_to_each, sku_pack
from b2b_retail.vmi import CONSUMPTION_WINDOW_DAYS

ALLOCATION_STATUS_ACTIVE = "ACTIVE"
ALLOCATION_STATUS_RELEASED = "RELEASED"
ALLOCATION_STATUS_EXPIRED = "EXPIRED"
ALLOCATION_RELEASABLE_STATUSES: tuple[str, ...] = (ALLOCATION_STATUS_ACTIVE,)
ALLOCATION_EXPIRABLE_STATUSES: tuple[str, ...] = (ALLOCATION_STATUS_ACTIVE,)

# The weighting policies `allocate_fair_share` may be asked to ration by.
FAIR_SHARE_POLICY_TIER_WEIGHTED = "TIER_WEIGHTED"
FAIR_SHARE_POLICY_PROPORTIONAL = "PROPORTIONAL_TO_CONSUMPTION"
FAIR_SHARE_POLICIES: tuple[str, ...] = (
    FAIR_SHARE_POLICY_TIER_WEIGHTED,
    FAIR_SHARE_POLICY_PROPORTIONAL,
)
DEFAULT_FAIR_SHARE_POLICY = FAIR_SHARE_POLICY_TIER_WEIGHTED


class ConsumptionWindow(Protocol):
    """The trailing-consumption query the proportional policy weighs by."""

    def trailing_each(
        self, store_id: str, sku_id: str, as_of_date: str, days: int
    ) -> int:
        """Total consumption of the `days` days ending on `as_of_date`, inclusive."""
        ...


@dataclass(frozen=True)
class StoreRequest:
    """One validated store demand, still expressed in the caller's unit."""

    store_id: str
    quantity: int
    unit: str


@dataclass(frozen=True)
class FairShareDraft:
    """A shape-validated `allocate_fair_share` request, before business rules.

    `policy` picks the rationing weights: the tier-weighted default needs no
    date, while the consumption-weighted one reads each store's trailing week
    ending on `as_of_date` (or on the business clock when it is omitted).
    """

    allocation_id: str
    dc_id: str
    sku_id: str
    requests: tuple[StoreRequest, ...]
    ttl_days: int | None = None
    allow_cross_region: bool = False
    policy: str = DEFAULT_FAIR_SHARE_POLICY
    as_of_date: str | None = None


@dataclass(frozen=True)
class Demand:
    """One competing store's demand for the contested SKU, in EACH units."""

    store_id: str
    tier: str
    requested_each: int


@dataclass(frozen=True)
class StoreAllocation:
    """The immutable grant one competing store receives."""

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
    """The immutable outcome of one allocation, its grants in request order.

    `expires_at` is the date the allocation's reserved grants expire on,
    resolved from the requested `ttl_days` and the business clock; `None` means
    the allocation never expires. It is kept on the record, and out of
    `to_dict`, exactly like the stored PO's.
    """

    allocation_id: str
    dc_id: str
    sku_id: str
    total_allocated_each: int
    allocations: tuple[StoreAllocation, ...]
    expires_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "total_allocated_each": self.total_allocated_each,
            "allocations": [
                allocation.to_dict() for allocation in self.allocations
            ],
        }


@dataclass(frozen=True)
class StoredAllocation:
    """The stored outcome of one allocation plus its active/released lifecycle."""

    allocation: FairShareAllocation
    status: str = ALLOCATION_STATUS_ACTIVE


@dataclass(frozen=True)
class AllocationRelease:
    """The immutable outcome of releasing one active fair-share allocation."""

    allocation_id: str
    dc_id: str
    sku_id: str
    released_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "released_each": self.released_each,
            "status": self.status,
        }


def ration_each(
    available_each: int,
    demands: Sequence[Demand],
    unit_multiple: int = 1,
    weights: Sequence[int] | None = None,
) -> tuple[int, ...]:
    """Return the EACH grant per demand, aligned with `demands`.

    Grants are whole multiples of `unit_multiple`, the SKU's
    `order_multiple_each`, so the pool and every demand are counted in whole
    units (`available_each // unit_multiple`, `requested_each // unit_multiple`)
    and any remainder below one unit stays in the DC. When the DC covers every
    demand nothing is rationed. Otherwise the pool is
    handed out in whole-unit weighted rounds — each round floors
    `(pool * weight) // active_weight_sum` for every still-unsatisfied store,
    capped at what that store still needs — until a round grants nothing. Any
    leftover unit is then handed out one at a time, walking the
    unsatisfied stores in priority order (`-weight`, then `store_id`) until the
    pool is dry or every demand is met.

    `weights` are the per-demand rationing weights and default to each demand's
    `tier_weight` (the tier-weighted policy); a policy that weighs by something
    else — trailing consumption — supplies its own, and the leftover order uses
    those same weights. This is the only implementation of the fair-share
    arithmetic.
    """
    requested_units = [
        demand.requested_each // unit_multiple for demand in demands
    ]
    pool_units = max(available_each, 0) // unit_multiple
    if sum(requested_units) <= pool_units:
        return tuple(demand.requested_each for demand in demands)
    grants = _ration_units(
        pool_units,
        requested_units,
        _demand_weights(demands, weights),
        [demand.store_id for demand in demands],
    )
    return tuple(grant * unit_multiple for grant in grants)


def _demand_weights(
    demands: Sequence[Demand], weights: Sequence[int] | None
) -> list[int]:
    """Use the supplied weights, or the tier weights of the demands themselves."""
    if weights is None:
        return [tier_weight(demand.tier) for demand in demands]
    return list(weights)


def _ration_units(
    pool_units: int,
    requested_units: Sequence[int],
    weights: Sequence[int],
    store_ids: Sequence[str],
) -> tuple[int, ...]:
    """Hand out `pool_units` whole units across the demands, weighted."""
    grants = [0] * len(requested_units)
    needs = list(requested_units)
    pool = max(pool_units, 0)
    while pool > 0:
        active = [index for index, need in enumerate(needs) if need > 0]
        if not active:
            break
        active_weight = sum(weights[index] for index in active)
        round_grants = {
            index: min((pool * weights[index]) // active_weight, needs[index])
            for index in active
        }
        granted = sum(round_grants.values())
        if granted == 0:
            break
        for index, grant in round_grants.items():
            grants[index] += grant
            needs[index] -= grant
        pool -= granted
    order = sorted(
        range(len(requested_units)),
        key=lambda index: (-weights[index], store_ids[index]),
    )
    while pool > 0:
        handed_out = False
        for index in order:
            if pool == 0:
                break
            if needs[index] <= 0:
                continue
            grants[index] += 1
            needs[index] -= 1
            pool -= 1
            handed_out = True
        if not handed_out:
            break
    return tuple(grants)


class FairShareService:
    """Rations one SKU's scarce DC stock across competing stores."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        order_rules: OrderRulesService,
        clock: BusinessClock,
        regions: StoreRegionBook,
        consumption: ConsumptionWindow,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._order_rules = order_rules
        self._clock = clock
        self._regions = regions
        self._consumption = consumption
        self._allocations: dict[str, StoredAllocation] = {}

    def allocate(
        self, draft: FairShareDraft, *, stamp: MovementStamp
    ) -> FairShareAllocation:
        """Grant every store its fair share, then reserve the granted EACH.

        Every rule is checked before the ledger is touched, so a rejected
        allocation changes nothing. Rationing happens in whole multiples of the
        SKU's `order_multiple_each`, so every grant is a whole multiple and any
        leftover below one multiple stays in `DC:<dc_id>:AVAILABLE`.
        """
        if draft.allocation_id in self._allocations:
            raise duplicate_id("allocation", draft.allocation_id)
        # An optional TTL is resolved before any state changes, so an unset
        # clock rejects the whole allocation untouched.
        expires_at = self._clock.expires_at(draft.ttl_days)
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        if self._freezes.is_frozen(draft.dc_id, sku.sku_id):
            raise location_frozen(draft.dc_id, sku.sku_id)
        demands = self._demands(draft.requests, sku)
        self._require_regional_access(demands, dc.region, draft.allow_cross_region)
        multiple = self._order_rules.order_multiple_each(sku.sku_id)
        _require_multiple_demands(demands, multiple)
        grants = ration_each(
            self._ledger.balance(dc_available_bucket(draft.dc_id), sku.sku_id),
            demands,
            multiple,
            weights=self._weights(draft, sku.sku_id, demands),
        )
        allocations = tuple(
            StoreAllocation(
                store_id=demand.store_id,
                tier=demand.tier,
                requested_each=demand.requested_each,
                allocated_each=grant,
            )
            for demand, grant in zip(demands, grants)
        )
        self._reserve(
            draft.allocation_id, draft.dc_id, sku.sku_id, allocations, stamp
        )
        allocation = FairShareAllocation(
            allocation_id=draft.allocation_id,
            dc_id=draft.dc_id,
            sku_id=sku.sku_id,
            total_allocated_each=sum(grants),
            allocations=allocations,
            expires_at=expires_at,
        )
        self._allocations[draft.allocation_id] = StoredAllocation(allocation)
        return allocation

    def release(
        self, allocation_id: str, *, stamp: MovementStamp
    ) -> AllocationRelease:
        """Return every active allocation grant from RESERVED to AVAILABLE.

        Unknown allocations raise NOT_FOUND and a second release raises
        INVALID_STATE, both before any ledger effect.
        """
        stored = self._require_in_status(
            allocation_id, ALLOCATION_RELEASABLE_STATUSES
        )
        allocation = stored.allocation
        released_each = self._release_grants(
            stored, ALLOCATION_STATUS_RELEASED, stamp
        )
        return AllocationRelease(
            allocation_id=allocation.allocation_id,
            dc_id=allocation.dc_id,
            sku_id=allocation.sku_id,
            released_each=released_each,
            status=ALLOCATION_STATUS_RELEASED,
        )

    def expire(self, allocation_id: str, *, stamp: MovementStamp) -> int:
        """Release a due active allocation's grants and park it EXPIRED.

        Returns the EACH released, which is what the expiry sweep reports; the
        release itself is the very same one `release` performs.
        """
        stored = self._require_in_status(
            allocation_id, ALLOCATION_EXPIRABLE_STATUSES
        )
        return self._release_grants(stored, ALLOCATION_STATUS_EXPIRED, stamp)

    def due_for_expiry(self, as_of_date: str) -> tuple[tuple[str, str], ...]:
        """List `(expires_at, allocation_id)` of every active grant already due.

        A released or already expired allocation is never returned, however old
        its `expires_at` is.
        """
        due: list[tuple[str, str]] = []
        for stored in self._allocations.values():
            expires_at = stored.allocation.expires_at
            if stored.status != ALLOCATION_STATUS_ACTIVE or expires_at is None:
                continue
            if expires_at <= as_of_date:
                due.append((expires_at, stored.allocation.allocation_id))
        return tuple(sorted(due))

    def _require_in_status(
        self, allocation_id: str, allowed: Sequence[str]
    ) -> StoredAllocation:
        """Resolve a stored allocation whose lifecycle status allows the action."""
        stored = self._allocations.get(allocation_id)
        if stored is None:
            raise not_found("allocation", allocation_id)
        if stored.status not in allowed:
            raise invalid_state("allocation", allocation_id, stored.status, allowed)
        return stored

    def _release_grants(
        self, stored: StoredAllocation, status: str, stamp: MovementStamp
    ) -> int:
        """Move every positive grant of a stored allocation back to AVAILABLE.

        This is the only allocation-release implementation: `release` and
        `expire` differ only in the status they park the allocation in and in the
        stamp their movements carry.
        """
        allocation = stored.allocation
        lines = [
            (allocation.sku_id, grant.allocated_each)
            for grant in allocation.allocations
            if grant.allocated_each > 0
        ]
        self._ledger.record_allocation_release(
            allocation.dc_id,
            lines,
            meta=stamp.for_entity(allocation.allocation_id),
        )
        self._allocations[allocation.allocation_id] = replace(stored, status=status)
        return sum(quantity for _, quantity in lines)

    def _weights(
        self, draft: FairShareDraft, sku_id: str, demands: Sequence[Demand]
    ) -> tuple[int, ...]:
        """Resolve the per-demand rationing weights of the draft's policy.

        The tier-weighted policy weighs by `tier_weight`. The consumption
        policy weighs every demand by its store's trailing-week consumption of
        the SKU, floored at one so a store that consumed nothing still takes
        part in the remainder round; that window ends on `as_of_date`, falling
        back to the business clock exactly as every other as-of rule does.
        """
        if draft.policy == FAIR_SHARE_POLICY_TIER_WEIGHTED:
            return tuple(tier_weight(demand.tier) for demand in demands)
        as_of_date = resolve_as_of_date(self._clock, draft.as_of_date)
        return tuple(
            max(
                1,
                self._consumption.trailing_each(
                    demand.store_id, sku_id, as_of_date, CONSUMPTION_WINDOW_DAYS
                ),
            )
            for demand in demands
        )

    def _require_regional_access(
        self, demands: Sequence[Demand], dc_region: str, allow_cross_region: bool
    ) -> None:
        """Reject the whole allocation when any store is outside the DC's region.

        Every requested store is checked before a single grant is reserved, so a
        region-crossing allocation is rejected atomically.
        """
        for demand in demands:
            require_store_region_access(
                demand.store_id,
                self._regions.region_of(demand.store_id),
                dc_region,
                allow_cross_region=allow_cross_region,
            )

    def _demands(
        self, requests: Sequence[StoreRequest], sku: Sku
    ) -> tuple[Demand, ...]:
        """Resolve each request to a registered store and its EACH demand."""
        _require_unique_stores(requests)
        demands: list[Demand] = []
        for request in requests:
            store = self._master_data.require_store(request.store_id)
            demands.append(
                Demand(
                    store_id=store.store_id,
                    tier=store.tier,
                    requested_each=convert_to_each(
                        sku_pack(sku), request.quantity, request.unit
                    ),
                )
            )
        return tuple(demands)

    def _reserve(
        self,
        allocation_id: str,
        dc_id: str,
        sku_id: str,
        allocations: Sequence[StoreAllocation],
        stamp: MovementStamp,
    ) -> None:
        """Move every positive grant from AVAILABLE to RESERVED, in request order."""
        self._ledger.record_reservations_by_line(
            dc_id,
            [
                (sku_id, allocation.allocated_each)
                for allocation in allocations
                if allocation.allocated_each > 0
            ],
            meta=stamp.for_entity(allocation_id),
        )


def _require_unique_stores(requests: Sequence[StoreRequest]) -> None:
    """Reject a request list that names the same store more than once."""
    seen: set[str] = set()
    for request in requests:
        if request.store_id in seen:
            raise invalid_request(
                f"requests must not repeat store_id {request.store_id}."
            )
        seen.add(request.store_id)


def _require_multiple_demands(demands: Sequence[Demand], multiple: int) -> None:
    """Reject any store demand that is not a whole multiple of `multiple`."""
    for demand in demands:
        require_exact_multiple(
            demand.requested_each,
            multiple,
            f"requested_each for {demand.store_id}",
        )
