"""First-Expired-First-Out reservation of lot-tracked DC stock for store POs.

The whole request (identifiers, freeze guard, credit, eligible lot coverage) is
validated before the first mutation, so a rejection leaves zero ledger, lot,
credit, or PO changes behind. Reserve-then-store ordering keeps the stored PO
in ``RESERVED`` status so ``get_po`` and ``ingest_wms_dispatch`` work on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.clock import resolve_as_of_date, resolve_ttl_expiry
from b2b_retail.credit import (
    CreditTerms,
    charge_credit,
    require_headroom,
    resolve_supplier_id,
)
from b2b_retail.ledger import Transfer, dc_available_bucket, dc_reserved_bucket
from b2b_retail.lookups import require_entity, require_unfrozen_position
from b2b_retail.lots import LotAllocation, LotTarget, eligible_lots, plan_fefo
from b2b_retail.ops.lot_ops import require_position
from b2b_retail.ordering import require_order_multiple
from b2b_retail.outbox import EventDraft, PO_RESERVED
from b2b_retail.po import DraftSpec, LineQuantity, PoDraft, PoInput, build_draft
from b2b_retail.po_fulfillment import reject_existing_ids
from b2b_retail.po_reservations import PoReservation
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.uom import to_each
from b2b_retail.validation import require_int, require_non_empty_str


@dataclass(frozen=True)
class FefoPlan:
    """Validated FEFO reservation inputs ready to be applied."""

    po_id: str
    store: dict[str, Any]
    target: LotTarget
    quantity_each: int
    unit_price: int
    supplier_id: str
    as_of_date: str
    expires_at: str | None = None

    def total_cost(self) -> int:
        """Compute the integral cost of the reserved quantity.

        Args:
            None.

        Returns:
            int: ``quantity_each * unit_price``.

        Raises:
            None.
        """
        return self.quantity_each * self.unit_price

    def terms(self) -> tuple[CreditTerms, ...]:
        """Build the credit terms charged for the reserved line.

        Args:
            None.

        Returns:
            tuple[CreditTerms, ...]: Single-line credit terms bound to the SKU
            default supplier bucket.

        Raises:
            None.
        """
        return (
            CreditTerms(
                supplier_id=self.supplier_id,
                sku_id=self.target.sku_id,
                quantity_each=self.quantity_each,
                unit_price=self.unit_price,
            ),
        )

    def po_input(self) -> PoInput:
        """Build the PO input used for the stored draft.

        Args:
            None.

        Returns:
            PoInput: Single-line PO input bound to the store and DC.

        Raises:
            None.
        """
        return PoInput(
            po_id=self.po_id,
            store_id=self.store["store_id"],
            unit_price=self.unit_price,
            lines=((self.target.sku_id, self.quantity_each),),
            dc_id=self.target.dc_id,
            allow_split=False,
            suppliers=((self.target.sku_id, self.supplier_id),),
        )


def reserve_fefo_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Reserve a store PO exclusively from eligible lots, earliest expiry first.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with po_id, store, DC, SKU, quantity,
            unit, unit_price, and the optional as_of_date and ttl_days.

    Returns:
        dict[str, Any]: The reserved PO summary including lot allocations.

    Raises:
        DomainError: If validation, freeze, credit, or lot coverage fails.
    """
    plan = _parse_plan(state, request)
    po_input = plan.po_input()
    require_headroom(state, plan.store["store_id"], plan.terms())
    allocations = _plan_allocations(state, plan)
    _apply_allocations(state, plan, allocations)
    state.save_po(_draft(po_input, plan).to_dict(), plan.unit_price)
    state.reservations.save(
        PoReservation(
            po_id=plan.po_id,
            expires_at=plan.expires_at,
            lot_allocations=allocations,
        )
    )
    charge_credit(state, plan.po_id, plan.store["store_id"], plan.terms())
    _record_event(state, plan)
    return _payload(plan, allocations)


def _record_event(state: SystemState, plan: FefoPlan) -> None:
    """Append the PO_RESERVED outbox event of a FEFO reservation.

    Args:
        state (SystemState): Owning system state.
        plan (FefoPlan): Validated reservation inputs that were applied.

    Returns:
        None.

    Raises:
        None.
    """
    state.outbox.append(
        EventDraft(
            event_type=PO_RESERVED,
            entity_id=plan.po_id,
            store_id=plan.store["store_id"],
            dc_id=plan.target.dc_id,
            sku_id=plan.target.sku_id,
            quantity_each=plan.quantity_each,
            amount=plan.total_cost(),
        )
    )


def _parse_plan(state: SystemState, request: dict[str, Any]) -> FefoPlan:
    """Validate every request field into an immutable FEFO plan.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw reserve_fefo_po request.

    Returns:
        FefoPlan: Validated reservation inputs.

    Raises:
        DomainError: If a field is invalid, the po_id repeats, the position is
            frozen, or the quantity violates the SKU order multiple.
    """
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    reject_existing_ids(state, (po_id,))
    store = require_entity(state, request, "store")
    target, sku = require_position(state, request)
    require_unfrozen_position(state, target.dc_id, target.sku_id)
    quantity_each = to_each(sku, request.get("quantity"), request.get("unit"))
    require_order_multiple(state, target.sku_id, quantity_each)
    unit_price = require_int(request.get("unit_price"), "unit_price", 0)
    as_of_date = resolve_as_of_date(state.clock, request, True)
    return FefoPlan(
        po_id=po_id,
        store=store,
        target=target,
        quantity_each=quantity_each,
        unit_price=unit_price,
        supplier_id=resolve_supplier_id(sku, None),
        as_of_date=as_of_date,
        expires_at=resolve_ttl_expiry(state.clock, request),
    )


def _plan_allocations(state: SystemState, plan: FefoPlan) -> tuple[LotAllocation, ...]:
    """Plan the FEFO consumption across eligible lots of the position.

    Args:
        state (SystemState): Owning system state.
        plan (FefoPlan): Validated reservation inputs.

    Returns:
        tuple[LotAllocation, ...]: Earliest-expiry-first lot allocations.

    Raises:
        DomainError: If eligible lot stock cannot cover the reserved quantity.
    """
    views = state.lots.views_at(plan.target.dc_id, plan.target.sku_id)
    allocations = plan_fefo(eligible_lots(views, plan.as_of_date), plan.quantity_each)
    if allocations is None:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"Eligible lot stock at {plan.target.dc_id} cannot cover {plan.quantity_each} each.",
        )
    return allocations


def _apply_allocations(
    state: SystemState,
    plan: FefoPlan,
    allocations: tuple[LotAllocation, ...],
) -> None:
    """Consume each allocated lot and post its available-to-reserved movement.

    Args:
        state (SystemState): Owning system state.
        plan (FefoPlan): Validated reservation inputs.
        allocations (tuple[LotAllocation, ...]): Planned lot consumptions.

    Returns:
        None.

    Raises:
        None.
    """
    available = dc_available_bucket(plan.target.dc_id)
    reserved = dc_reserved_bucket(plan.target.dc_id)
    for allocation in allocations:
        state.lots.reserve(allocation.lot_id, allocation.quantity_each)
        state.ledger.post_transfer(
            Transfer(
                base_id=f"FEFO:{plan.po_id}:{allocation.lot_id}",
                from_bucket=available,
                to_bucket=reserved,
                sku_id=plan.target.sku_id,
                quantity_each=allocation.quantity_each,
            )
        )


def _draft(po_input: PoInput, plan: FefoPlan) -> PoDraft:
    """Build the RESERVED PO draft stored for a FEFO reservation.

    Args:
        po_input (PoInput): Validated PO request fields.
        plan (FefoPlan): Validated reservation inputs.

    Returns:
        PoDraft: RESERVED PO draft carrying the single reserved line.

    Raises:
        None.
    """
    spec = DraftSpec(
        status="RESERVED",
        lines=(LineQuantity(plan.target.sku_id, plan.quantity_each),),
        total_cost=plan.total_cost(),
    )
    return build_draft(po_input, plan.target.dc_id, spec)


def _payload(plan: FefoPlan, allocations: tuple[LotAllocation, ...]) -> dict[str, Any]:
    """Render the public success payload of a FEFO reservation.

    Args:
        plan (FefoPlan): Validated reservation inputs.
        allocations (tuple[LotAllocation, ...]): Applied lot consumptions.

    Returns:
        dict[str, Any]: Reserved PO summary with lot allocation entries.

    Raises:
        None.
    """
    return {
        "po_id": plan.po_id,
        "store_id": plan.store["store_id"],
        "dc_id": plan.target.dc_id,
        "sku_id": plan.target.sku_id,
        "status": "RESERVED",
        "total_cost": plan.total_cost(),
        "quantity_each": plan.quantity_each,
        "lot_allocations": [allocation.to_dict() for allocation in allocations],
    }
