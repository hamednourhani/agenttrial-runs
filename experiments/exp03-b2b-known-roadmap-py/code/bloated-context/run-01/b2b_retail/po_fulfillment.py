"""Stock and credit effects of replenishment purchase orders.

Owns the two fulfilment strategies used by ``submit_po``: all-or-nothing
reservation and deterministic splitting into an immediate reservation child PO
plus a backorder child PO. Every strategy validates credit and availability
before the first mutation so a rejection leaves zero side effects behind.
"""

from __future__ import annotations

from typing import Any, Callable

from b2b_retail.credit import CreditTerms, charge_credit, require_headroom
from b2b_retail.ledger import BucketStock, Transfer, dc_available_bucket, dc_reserved_bucket
from b2b_retail.outbox import PO_RESERVED, record_po_event
from b2b_retail.po import (
    AggregatedLines,
    DraftSpec,
    LineQuantity,
    PoAllocation,
    PoDraft,
    PoInput,
    as_line_quantities,
    build_draft,
    plan_allocation,
)
from b2b_retail.po_reservations import PoReservation
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState


def fulfil_all_or_nothing(state: SystemState, po_input: PoInput, dc_id: str) -> dict[str, Any]:
    """Reserve every requested line at the DC or reject the whole PO.

    Args:
        state (SystemState): Owning system state.
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.

    Returns:
        dict[str, Any]: The stored RESERVED PO dictionary.

    Raises:
        DomainError: If credit or available stock is insufficient.
    """
    require_headroom(
        state,
        po_input.store_id,
        _credit_terms(po_input, as_line_quantities(po_input.lines)),
    )
    _require_availability(state, dc_id, po_input.lines)
    return _reserve_single(state, po_input, dc_id, as_line_quantities(po_input.lines))


def fulfil_with_split(state: SystemState, po_input: PoInput, dc_id: str) -> dict[str, Any]:
    """Reserve what is available and backorder the remainder of the PO.

    The full requested cost of every touched supplier is checked before any
    bucket is charged, while only the immediately reserved portion is charged.

    Args:
        state (SystemState): Owning system state.
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.

    Returns:
        dict[str, Any]: The stored root PO dictionary (RESERVED, BACKORDERED,
        or SPLIT).

    Raises:
        DomainError: If the full-order credit check or id uniqueness fails.
    """
    require_headroom(
        state,
        po_input.store_id,
        _credit_terms(po_input, as_line_quantities(po_input.lines)),
    )
    allocation = plan_allocation(
        po_input.lines,
        _availability(state, dc_id),
        state.get_order_multiple,
    )
    if allocation.backorder_each() == 0:
        return _reserve_single(state, po_input, dc_id, as_line_quantities(po_input.lines))
    if allocation.immediate_each() == 0:
        return _backorder_single(state, po_input, dc_id)
    return _record_split(state, po_input, dc_id, allocation).to_dict()


def _credit_terms(
    po_input: PoInput,
    lines: tuple[LineQuantity, ...],
) -> tuple[CreditTerms, ...]:
    """Build the per-line credit terms of a set of PO lines.

    Args:
        po_input (PoInput): Validated PO request fields carrying the unit price
            and the charged supplier of every SKU.
        lines (tuple[LineQuantity, ...]): Priced lines of the PO.

    Returns:
        tuple[CreditTerms, ...]: Credit terms in line order.

    Raises:
        KeyError: If a line carries a SKU without a charged supplier.
    """
    suppliers = dict(po_input.suppliers)
    return tuple(
        CreditTerms(
            supplier_id=suppliers[line.sku_id],
            sku_id=line.sku_id,
            quantity_each=line.quantity_each,
            unit_price=po_input.unit_price,
        )
        for line in lines
    )


def reject_existing_ids(state: SystemState, po_ids: tuple[str, ...]) -> None:
    """Reject PO identifiers that are already stored.

    Args:
        state (SystemState): Owning system state.
        po_ids (tuple[str, ...]): Identifiers required to be unused.

    Returns:
        None.

    Raises:
        DomainError: If any identifier already exists.
    """
    for po_id in po_ids:
        if state.get_po(po_id) is not None:
            raise DomainError("DUPLICATE_ID", f"po already exists: {po_id}")


def _availability(state: SystemState, dc_id: str) -> Callable[[str], int]:
    """Build a per-SKU available stock lookup for a distribution center.

    Args:
        state (SystemState): Owning system state.
        dc_id (str): Distribution center identifier.

    Returns:
        Callable[[str], int]: Function returning available EACH for a SKU.

    Raises:
        None.
    """
    bucket = dc_available_bucket(dc_id)
    return lambda sku_id: state.ledger.balance(bucket, sku_id)


def _reserve_single(
    state: SystemState,
    po_input: PoInput,
    dc_id: str,
    lines: tuple[LineQuantity, ...],
) -> dict[str, Any]:
    """Store a fully RESERVED single PO paying for every line.

    Args:
        state (SystemState): Owning system state.
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.
        lines (tuple[LineQuantity, ...]): Lines to reserve in full.

    Returns:
        dict[str, Any]: The stored RESERVED PO dictionary.

    Raises:
        None.
    """
    total_cost = sum(line.quantity_each for line in lines) * po_input.unit_price
    spec = DraftSpec(
        status="RESERVED",
        lines=lines,
        total_cost=total_cost,
        expires_at=po_input.expires_at,
    )
    return _store_reserved(state, build_draft(po_input, dc_id, spec), po_input)


def _backorder_single(state: SystemState, po_input: PoInput, dc_id: str) -> dict[str, Any]:
    """Store a single BACKORDERED PO with no stock or credit movement.

    Args:
        state (SystemState): Owning system state.
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.

    Returns:
        dict[str, Any]: The stored BACKORDERED PO dictionary.

    Raises:
        None.
    """
    spec = DraftSpec(
        status="BACKORDERED",
        lines=as_line_quantities(po_input.lines),
        total_cost=0,
    )
    return _store_backorder(state, build_draft(po_input, dc_id, spec), po_input.unit_price)


def _record_split(
    state: SystemState,
    po_input: PoInput,
    dc_id: str,
    allocation: PoAllocation,
) -> PoDraft:
    """Store an immediate child PO, a backorder child PO, and the SPLIT root.

    Args:
        state (SystemState): Owning system state.
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.
        allocation (PoAllocation): Immediate and backorder line split.

    Returns:
        PoDraft: The stored SPLIT root PO draft.

    Raises:
        DomainError: If a child PO identifier already exists.
    """
    child_ids = (f"{po_input.po_id}-A", f"{po_input.po_id}-B")
    reject_existing_ids(state, child_ids)
    immediate_cost = allocation.immediate_each() * po_input.unit_price
    backorder_cost = allocation.backorder_each() * po_input.unit_price
    _store_reserved(
        state,
        _child_draft(po_input, dc_id, allocation, immediate_cost, child_ids[0]),
        po_input,
    )
    _store_backorder(
        state,
        _backorder_draft(po_input, dc_id, allocation, backorder_cost, child_ids[1]),
        po_input.unit_price,
    )
    root = build_draft(
        po_input,
        dc_id,
        DraftSpec(
            status="SPLIT",
            lines=as_line_quantities(po_input.lines),
            total_cost=immediate_cost,
            children=child_ids,
        ),
    )
    state.save_po(root.to_dict(), po_input.unit_price)
    return root


def _child_draft(
    po_input: PoInput,
    dc_id: str,
    allocation: PoAllocation,
    immediate_cost: int,
    child_id: str,
) -> PoDraft:
    """Build the RESERVED child draft holding the immediate lines.

    Args:
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.
        allocation (PoAllocation): Immediate and backorder line split.
        immediate_cost (int): Integral cost of the immediate lines.
        child_id (str): Purchase order identifier of the child.

    Returns:
        PoDraft: RESERVED child draft.

    Raises:
        None.
    """
    spec = DraftSpec(
        status="RESERVED",
        lines=allocation.immediate,
        total_cost=immediate_cost,
        po_id=child_id,
        expires_at=po_input.expires_at,
    )
    return build_draft(po_input, dc_id, spec)


def _backorder_draft(
    po_input: PoInput,
    dc_id: str,
    allocation: PoAllocation,
    backorder_cost: int,
    child_id: str,
) -> PoDraft:
    """Build the BACKORDERED child draft holding the shortfall lines.

    Args:
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.
        allocation (PoAllocation): Immediate and backorder line split.
        backorder_cost (int): Integral cost of the backordered lines.
        child_id (str): Purchase order identifier of the child.

    Returns:
        PoDraft: BACKORDERED child draft.

    Raises:
        None.
    """
    spec = DraftSpec(
        status="BACKORDERED",
        lines=allocation.backorder,
        total_cost=backorder_cost,
        po_id=child_id,
    )
    return build_draft(po_input, dc_id, spec)


def _store_reserved(state: SystemState, draft: PoDraft, po_input: PoInput) -> dict[str, Any]:
    """Reserve the draft lines, persist the PO, and charge its credit buckets.

    Args:
        state (SystemState): Owning system state.
        draft (PoDraft): RESERVED PO draft to persist.
        po_input (PoInput): Validated PO request fields holding the unit price
            and the charged supplier of every SKU.

    Returns:
        dict[str, Any]: The stored PO dictionary.

    Raises:
        None.
    """
    _reserve_stock(state, draft)
    stored = draft.to_dict()
    state.save_po(stored, po_input.unit_price)
    state.reservations.save(PoReservation(po_id=draft.po_id, expires_at=draft.expires_at))
    charge_credit(state, draft.po_id, draft.store_id, _credit_terms(po_input, draft.lines))
    record_po_event(state, PO_RESERVED, stored)
    return stored


def _store_backorder(state: SystemState, draft: PoDraft, unit_price: int) -> dict[str, Any]:
    """Persist a BACKORDERED PO without ledger or credit side effects.

    Args:
        state (SystemState): Owning system state.
        draft (PoDraft): BACKORDERED PO draft to persist.
        unit_price (int): Integral unit price of the PO lines.

    Returns:
        dict[str, Any]: The stored PO dictionary.

    Raises:
        None.
    """
    state.save_po(draft.to_dict(), unit_price)
    return draft.to_dict()


def _require_availability(state: SystemState, dc_id: str, lines: AggregatedLines) -> None:
    """Ensure the DC holds enough available stock for every aggregated line.

    Args:
        state (SystemState): Owning system state.
        dc_id (str): Distribution center identifier.
        lines (AggregatedLines): Aggregated SKU quantities in EACH.

    Returns:
        None.

    Raises:
        DomainError: If any aggregated SKU lacks available stock.
    """
    bucket = dc_available_bucket(dc_id)
    for sku_id, quantity_each in lines:
        state.ledger.require_balance(BucketStock(bucket, sku_id), quantity_each)


def _reserve_stock(state: SystemState, draft: PoDraft) -> None:
    """Move DC available stock into the reserved bucket for a PO draft.

    Args:
        state (SystemState): Owning system state.
        draft (PoDraft): PO draft whose lines were already validated.

    Returns:
        None.

    Raises:
        None.
    """
    available = dc_available_bucket(draft.dc_id)
    reserved = dc_reserved_bucket(draft.dc_id)
    for line in draft.lines:
        state.ledger.post_transfer(
            Transfer(
                base_id=f"PO:{draft.po_id}:{line.sku_id}",
                from_bucket=available,
                to_bucket=reserved,
                sku_id=line.sku_id,
                quantity_each=line.quantity_each,
            )
        )
