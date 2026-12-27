"""Deterministic tier-weighted fair-share rationing of scarce stock.

Pure policy module: given per-store integral needs, tier weights, and the
available pool it produces whole-EACH grants without touching any state, so
the allocation rules live in exactly one place.

Module Attributes:
    TIER_WEIGHTS (dict[str, int]): Store tier name to integral weight.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

TIER_WEIGHTS: dict[str, int] = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}


@dataclass(frozen=True)
class AllocationRequest:
    """Immutable request of one store competing for rationed stock."""

    store_id: str
    tier: str
    requested_each: int


@dataclass(frozen=True)
class AllocationGrant:
    """Immutable whole-EACH grant awarded to one competing store."""

    store_id: str
    tier: str
    requested_each: int
    allocated_each: int

    def to_dict(self) -> dict[str, Any]:
        """Render the grant as the public allocation dictionary shape.

        Args:
            None.

        Returns:
            dict[str, Any]: Public allocation entry in API field order.

        Raises:
            None.
        """
        return {
            "store_id": self.store_id,
            "tier": self.tier,
            "requested_each": self.requested_each,
            "allocated_each": self.allocated_each,
        }


def tier_weight(tier: str) -> int:
    """Resolve the integral fair-share weight of a store tier.

    Args:
        tier (str): Store tier name, one of FLAGSHIP, STANDARD, OUTLET.

    Returns:
        int: Weight used by the rationing rounds.

    Raises:
        KeyError: If the tier has no configured weight.
    """
    return TIER_WEIGHTS[tier]


def allocate(
    pool: int,
    requests: tuple[AllocationRequest, ...],
) -> tuple[AllocationGrant, ...]:
    """Ration a stock pool across competing stores in input order.

    Every store receives its full request when the pool covers the total
    requested quantity; otherwise whole EACH units are handed out by weighted
    rounds and any leftover single unit by store priority.

    Args:
        pool (int): Available pool expressed in EACH (negative treated as 0).
        requests (tuple[AllocationRequest, ...]): Competing store requests.

    Returns:
        tuple[AllocationGrant, ...]: Grants preserving the input order.

    Raises:
        None.
    """
    available = max(0, pool)
    if sum(request.requested_each for request in requests) <= available:
        return tuple(_full_grant(request) for request in requests)
    needs = {request.store_id: request.requested_each for request in requests}
    weights = {request.store_id: tier_weight(request.tier) for request in requests}
    granted = _ration_rounds(available, needs, weights)
    return tuple(_grant(request, granted[request.store_id]) for request in requests)


def _full_grant(request: AllocationRequest) -> AllocationGrant:
    """Grant a store its complete request.

    Args:
        request (AllocationRequest): Store request to grant in full.

    Returns:
        AllocationGrant: Grant whose allocated quantity equals the request.

    Raises:
        None.
    """
    return AllocationGrant(
        store_id=request.store_id,
        tier=request.tier,
        requested_each=request.requested_each,
        allocated_each=request.requested_each,
    )


def _grant(request: AllocationRequest, allocated_each: int) -> AllocationGrant:
    """Build the grant of a store from its input request.

    Args:
        request (AllocationRequest): Original store request.
        allocated_each (int): Whole EACH units awarded to that store.

    Returns:
        AllocationGrant: Immutable grant for the store.

    Raises:
        None.
    """
    return AllocationGrant(
        store_id=request.store_id,
        tier=request.tier,
        requested_each=request.requested_each,
        allocated_each=allocated_each,
    )


def _ration_rounds(
    pool: int,
    needs: dict[str, int],
    weights: dict[str, int],
) -> dict[str, int]:
    """Run weighted rounds, then hand out leftover single units by priority.

    Args:
        pool (int): Pool available for rationing.
        needs (dict[str, int]): Remaining need per store; consumed in place.
        weights (dict[str, int]): Tier weight per store.

    Returns:
        dict[str, int]: Whole EACH units granted per store.

    Raises:
        None.
    """
    granted = {store_id: 0 for store_id in needs}
    remaining_pool = pool
    while remaining_pool > 0:
        shares = _round_shares(remaining_pool, needs, weights)
        if not shares:
            _apply_leftover(remaining_pool, needs, weights, granted)
            break
        for store_id, share in shares.items():
            granted[store_id] += share
            needs[store_id] -= share
            remaining_pool -= share
    return granted


def _round_shares(
    pool: int,
    needs: dict[str, int],
    weights: dict[str, int],
) -> dict[str, int]:
    """Compute one weighted round of whole-EACH shares for unmet need.

    Each unsatisfied store is offered ``(pool * weight) // active_weight_sum``
    capped at its own remaining need; zero shares mean the round is spent.

    Args:
        pool (int): Pool left at the start of the round.
        needs (dict[str, int]): Remaining need per store.
        weights (dict[str, int]): Tier weight per store.

    Returns:
        dict[str, int]: Positive shares of this round keyed by store id.

    Raises:
        None.
    """
    active = [store_id for store_id, need in needs.items() if need > 0]
    if not active:
        return {}
    active_weight_sum = sum(weights[store_id] for store_id in active)
    shares: dict[str, int] = {}
    for store_id in active:
        share = min((pool * weights[store_id]) // active_weight_sum, needs[store_id])
        if share > 0:
            shares[store_id] = share
    return shares


def _apply_leftover(
    pool: int,
    needs: dict[str, int],
    weights: dict[str, int],
    granted: dict[str, int],
) -> None:
    """Distribute leftover single EACH units by priority order.

    Units are handed out one at a time walking the unsatisfied stores ordered
    by descending tier weight then ascending store id, wrapping around until
    the pool is exhausted or every request is filled.

    Args:
        pool (int): Leftover pool to distribute.
        needs (dict[str, int]): Remaining need per store; consumed in place.
        weights (dict[str, int]): Tier weight per store.
        granted (dict[str, int]): Grants accumulated so far; updated in place.

    Returns:
        None.

    Raises:
        None.
    """
    order = sorted(
        (store_id for store_id, need in needs.items() if need > 0),
        key=lambda store_id: (-weights[store_id], store_id),
    )
    remaining = pool
    while remaining > 0:
        handed_out = 0
        for store_id in order:
            if remaining == 0:
                break
            if needs[store_id] <= 0:
                continue
            granted[store_id] += 1
            needs[store_id] -= 1
            remaining -= 1
            handed_out += 1
        if handed_out == 0:
            break
