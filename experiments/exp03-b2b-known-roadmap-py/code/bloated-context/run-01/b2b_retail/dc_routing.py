"""Distribution center eligibility and selection policy.

Implements the affinity ordered DC selection rules used by ``submit_po`` when
no explicit ``dc_id`` is supplied: frozen pairs block a DC and available stock
decides full versus partial coverage.
"""

from __future__ import annotations

from b2b_retail.ledger import dc_available_bucket
from b2b_retail.ordering import immediate_each
from b2b_retail.po import AggregatedLines, requested_each
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState


def priority_dcs(state: SystemState, store_id: str) -> list[str]:
    """Return the priority ordered DC identifiers configured for a store.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store identifier whose affinity list is read.

    Returns:
        list[str]: Priority ordered distribution center identifiers.

    Raises:
        DomainError: If the store has no DC affinity configured.
    """
    priority = state.get_dc_affinity(store_id)
    if priority is None:
        raise DomainError(
            "AFFINITY_NOT_CONFIGURED",
            f"Store {store_id} has no DC affinity configured.",
        )
    return priority


def is_blocked(state: SystemState, dc_id: str, lines: AggregatedLines) -> bool:
    """Report whether any PO SKU is frozen at a distribution center.

    Args:
        state (SystemState): Owning system state.
        dc_id (str): Distribution center identifier.
        lines (AggregatedLines): Aggregated requested SKU quantities.

    Returns:
        bool: ``True`` when at least one requested SKU is frozen at the DC.

    Raises:
        None.
    """
    return any(state.is_frozen(dc_id, sku_id) for sku_id, _ in lines)


def fulfillable_each(state: SystemState, dc_id: str, lines: AggregatedLines) -> int:
    """Compute how many requested EACH a distribution center can reserve now.

    Each line's immediately reservable quantity is floored to a whole multiple
    of the SKU order multiple.

    Args:
        state (SystemState): Owning system state.
        dc_id (str): Distribution center identifier.
        lines (AggregatedLines): Aggregated requested SKU quantities.

    Returns:
        int: Sum of floored ``min(available, requested)`` across the lines.

    Raises:
        None.
    """
    bucket = dc_available_bucket(dc_id)
    total = 0
    for sku_id, requested in lines:
        available = state.ledger.balance(bucket, sku_id)
        total += immediate_each(available, requested, state.get_order_multiple(sku_id))
    return total


def select_full_dc(state: SystemState, store_id: str, lines: AggregatedLines) -> str:
    """Pick the first affinity DC that is not frozen and fully covers the PO.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store whose affinity list drives the search.
        lines (AggregatedLines): Aggregated requested SKU quantities.

    Returns:
        str: Selected distribution center identifier.

    Raises:
        DomainError: If no eligible DC can fulfil every aggregated line.
    """
    for dc_id in priority_dcs(state, store_id):
        if is_blocked(state, dc_id, lines):
            continue
        if fulfillable_each(state, dc_id, lines) >= requested_each(lines):
            return dc_id
    raise DomainError("NO_ELIGIBLE_DC", f"No eligible DC can fulfil the PO for {store_id}.")


def select_split_dc(state: SystemState, store_id: str, lines: AggregatedLines) -> str:
    """Pick the non-frozen affinity DC covering the largest requested EACH.

    Ties are broken by the store's ``dc_priority`` order.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store whose affinity list drives the search.
        lines (AggregatedLines): Aggregated requested SKU quantities.

    Returns:
        str: Selected distribution center identifier.

    Raises:
        DomainError: If every affinity DC is frozen for a requested SKU.
    """
    best_dc: str | None = None
    best_each = -1
    for dc_id in priority_dcs(state, store_id):
        if is_blocked(state, dc_id, lines):
            continue
        covered = fulfillable_each(state, dc_id, lines)
        if covered > best_each:
            best_dc, best_each = dc_id, covered
    if best_dc is None:
        raise DomainError("NO_ELIGIBLE_DC", f"No eligible DC is available for {store_id}.")
    return best_dc
