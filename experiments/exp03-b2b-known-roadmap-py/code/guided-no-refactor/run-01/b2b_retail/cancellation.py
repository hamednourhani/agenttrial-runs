"""Pre-dispatch PO cancellation (with split-root cascades) and decrease-only amendments."""

from __future__ import annotations

from typing import Any

from .contract import DomainError
from .lots import LotBook
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import PO_AMENDED, PO_CANCELLED, EventOutbox, single_sku_id
from .purchase_orders import (
    INVALID_ARGUMENT,
    INVALID_STATE,
    ROLLUP_ROOT_STATUSES,
    STATUS_BACKORDERED,
    STATUS_CANCELLED,
    STATUS_PARTIALLY_CANCELLED,
    STATUS_RESERVED,
    STATUS_SPLIT,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    parse_requested_lines,
    quantities_by_sku,
    reduce_supplier_quantities,
    totals_by_sku,
)
from .releases import ReleaseOutcome, ReleaseService
from .validation import require_non_empty_text

ORDER_MULTIPLE_VIOLATION = "ORDER_MULTIPLE_VIOLATION"

# Pre-dispatch statuses that may still be cancelled; everything else is rejected.
CANCELLABLE_STATUSES: tuple[str, ...] = (
    STATUS_RESERVED,
    STATUS_STAGED,
    STATUS_BACKORDERED,
    STATUS_SPLIT,
    STATUS_PARTIALLY_CANCELLED,
)


class CancellationService:
    """Owns `cancel_po` and `amend_po`: unwinding held reservations before dispatch."""

    def __init__(
        self,
        master: MasterData,
        orders: PurchaseOrderBook,
        lots: LotBook,
        releases: ReleaseService,
        rules: OrderRules,
        outbox: EventOutbox,
    ) -> None:
        self._master = master
        self._orders = orders
        self._lots = lots
        self._releases = releases
        self._rules = rules
        self._outbox = outbox
        self._amendment_rounds: dict[str, int] = {}

    # --- cancellation ----------------------------------------------------

    def cancel_po(self, request: dict[str, Any]) -> dict[str, Any]:
        po_id = require_non_empty_text(request, "po_id")
        require_non_empty_text(request, "reason")
        order = self._orders.get(po_id)
        self._require_cancellable(order)

        if order.status in ROLLUP_ROOT_STATUSES:
            cancelled = self._cancel_children(order)
        else:
            cancelled = [(order, self._cancel_leaf(order))]

        for cancelled_order, outcome in cancelled:
            self._outbox.append_for_po(
                PO_CANCELLED,
                cancelled_order,
                quantity_each=outcome.released_each,
                amount=outcome.refunded_credit,
            )
        return {
            "po_id": po_id,
            "status": STATUS_CANCELLED,
            "released_each": sum(outcome.released_each for _, outcome in cancelled),
            "refunded_credit": sum(outcome.refunded_credit for _, outcome in cancelled),
        }

    def _cancel_leaf(self, order: PurchaseOrder) -> ReleaseOutcome:
        self._releases.require_releasable(order)
        outcome = self._releases.release_full(
            order, STATUS_CANCELLED, f"CANCEL:{order.po_id}"
        )
        self._orders.rollup_parent_status(order.po_id)
        return outcome

    def _cancel_children(
        self, root: PurchaseOrder
    ) -> list[tuple[PurchaseOrder, ReleaseOutcome]]:
        """Cascade-cancel every live child of a split root, or reject the whole request."""
        targets = [
            child
            for child in self._orders.children_of(root.po_id)
            if child.status != STATUS_CANCELLED
        ]
        for child in targets:
            self._require_cancellable(child)
            self._releases.require_releasable(child)

        # Nothing below can fail: every child effect is pre-validated above.
        cancelled: list[tuple[PurchaseOrder, ReleaseOutcome]] = []
        for child in targets:
            outcome = self._releases.release_full(
                child, STATUS_CANCELLED, f"CANCEL:{child.po_id}"
            )
            cancelled.append((child, outcome))
        self._orders.transition(root.po_id, root.status, STATUS_CANCELLED)
        return cancelled

    @staticmethod
    def _require_cancellable(order: PurchaseOrder) -> None:
        if order.status not in CANCELLABLE_STATUSES:
            raise DomainError(
                INVALID_STATE,
                f"PO '{order.po_id}' is in status '{order.status}' and cannot be cancelled.",
            )

    # --- decrease-only amendment -----------------------------------------

    def amend_po(self, request: dict[str, Any]) -> dict[str, Any]:
        po_id = require_non_empty_text(request, "po_id")
        order = self._orders.get(po_id)
        self._require_amendable(order)
        amended = quantities_by_sku(parse_requested_lines(self._master, request))

        current = totals_by_sku(order.lines)
        for sku_id, quantity_each in amended.items():
            if sku_id not in current:
                raise DomainError(
                    INVALID_ARGUMENT,
                    f"SKU '{sku_id}' is not on PO '{po_id}'; amendments cannot add SKUs.",
                )
            if quantity_each > current[sku_id]:
                raise DomainError(
                    INVALID_ARGUMENT,
                    f"SKU '{sku_id}' would increase from {current[sku_id]} to "
                    f"{quantity_each}; amendments are decrease-only.",
                )

        resulting = {sku_id: amended.get(sku_id, 0) for sku_id in current}
        if sum(resulting.values()) == 0:
            raise DomainError(
                INVALID_ARGUMENT, "Amendment would leave no quantity on the PO."
            )
        for sku_id, quantity_each in resulting.items():
            mult = self._rules.order_multiple_each(sku_id)
            if quantity_each % mult != 0:
                raise DomainError(
                    ORDER_MULTIPLE_VIOLATION,
                    f"SKU '{sku_id}' quantity {quantity_each} is not a multiple of {mult}.",
                )
        deltas = {
            sku_id: current[sku_id] - quantity_each
            for sku_id, quantity_each in resulting.items()
            if quantity_each < current[sku_id]
        }
        if not deltas:
            raise DomainError(
                INVALID_ARGUMENT, "Amendment makes no net reduction to the PO."
            )

        remaining_supplier_quantities, _ = reduce_supplier_quantities(
            order.supplier_quantities, deltas
        )
        outcome = self._releases.release_partial(
            order, deltas, f"AMEND:{po_id}:R{self._next_amendment_round(po_id)}"
        )
        new_lines = tuple(
            PurchaseOrderLine(sku_id=sku_id, quantity_each=quantity_each)
            for sku_id, quantity_each in resulting.items()
            if quantity_each > 0
        )
        new_total_cost = sum(resulting.values()) * order.unit_price
        self._orders.transition(
            po_id,
            STATUS_RESERVED,
            STATUS_RESERVED,
            lines=new_lines,
            total_cost=new_total_cost,
            supplier_quantities=remaining_supplier_quantities,
        )
        self._outbox.append(
            PO_AMENDED,
            entity_id=po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(deltas),
            quantity_each=outcome.released_each,
            amount=outcome.refunded_credit,
        )
        return {
            "po_id": po_id,
            "status": STATUS_RESERVED,
            "released_each": outcome.released_each,
            "refunded_credit": outcome.refunded_credit,
            "total_cost": new_total_cost,
            "lines": [line.to_dict() for line in new_lines],
        }

    def _require_amendable(self, order: PurchaseOrder) -> None:
        if order.status != STATUS_RESERVED:
            raise DomainError(
                INVALID_STATE,
                f"PO '{order.po_id}' is in status '{order.status}', expected "
                f"'{STATUS_RESERVED}' for a decrease-only amendment.",
            )
        if order.children:
            raise DomainError(
                INVALID_STATE,
                f"PO '{order.po_id}' is a split root and cannot be amended.",
            )
        if self._lots.is_fefo_allocation(order.po_id):
            raise DomainError(
                INVALID_STATE,
                f"PO '{order.po_id}' was reserved from specific lots and cannot be amended.",
            )

    def _next_amendment_round(self, po_id: str) -> int:
        """1-based amendment counter so repeated amendments get distinct movement ids."""
        round_index = self._amendment_rounds.get(po_id, 0) + 1
        self._amendment_rounds[po_id] = round_index
        return round_index
