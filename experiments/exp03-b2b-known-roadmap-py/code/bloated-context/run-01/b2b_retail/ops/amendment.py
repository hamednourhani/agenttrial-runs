"""Decrease-only amendment of reserved purchase orders.

An amendment lowers the ordered quantity of existing SKUs only: introduced SKUs
and increases are rejected, omitted SKUs drop to zero, and every rule is
validated before the first ledger movement so a rejection leaves zero side
effects behind.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.credit import charged_supplier, refund_credit
from b2b_retail.ledger import BucketStock, Transfer, dc_available_bucket, dc_reserved_bucket
from b2b_retail.lookups import require_po
from b2b_retail.ordering import require_order_multiple
from b2b_retail.outbox import EventQuantum, PO_AMENDED, record_po_event
from b2b_retail.po import AggregatedLines
from b2b_retail.po_lines import parse_lines
from b2b_retail.reservation_release import RESERVED_STATUS
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str

Line = tuple[str, int]


@dataclass(frozen=True)
class AmendPlan:
    """Validated decrease-only amendment ready to be applied.

    Attributes:
        existing (tuple[Line, ...]): Current PO lines in PO order.
        resulting (tuple[Line, ...]): Lines left by the amendment, emptied SKUs
            dropped.
    """

    existing: tuple[Line, ...]
    resulting: tuple[Line, ...]

    def decreasing(self) -> tuple[Line, ...]:
        """List the reduced SKUs and their deltas.

        Args:
            None.

        Returns:
            tuple[Line, ...]: ``(sku_id, delta_each)`` pairs with positive
            deltas in existing SKU order.

        Raises:
            None.
        """
        remaining = dict(self.resulting)
        deltas = (
            (sku_id, current - remaining.get(sku_id, 0))
            for sku_id, current in self.existing
        )
        return tuple((sku_id, delta) for sku_id, delta in deltas if delta > 0)

    def released_each(self) -> int:
        """Total quantity released by the amendment.

        Args:
            None.

        Returns:
            int: Sum of every decreasing delta in EACH.

        Raises:
            None.
        """
        return sum(delta for _sku_id, delta in self.decreasing())

    def total_each(self) -> int:
        """Total quantity the amended PO still orders.

        Args:
            None.

        Returns:
            int: Sum of the resulting line quantities in EACH.

        Raises:
            None.
        """
        return sum(quantity for _sku_id, quantity in self.resulting)

    def to_lines(self) -> list[dict[str, Any]]:
        """Render the resulting lines as the public PO line dictionaries.

        Args:
            None.

        Returns:
            list[dict[str, Any]]: Line dictionaries in existing SKU order.

        Raises:
            None.
        """
        return [
            {"sku_id": sku_id, "quantity_each": quantity}
            for sku_id, quantity in self.resulting
        ]


def amend_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Reduce the ordered quantities of a reserved, non-FEFO leaf PO.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying ``po_id`` and ``lines``.

    Returns:
        dict[str, Any]: Amendment summary with released stock, refunded credit,
        new total cost, and the resulting lines.

    Raises:
        DomainError: If the PO cannot be amended or the amendment violates a
            decrease-only or order-multiple rule.
    """
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    po = require_po(state, po_id)
    _require_amendable(state, po)
    plan = _plan(state, po, parse_lines(state, request).lines)
    return _apply(state, po, plan)


def _require_amendable(state: SystemState, po: dict[str, Any]) -> None:
    """Reject POs that are not reserved, non-FEFO leaf orders.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the status is not ``RESERVED``, the PO is a split root,
            or the PO reserves FEFO lots.
    """
    if po["status"] != RESERVED_STATUS:
        raise DomainError(
            "INVALID_STATUS",
            f"po {po['po_id']} cannot be amended from status {po['status']}.",
        )
    if po.get("children"):
        raise DomainError("INVALID_STATUS", f"split root po {po['po_id']} cannot be amended.")
    if state.reservations.lot_allocations(po["po_id"]):
        raise DomainError("INVALID_STATUS", f"FEFO po {po['po_id']} cannot be amended.")


def _plan(state: SystemState, po: dict[str, Any], amendments: AggregatedLines) -> AmendPlan:
    """Validate an amendment against the current lines of a PO.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        amendments (AggregatedLines): Aggregated amendment quantities.

    Returns:
        AmendPlan: Validated decrease-only amendment.

    Raises:
        DomainError: If a SKU is introduced, a quantity increases, the amendment
            makes no net reduction, or a resulting quantity violates the SKU
            order multiple.
    """
    existing = tuple((line["sku_id"], line["quantity_each"]) for line in po["lines"])
    _require_decrease_only(amendments, existing, po["po_id"])
    plan = AmendPlan(existing=existing, resulting=_resulting_lines(existing, dict(amendments)))
    _require_net_reduction(plan, po["po_id"])
    for sku_id, quantity_each in plan.resulting:
        require_order_multiple(state, sku_id, quantity_each)
    return plan


def _resulting_lines(
    existing: tuple[Line, ...],
    amendments: dict[str, int],
) -> tuple[Line, ...]:
    """Compute the PO lines left by an amendment, dropping emptied SKUs.

    Every SKU omitted from the amendment drops to zero, so it is released in
    full and left out of the resulting lines.

    Args:
        existing (tuple[Line, ...]): Current PO lines in PO order.
        amendments (dict[str, int]): Amended quantity per SKU; omitted SKUs
            drop to zero.

    Returns:
        tuple[Line, ...]: Resulting ``(sku_id, quantity_each)`` pairs in
        existing SKU order.

    Raises:
        DomainError: If the amendment leaves no quantity at all.
    """
    resulting = tuple(
        (sku_id, amendments.get(sku_id, 0))
        for sku_id, _current in existing
        if amendments.get(sku_id, 0) > 0
    )
    if not resulting:
        raise DomainError("VALIDATION_ERROR", "amendment leaves zero total quantity.")
    return resulting


def _require_decrease_only(
    amendments: AggregatedLines,
    existing: tuple[Line, ...],
    po_id: str,
) -> None:
    """Reject introduced SKUs and increased quantities.

    Args:
        amendments (AggregatedLines): Aggregated amendment quantities.
        existing (tuple[Line, ...]): Current PO lines.
        po_id (str): Purchase order identifier used in error messages.

    Returns:
        None.

    Raises:
        DomainError: If a SKU is introduced or a quantity increases.
    """
    current = dict(existing)
    for sku_id, quantity_each in amendments:
        if sku_id not in current:
            raise DomainError(
                "VALIDATION_ERROR",
                f"SKU {sku_id} is not ordered by po {po_id}.",
            )
        if quantity_each > current[sku_id]:
            raise DomainError(
                "VALIDATION_ERROR",
                f"Amendment increases {sku_id} of po {po_id} from "
                f"{current[sku_id]} to {quantity_each}.",
            )


def _require_net_reduction(plan: AmendPlan, po_id: str) -> None:
    """Reject an amendment that does not reduce the total ordered quantity.

    Args:
        plan (AmendPlan): Candidate amendment lines.
        po_id (str): Purchase order identifier used in the error message.

    Returns:
        None.

    Raises:
        DomainError: If the amendment makes no net reduction.
    """
    existing_total = sum(quantity for _sku_id, quantity in plan.existing)
    if plan.total_each() == existing_total:
        raise DomainError("VALIDATION_ERROR", f"amendment of po {po_id} makes no reduction.")


def _apply(state: SystemState, po: dict[str, Any], plan: AmendPlan) -> dict[str, Any]:
    """Release the reduced stock, refund its cost, and rewrite the PO lines.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        plan (AmendPlan): Validated decrease-only amendment.

    Returns:
        dict[str, Any]: Amendment summary payload.

    Raises:
        DomainError: If the reserved bucket cannot cover a reduction.
    """
    released = _release_decreases(state, po, plan)
    unit_price = state.po_unit_price(po["po_id"])
    refunded = refund_credit(
        state,
        po["store_id"],
        _decrease_costs(state, po["po_id"], plan, unit_price),
        po["po_id"],
    )
    total_cost = plan.total_each() * unit_price
    lines = plan.to_lines()
    state.update_po(po["po_id"], {"lines": lines, "total_cost": total_cost})
    record_po_event(state, PO_AMENDED, po, EventQuantum(released, refunded))
    return {
        "po_id": po["po_id"],
        "status": RESERVED_STATUS,
        "released_each": released,
        "refunded_credit": refunded,
        "total_cost": total_cost,
        "lines": lines,
    }


def _decrease_costs(
    state: SystemState,
    po_id: str,
    plan: AmendPlan,
    unit_price: int,
) -> dict[str, int]:
    """Attribute the released cost of every decreased SKU to its charged bucket.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier being amended.
        plan (AmendPlan): Validated decrease-only amendment.
        unit_price (int): Integral unit price the PO was created with.

    Returns:
        dict[str, int]: ``supplier_id -> released cost`` in existing SKU order.

    Raises:
        DomainError: If a charged supplier cannot be resolved.
    """
    costs: dict[str, int] = {}
    for sku_id, delta in plan.decreasing():
        supplier_id = charged_supplier(state, po_id, sku_id)
        costs[supplier_id] = costs.get(supplier_id, 0) + delta * unit_price
    return costs


def _release_decreases(state: SystemState, po: dict[str, Any], plan: AmendPlan) -> int:
    """Return every reduced quantity from DC reserved to DC available stock.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        plan (AmendPlan): Validated decrease-only amendment.

    Returns:
        int: Integral quantity released in EACH.

    Raises:
        DomainError: If the reserved bucket cannot cover a reduction.
    """
    reserved = dc_reserved_bucket(po["dc_id"])
    available = dc_available_bucket(po["dc_id"])
    deltas = plan.decreasing()
    for sku_id, delta in deltas:
        state.ledger.require_balance(BucketStock(reserved, sku_id), delta)
    for sku_id, delta in deltas:
        state.ledger.post_transfer(
            Transfer(
                base_id=f"AMEND:{po['po_id']}:{sku_id}",
                from_bucket=reserved,
                to_bucket=available,
                sku_id=sku_id,
                quantity_each=delta,
            )
        )
    return plan.released_each()
