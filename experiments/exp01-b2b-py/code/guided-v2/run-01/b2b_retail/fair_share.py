"""Priority fair-share rationing of scarce DC stock across competing stores.

When several stores compete for the same SKU at a DC, a request that fits the
available stock is honored in full; otherwise the scarce pool is rationed in
whole units proportional to each store's weighting, with the indivisible
remainder handed out one unit at a time by weight priority. The weighting comes
from the allocation's ``policy``: ``TIER_WEIGHTED`` (the default) weights each
store by its tier, while ``PROPORTIONAL_TO_CONSUMPTION`` weights it by its
trailing 7-day consumption of the SKU. The unit is the SKU's
``order_multiple_each``: every claim must be a whole multiple of it, the pool is
floored to whole multiples, and any leftover below one multiple stays available.
Every granted unit moves from ``DC:<dc>:AVAILABLE`` to ``DC:<dc>:RESERVED`` in
one atomic batch.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Protocol, Sequence

from .business_clock import BusinessClock, parse_ttl_days, ttl_expires_at
from .errors import DomainError
from .ledger import (
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef, Sku
from .order_rules import OrderRulesBook, assert_whole_multiple
from .reconciliation import FreezeBook
from .regions import (
    StoreRegionBook,
    assert_stores_in_dc_region,
    parse_allow_cross_region,
)
from .uom import UOM_UNITS, convert_to_each
from .validation import (
    optional_choice,
    optional_iso_date,
    require_choice,
    require_int,
    require_non_empty_str,
)

# Keys mirror models.STORE_TIERS: the authoritative tier -> weight table.
TIER_WEIGHTS: dict[str, int] = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

#: Weight every store by its tier (the original rationing rule).
FAIR_SHARE_POLICY_TIER_WEIGHTED = "TIER_WEIGHTED"
#: Weight every store by its trailing 7-day consumption of the rationed SKU.
FAIR_SHARE_POLICY_PROPORTIONAL_TO_CONSUMPTION = "PROPORTIONAL_TO_CONSUMPTION"

#: Every weighting policy ``allocate_fair_share`` accepts.
FAIR_SHARE_POLICIES: tuple[str, ...] = (
    FAIR_SHARE_POLICY_TIER_WEIGHTED,
    FAIR_SHARE_POLICY_PROPORTIONAL_TO_CONSUMPTION,
)

#: The weighting policy used when a request names none.
DEFAULT_FAIR_SHARE_POLICY = FAIR_SHARE_POLICY_TIER_WEIGHTED

ALLOCATION_STATUS_ACTIVE = "ACTIVE"
ALLOCATION_STATUS_RELEASED = "RELEASED"
ALLOCATION_STATUS_EXPIRED = "EXPIRED"


class ConsumptionSource(Protocol):
    """The trailing-consumption query the proportional policy rations by."""

    def trailing_consumption(
        self, store_id: str, sku_id: str, as_of_date: str
    ) -> int:
        """Return ``(store_id, sku_id)`` consumption over the trailing 7 days."""


def tier_weight(tier: str) -> int:
    """Return the fairness weight of ``tier``."""
    weight = TIER_WEIGHTS.get(tier)
    if weight is None:
        raise DomainError("INVALID_STATE", f"Unknown store tier '{tier}'.")
    return weight


def consumption_weight(consumed_each: int) -> int:
    """Return the rationing weight of a store's trailing 7-day consumption."""
    return max(1, consumed_each)


def allocation_movement_id(allocation_id: str, store_id: str) -> str:
    """Return the deterministic ledger movement id of one store's grant."""
    return f"ALLOC:{allocation_id}:{store_id}"


def allocation_release_movement_id(allocation_id: str, store_id: str) -> str:
    """Return the deterministic ledger movement id releasing one store's grant."""
    return f"RELEASE:{allocation_id}:{store_id}"


@dataclass(frozen=True)
class StoreRequest:
    """One store's validated claim, quantity denominated in EACH."""

    store_id: str
    tier: str
    requested_each: int


@dataclass(frozen=True)
class AllocationDraft:
    """Validated ``allocate_fair_share`` request fields.

    ``ttl_days`` is the optional lifetime of the grants; the allocation lapses
    that many days after the current business date. ``occurred_at`` is the
    movement business date the request named, or ``None`` for the clock date.
    ``allow_cross_region`` lifts the region restriction of any store that has
    one assigned. ``policy`` selects the rationing weights and ``as_of_date`` is
    the day the trailing consumption window ends (``None`` for the clock date).
    """

    allocation_id: str
    dc_id: str
    sku_id: str
    requests: tuple[StoreRequest, ...]
    ttl_days: int | None = None
    occurred_at: str | None = None
    allow_cross_region: bool = False
    policy: str = DEFAULT_FAIR_SHARE_POLICY
    as_of_date: str | None = None


@dataclass(frozen=True)
class AllocationLine:
    """Requested versus granted EACH quantity of one competing store."""

    store_id: str
    tier: str
    requested_each: int
    allocated_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "tier": self.tier,
            "requested_each": self.requested_each,
            "allocated_each": self.allocated_each,
        }


@dataclass(frozen=True)
class FairShareAllocation:
    """An immutable completed fair-share allocation, lines in input order.

    ``expires_at`` is the business date the grants lapse on (``None`` when the
    request carried no ``ttl_days``); it is internal bookkeeping and is not part
    of the serialized allocation.
    """

    allocation_id: str
    dc_id: str
    sku_id: str
    lines: tuple[AllocationLine, ...]
    status: str = ALLOCATION_STATUS_ACTIVE
    expires_at: str | None = None

    @property
    def total_allocated_each(self) -> int:
        """Return the total EACH quantity granted across every store."""
        return sum(line.allocated_each for line in self.lines)

    def with_released(self) -> FairShareAllocation:
        """Return a copy marked ``RELEASED``, its reservations given back."""
        return replace(self, status=ALLOCATION_STATUS_RELEASED)

    def with_expired(self) -> FairShareAllocation:
        """Return a copy marked ``EXPIRED``, its grants lapsed with the clock."""
        return replace(self, status=ALLOCATION_STATUS_EXPIRED)

    def as_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "total_allocated_each": self.total_allocated_each,
            "allocations": [line.as_dict() for line in self.lines],
        }


@dataclass(frozen=True)
class AllocationReleaseResult:
    """Outcome of one succeeded ``release_allocation``."""

    allocation_id: str
    dc_id: str
    sku_id: str
    released_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "allocation_id": self.allocation_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "released_each": self.released_each,
            "status": self.status,
        }


def is_due_allocation(allocation: FairShareAllocation, on_or_before: str) -> bool:
    """Return True when ``allocation`` is ``ACTIVE`` and its TTL has lapsed."""
    return (
        allocation.status == ALLOCATION_STATUS_ACTIVE
        and allocation.expires_at is not None
        and allocation.expires_at <= on_or_before
    )


class AllocationBook:
    """Per-instance registry of fair-share allocations, keyed by ``allocation_id``."""

    def __init__(self) -> None:
        self._allocations: dict[str, FairShareAllocation] = {}

    def has(self, allocation_id: str) -> bool:
        return allocation_id in self._allocations

    def add(self, allocation: FairShareAllocation) -> FairShareAllocation:
        if allocation.allocation_id in self._allocations:
            raise DomainError(
                "CONFLICT",
                f"Allocation '{allocation.allocation_id}' already exists.",
            )
        self._allocations[allocation.allocation_id] = allocation
        return allocation

    def get(self, allocation_id: str) -> FairShareAllocation:
        allocation = self._allocations.get(allocation_id)
        if allocation is None:
            raise DomainError(
                "NOT_FOUND", f"Unknown allocation: '{allocation_id}'."
            )
        return allocation

    def replace(self, allocation: FairShareAllocation) -> None:
        """Store ``allocation`` in place of the existing version with the same id."""
        if allocation.allocation_id not in self._allocations:
            raise DomainError(
                "NOT_FOUND",
                f"Unknown allocation: '{allocation.allocation_id}'.",
            )
        self._allocations[allocation.allocation_id] = allocation

    def due_allocations(self, on_or_before: str) -> tuple[FairShareAllocation, ...]:
        """Return every active allocation whose TTL lapsed by ``on_or_before``."""
        return tuple(
            allocation
            for allocation in self._allocations.values()
            if is_due_allocation(allocation, on_or_before)
        )


def parse_allocation(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> AllocationDraft:
    """Validate an ``allocate_fair_share`` request against the catalog."""
    allocation_id = require_non_empty_str(request, "allocation_id")
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    catalog.get_dc(dc_id)
    sku = catalog.get_sku(sku_id)
    return AllocationDraft(
        allocation_id=allocation_id,
        dc_id=dc_id,
        sku_id=sku.sku_id,
        requests=_parse_store_requests(catalog, sku, request),
        ttl_days=parse_ttl_days(request),
        occurred_at=optional_iso_date(request, "occurred_at"),
        allow_cross_region=parse_allow_cross_region(request),
        policy=optional_choice(
            request,
            "policy",
            FAIR_SHARE_POLICIES,
            default=DEFAULT_FAIR_SHARE_POLICY,
        ),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _parse_store_requests(
    catalog: MasterDataCatalog, sku: Sku, request: dict[str, Any]
) -> tuple[StoreRequest, ...]:
    """Validate ``requests``: unique registered stores, EACH-converted claims."""
    raw_requests = request.get("requests")
    if type(raw_requests) is not list or not raw_requests:
        raise DomainError("VALIDATION", "'requests' must be a non-empty list.")
    parsed: list[StoreRequest] = []
    seen: set[str] = set()
    for index, raw_request in enumerate(raw_requests):
        if type(raw_request) is not dict:
            raise DomainError(
                "VALIDATION", f"'requests[{index}]' must be an object."
            )
        store_id = require_non_empty_str(raw_request, "store_id")
        quantity = require_int(raw_request, "quantity", minimum=1)
        unit = require_choice(raw_request, "unit", UOM_UNITS)
        store = catalog.get_store(store_id)
        if store.store_id in seen:
            raise DomainError(
                "VALIDATION",
                f"'requests' must not repeat store '{store.store_id}'.",
            )
        seen.add(store.store_id)
        parsed.append(
            StoreRequest(
                store_id=store.store_id,
                tier=store.tier,
                requested_each=convert_to_each(sku, quantity, unit),
            )
        )
    return tuple(parsed)


def compute_grants(
    requests: Sequence[StoreRequest],
    available_each: int,
    *,
    weights: Sequence[int],
    order_multiple_each: int = 1,
) -> tuple[int, ...]:
    """Return the EACH quantity granted to each request, in input order.

    Everything is granted when the total claim fits the available stock;
    otherwise the scarce pool is rationed proportionally to each request's
    weight in whole ``order_multiple_each`` units and any indivisible leftover
    unit is handed out by priority. Whatever is left below one whole multiple
    stays unreserved. ``weights`` is aligned with ``requests``.
    """
    unit = order_multiple_each
    needs = [request.requested_each // unit for request in requests]
    pool = max(available_each, 0) // unit
    if sum(needs) <= pool:
        return tuple(request.requested_each for request in requests)
    grants = [0] * len(needs)
    pool = _ration_proportionally(requests, weights, needs, grants, pool)
    _ration_by_priority(requests, weights, needs, grants, pool)
    return tuple(granted * unit for granted in grants)


def _ration_proportionally(
    requests: Sequence[StoreRequest],
    weights: Sequence[int],
    needs: list[int],
    grants: list[int],
    pool: int,
) -> int:
    """Grant whole weighted units round by round; return the unspent pool.

    Each round hands every still-unsatisfied store the integer floor
    ``(pool * weight) // active_weight_sum`` of its share, capped at its
    remaining need, and repeats with the shrunken pool and active set until no
    store earns a whole weighted unit.
    """
    while pool > 0:
        active = [i for i, need in enumerate(needs) if need > 0]
        if not active:
            break
        weight_sum = sum(weights[i] for i in active)
        shares = {
            i: min((pool * weights[i]) // weight_sum, needs[i]) for i in active
        }
        round_total = sum(shares.values())
        if round_total == 0:
            break
        for i, share in shares.items():
            grants[i] += share
            needs[i] -= share
        pool -= round_total
    return pool


def _ration_by_priority(
    requests: Sequence[StoreRequest],
    weights: Sequence[int],
    needs: list[int],
    grants: list[int],
    pool: int,
) -> None:
    """Hand out single leftover units by ``(-weight, store_id)``."""
    while pool > 0:
        pending = [i for i, need in enumerate(needs) if need > 0]
        if not pending:
            return
        pending.sort(key=lambda i: (-weights[i], requests[i].store_id))
        for i in pending:
            if pool == 0:
                return
            grants[i] += 1
            needs[i] -= 1
            pool -= 1


class FairShareService:
    """Rations scarce DC stock across competing stores and reserves the grants."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        freezes: FreezeBook,
        allocations: AllocationBook,
        regions: StoreRegionBook,
        rules: OrderRulesBook,
        clock: BusinessClock,
        consumption: ConsumptionSource,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._freezes = freezes
        self._allocations = allocations
        self._regions = regions
        self._rules = rules
        self._clock = clock
        self._consumption = consumption

    def _weights(self, draft: AllocationDraft) -> tuple[int, ...]:
        """Return each competing store's rationing weight under ``draft``."""
        if draft.policy == FAIR_SHARE_POLICY_PROPORTIONAL_TO_CONSUMPTION:
            as_of_date = self._clock.as_of_date(draft.as_of_date)
            return tuple(
                consumption_weight(
                    self._consumption.trailing_consumption(
                        request.store_id, draft.sku_id, as_of_date
                    )
                )
                for request in draft.requests
            )
        return tuple(tier_weight(request.tier) for request in draft.requests)

    def allocate(self, draft: AllocationDraft) -> FairShareAllocation:
        """Reserve each store's fair share, moving EACH from AVAILABLE to RESERVED."""
        if self._allocations.has(draft.allocation_id):
            raise DomainError(
                "CONFLICT",
                f"Allocation '{draft.allocation_id}' already exists.",
            )
        dc = self._catalog.get_dc(draft.dc_id)
        sku = self._catalog.get_sku(draft.sku_id)
        assert_stores_in_dc_region(
            self._catalog,
            self._regions,
            dc_id=dc.dc_id,
            store_ids=tuple(request.store_id for request in draft.requests),
            allow_cross_region=draft.allow_cross_region,
        )
        expires_at = ttl_expires_at(self._clock, draft.ttl_days)
        multiple = self._rules.order_multiple_for(sku.sku_id)
        for request in draft.requests:
            assert_whole_multiple(
                request.requested_each,
                multiple,
                label=f"Requested quantity of store '{request.store_id}'",
            )
        self._freezes.assert_not_frozen(dc.dc_id, sku.sku_id)
        available_bucket = dc_available_bucket(dc.dc_id)
        grants = compute_grants(
            draft.requests,
            self._ledger.balance(available_bucket, sku.sku_id),
            weights=self._weights(draft),
            order_multiple_each=multiple,
        )
        lines = tuple(
            AllocationLine(
                store_id=request.store_id,
                tier=request.tier,
                requested_each=request.requested_each,
                allocated_each=granted,
            )
            for request, granted in zip(draft.requests, grants)
        )
        self._ledger.record_all(
            [
                MovementDraft(
                    movement_id=allocation_movement_id(
                        draft.allocation_id, line.store_id
                    ),
                    from_bucket=available_bucket,
                    to_bucket=dc_reserved_bucket(dc.dc_id),
                    sku_id=sku.sku_id,
                    quantity_each=line.allocated_each,
                    occurred_at=self._clock.date_or_clock(draft.occurred_at),
                    cause_ref=CauseRef(
                        op="allocate_fair_share", id=draft.allocation_id
                    ),
                )
                for line in lines
                if line.allocated_each > 0
            ]
        )
        allocation = FairShareAllocation(
            allocation_id=draft.allocation_id,
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            lines=lines,
            expires_at=expires_at,
        )
        self._allocations.add(allocation)
        return allocation

    def release(
        self, allocation_id: str, *, occurred_at: str | None = None
    ) -> AllocationReleaseResult:
        """Return an active allocation's reserved stock to ``DC:<dc>:AVAILABLE``."""
        allocation = self._allocations.get(allocation_id)
        if allocation.status != ALLOCATION_STATUS_ACTIVE:
            raise DomainError(
                "INVALID_STATE",
                f"Allocation '{allocation.allocation_id}' cannot be released "
                f"from status '{allocation.status}'.",
            )
        booked_at = self._clock.date_or_clock(occurred_at)
        cause_ref = CauseRef(op="release_allocation", id=allocation.allocation_id)
        self._ledger.record_all(
            [
                MovementDraft(
                    movement_id=allocation_release_movement_id(
                        allocation.allocation_id, line.store_id
                    ),
                    from_bucket=dc_reserved_bucket(allocation.dc_id),
                    to_bucket=dc_available_bucket(allocation.dc_id),
                    sku_id=allocation.sku_id,
                    quantity_each=line.allocated_each,
                    occurred_at=booked_at,
                    cause_ref=cause_ref,
                )
                for line in allocation.lines
                if line.allocated_each > 0
            ]
        )
        released = allocation.with_released()
        self._allocations.replace(released)
        return AllocationReleaseResult(
            allocation_id=released.allocation_id,
            dc_id=released.dc_id,
            sku_id=released.sku_id,
            released_each=released.total_allocated_each,
            status=released.status,
        )
