"""Cross-dock receipt: fulfil a backordered store PO straight from a delivery.

The received units land in ``DC:<dc>:INBOUND_DOCK`` and move on to
``DC:<dc>:OUTBOUND_STAGING`` without ever touching ``DC:<dc>:AVAILABLE``. Every
rule runs before the first mutation, so a rejection leaves zero ledger, credit,
supplier PO, or purchase order changes behind.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.cross_dock import (
    STAGED_STATUS,
    CrossDockTarget,
    reduced_lines,
    require_backordered_po,
    require_quantity_within_backorder,
    require_single_matching_line,
    staged_child_draft,
    staged_po_id_for,
)
from b2b_retail.credit import CreditTerms, charge_credit, require_headroom
from b2b_retail.ledger import (
    EXTERNAL_VENDOR,
    Transfer,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from b2b_retail.lookups import (
    require_entity,
    require_po,
    require_supplier_po,
    require_unfrozen_position,
)
from b2b_retail.outbox import EventDraft, PO_STAGED
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.supplier_po import plan_receipt, require_receivable
from b2b_retail.uom import to_each
from b2b_retail.validation import require_non_empty_str
from b2b_retail.vendor_packs import resolve_pack


@dataclass(frozen=True)
class CrossDockPlan:
    """Validated cross-dock receipt ready to be applied atomically.

    ``supplier_id`` is the supplier of the received supplier PO, so the staged
    credit is charged to the matching ``(store_id, supplier_id)`` bucket.
    """

    grn_id: str
    spo_id: str
    spo_status: str
    spo_received_each: int
    supplier_id: str
    target: CrossDockTarget
    quantity_each: int
    staged_po_id: str

    def terms(self) -> tuple[CreditTerms, ...]:
        """Build the credit terms charged for the staged units.

        Args:
            None.

        Returns:
            tuple[CreditTerms, ...]: Single-line credit terms bound to the
            supplier PO supplier bucket.

        Raises:
            None.
        """
        return (
            CreditTerms(
                supplier_id=self.supplier_id,
                sku_id=self.target.sku_id,
                quantity_each=self.quantity_each,
                unit_price=self.target.unit_price,
            ),
        )

    def remaining_each(self) -> int:
        """Compute the backordered quantity left on the target PO.

        Args:
            None.

        Returns:
            int: Integral quantity still owed to the store.

        Raises:
            None.
        """
        return self.target.remaining_each(self.quantity_each)

    def is_full(self) -> bool:
        """Report whether the cross-dock fulfils the whole backordered line.

        Args:
            None.

        Returns:
            bool: ``True`` when nothing remains backordered.

        Raises:
            None.
        """
        return self.remaining_each() == 0


def receive_cross_dock(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Cross-dock a supplier delivery directly onto a staged store PO.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with grn_id, spo_id, quantity, unit,
            and target_po_id.

    Returns:
        dict[str, Any]: Cross-dock summary including the staged PO identifier.

    Raises:
        DomainError: If any identifier, status, quantity, freeze, or credit rule
            fails.
    """
    plan = _parse_plan(state, request)
    _apply(state, plan)
    return _payload(plan)


def _parse_plan(state: SystemState, request: dict[str, Any]) -> CrossDockPlan:
    """Validate every cross-dock rule before any state is mutated.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw receive_cross_dock request.

    Returns:
        CrossDockPlan: Validated receipt facts ready to apply.

    Raises:
        DomainError: If any rule fails.
    """
    grn_id = _require_new_grn(state, request)
    spo = require_supplier_po(state, request)
    require_receivable(spo)
    target = _parse_target(state, request, spo)
    quantity_each = _parse_quantity(state, spo, request)
    receipt = plan_receipt(spo, quantity_each)
    require_quantity_within_backorder(quantity_each, target)
    require_unfrozen_position(state, target.dc_id, target.sku_id)
    plan = CrossDockPlan(
        grn_id=grn_id,
        spo_id=spo["spo_id"],
        spo_status=receipt.status,
        spo_received_each=receipt.total_received_each,
        supplier_id=spo["supplier_id"],
        target=target,
        quantity_each=quantity_each,
        staged_po_id=staged_po_id_for(
            target, quantity_each, (po["po_id"] for po in state.list_pos())
        ),
    )
    require_headroom(state, target.store_id, plan.terms())
    return plan


def _require_new_grn(state: SystemState, request: dict[str, Any]) -> str:
    """Validate an unused goods-received note identifier.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw receive_cross_dock request.

    Returns:
        str: Validated, unused GRN identifier.

    Raises:
        DomainError: If the identifier is invalid or already used.
    """
    grn_id = require_non_empty_str(request.get("grn_id"), "grn_id")
    if state.grn_exists(grn_id):
        raise DomainError("DUPLICATE_ID", f"grn already exists: {grn_id}")
    return grn_id


def _parse_target(
    state: SystemState,
    request: dict[str, Any],
    spo: dict[str, Any],
) -> CrossDockTarget:
    """Validate the backordered target PO of a cross-dock receipt.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw receive_cross_dock request.
        spo (dict[str, Any]): Supplier PO being received.

    Returns:
        CrossDockTarget: Matched target PO facts.

    Raises:
        DomainError: If the PO is unknown, not BACKORDERED, or holds no unique
            line for the supplier PO position.
    """
    target_po_id = require_non_empty_str(request.get("target_po_id"), "target_po_id")
    po = require_po(state, target_po_id)
    require_backordered_po(po)
    line_each = require_single_matching_line(po, spo["dc_id"], spo["sku_id"])
    return CrossDockTarget(
        target_po_id=target_po_id,
        store_id=po["store_id"],
        dc_id=po["dc_id"],
        sku_id=spo["sku_id"],
        line_each=line_each,
        previous_total_cost=po["total_cost"],
        unit_price=state.po_unit_price(target_po_id),
        lines=tuple(po["lines"]),
    )


def _parse_quantity(
    state: SystemState,
    spo: dict[str, Any],
    request: dict[str, Any],
) -> int:
    """Convert the requested quantity into EACH with the supplier PO pack.

    Args:
        state (SystemState): Owning system state.
        spo (dict[str, Any]): Supplier PO being received.
        request (dict[str, Any]): Raw receive_cross_dock request.

    Returns:
        int: Integral quantity in EACH.

    Raises:
        DomainError: If the SKU is unknown, the pack is unresolvable, or the
            quantity/unit fails validation.
    """
    sku = require_entity(state, {"sku_id": spo["sku_id"]}, "sku")
    pack = resolve_pack(state, sku, spo["supplier_id"])
    return to_each(pack, request.get("quantity"), request.get("unit"))


def _apply(state: SystemState, plan: CrossDockPlan) -> None:
    """Apply every cross-dock effect after all rules passed.

    Args:
        state (SystemState): Owning system state.
        plan (CrossDockPlan): Validated receipt facts.

    Returns:
        None.

    Raises:
        None.
    """
    _post_cross_dock_legs(state, plan)
    state.update_supplier_po(
        plan.spo_id,
        {"received_each": plan.spo_received_each, "status": plan.spo_status},
    )
    state.save_grn(
        plan.grn_id,
        {
            "grn_id": plan.grn_id,
            "spo_id": plan.spo_id,
            "quantity_each": plan.quantity_each,
            "status": plan.spo_status,
            "target_po_id": plan.target.target_po_id,
        },
    )
    charge_credit(state, plan.staged_po_id, plan.target.store_id, plan.terms())
    _stage_target_po(state, plan)
    _record_event(state, plan)


def _record_event(state: SystemState, plan: CrossDockPlan) -> None:
    """Append the PO_STAGED outbox event of a cross-dock receipt.

    Args:
        state (SystemState): Owning system state.
        plan (CrossDockPlan): Validated receipt facts that were applied.

    Returns:
        None.

    Raises:
        None.
    """
    state.outbox.append(
        EventDraft(
            event_type=PO_STAGED,
            entity_id=plan.staged_po_id,
            store_id=plan.target.store_id,
            dc_id=plan.target.dc_id,
            sku_id=plan.target.sku_id,
            quantity_each=plan.quantity_each,
            amount=plan.target.staged_cost(plan.quantity_each),
        )
    )


def _post_cross_dock_legs(state: SystemState, plan: CrossDockPlan) -> None:
    """Post the inbound dock and outbound staging movements.

    Args:
        state (SystemState): Owning system state.
        plan (CrossDockPlan): Validated receipt facts.

    Returns:
        None.

    Raises:
        None.
    """
    dock = dc_inbound_dock_bucket(plan.target.dc_id)
    staging = dc_outbound_staging_bucket(plan.target.dc_id)
    for leg, from_bucket, to_bucket in (
        ("DOCK", EXTERNAL_VENDOR, dock),
        ("STAGE", dock, staging),
    ):
        state.ledger.post_transfer(
            Transfer(
                base_id=f"XDOCK:{plan.grn_id}:{leg}",
                from_bucket=from_bucket,
                to_bucket=to_bucket,
                sku_id=plan.target.sku_id,
                quantity_each=plan.quantity_each,
            )
        )


def _stage_target_po(state: SystemState, plan: CrossDockPlan) -> None:
    """Stage the cross-docked quantity and update the target PO.

    Args:
        state (SystemState): Owning system state.
        plan (CrossDockPlan): Validated receipt facts.

    Returns:
        None.

    Raises:
        None.
    """
    target_po_id = plan.target.target_po_id
    if plan.is_full():
        state.set_po_status(target_po_id, STAGED_STATUS)
        return
    state.save_po(
        staged_child_draft(plan.target, plan.quantity_each, plan.staged_po_id).to_dict(),
        plan.target.unit_price,
    )
    state.update_po(
        target_po_id,
        {
            "lines": reduced_lines(plan.target.lines, plan.target.sku_id, plan.quantity_each),
            "total_cost": plan.target.remaining_total_cost(plan.quantity_each),
        },
    )


def _payload(plan: CrossDockPlan) -> dict[str, Any]:
    """Render the public success payload of a cross-dock receipt.

    Args:
        plan (CrossDockPlan): Validated receipt facts.

    Returns:
        dict[str, Any]: Cross-dock summary in API field order.

    Raises:
        None.
    """
    return {
        "grn_id": plan.grn_id,
        "spo_id": plan.spo_id,
        "dc_id": plan.target.dc_id,
        "sku_id": plan.target.sku_id,
        "target_po_id": plan.target.target_po_id,
        "staged_po_id": plan.staged_po_id,
        "staged_each": plan.quantity_each,
        "remaining_backorder_each": plan.remaining_each(),
        "spo_status": plan.spo_status,
    }
