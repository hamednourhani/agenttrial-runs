from __future__ import annotations

from typing import Any, Sequence

from .allocation import FairShareService
from .clock import ExpiryOutcome
from .contract import (
    ERROR_INVALID_STATE,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .ledger import (
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotRegistry
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import (
    EVENT_PO_AMENDED,
    EVENT_PO_CANCELLED,
    EVENT_PO_EXPIRED,
    EventOutbox,
)
from .replenishment import (
    PO_STATUS_BACKORDERED,
    PO_STATUS_CANCELLED,
    PO_STATUS_EXPIRED,
    PO_STATUS_PARTIALLY_CANCELLED,
    PO_STATUS_RESERVED,
    PO_STATUS_SPLIT,
    PO_STATUS_STAGED,
    PoLine,
    PoLineRequest,
    PurchaseOrder,
    ReplenishmentService,
    lines_each,
    parse_lines,
    single_sku_id,
    supplier_charges,
    take_parts,
)
from .pricing import build_quote
from .validation import require_text

# Pre-dispatch POs (roots and children) that may still be cancelled.
CANCELLABLE_STATUSES: tuple[str, ...] = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_BACKORDERED,
    PO_STATUS_SPLIT,
    PO_STATUS_PARTIALLY_CANCELLED,
)
# Roots whose status is derived from their children after a child changes state.
_DERIVED_ROOT_STATUSES: tuple[str, ...] = (PO_STATUS_SPLIT, PO_STATUS_PARTIALLY_CANCELLED)

_MOVEMENT_KIND_PO = "po"
_MOVEMENT_KIND_ALLOCATION = "allocation"


class PoLifecycleService:
    """Pre-dispatch PO cancellation/amendment plus clock-driven reservation expiry."""

    def __init__(
        self,
        *,
        replenishment: ReplenishmentService,
        ledger: StockLedger,
        lots: LotRegistry,
        master_data: MasterData,
        order_rules: OrderRules,
        allocations: FairShareService,
        credit: CreditRegistry,
        outbox: EventOutbox,
    ) -> None:
        self._replenishment = replenishment
        self._ledger = ledger
        self._lots = lots
        self._master = master_data
        self._order_rules = order_rules
        self._allocations = allocations
        self._credit = credit
        self._outbox = outbox

    # --- cancellation -----------------------------------------------------

    def cancel_po(self, *, po_id: str) -> dict[str, Any]:
        """Cancel a pre-dispatch PO, releasing its stock, lots, and credit."""
        order = self._replenishment.require_order(po_id)
        self._require_cancellable(order)
        targets = self._cancel_targets(order)

        movements: list[MovementRequest] = []
        lot_po_ids: list[str] = []
        # A cancelled PO tree always belongs to one store; refunds stay keyed by
        # the supplier bucket each child charged.
        refunds: dict[str, int] = {}
        released_each = 0
        # Per-leaf `(released each, refunded credit)` for the outbox events.
        leaf_releases: list[tuple[PurchaseOrder, int, int]] = []
        for target in targets:
            target_movements, target_released, target_refunds, uses_lots = (
                self._release_plan(target, cause_id=po_id)
            )
            movements.extend(target_movements)
            released_each += target_released
            for supplier_id, amount in target_refunds.items():
                refunds[supplier_id] = refunds.get(supplier_id, 0) + amount
            leaf_releases.append(
                (target, target_released, sum(target_refunds.values()))
            )
            if uses_lots:
                lot_po_ids.append(target.po_id)

        for lot_po_id in lot_po_ids:
            self._lots.require_po_allocations_releasable(lot_po_id)
        self._ledger.record_many(movements)
        for lot_po_id in lot_po_ids:
            self._lots.release_po_allocations(lot_po_id)
        self._credit.reverse_for(order.store_id, refunds)

        for target in targets:
            self._replenishment.set_status(target.po_id, PO_STATUS_CANCELLED)
        if order.children:
            self._replenishment.set_status(order.po_id, PO_STATUS_CANCELLED)
        else:
            parent = self._replenishment.root_of(order.po_id)
            if parent is not None:
                self._refresh_root_after_cancel(parent.po_id)

        for target, target_released, target_refunded in leaf_releases:
            self._outbox.append(
                event_type=EVENT_PO_CANCELLED,
                entity_id=target.po_id,
                store_id=order.store_id,
                dc_id=target.dc_id,
                sku_id=single_sku_id(target.lines),
                quantity_each=target_released,
                amount=target_refunded,
            )

        return {
            "po_id": po_id,
            "status": PO_STATUS_CANCELLED,
            "released_each": released_each,
            "refunded_credit": sum(refunds.values()),
        }

    def _require_cancellable(self, order: PurchaseOrder) -> None:
        if order.status not in CANCELLABLE_STATUSES:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{order.po_id}' is '{order.status}' and cannot be cancelled.",
            )

    def _cancel_targets(self, order: PurchaseOrder) -> list[PurchaseOrder]:
        """Every non-cancelled PO a cancel of `order` must atomically release."""
        if not order.children:
            return [order]
        targets: list[PurchaseOrder] = []
        for child_id in order.children:
            child = self._replenishment.require_order(child_id)
            if child.status == PO_STATUS_CANCELLED:
                continue
            self._require_cancellable(child)
            targets.extend(self._cancel_targets(child))
        return targets

    def _refresh_root_after_cancel(self, root_id: str) -> None:
        root = self._replenishment.require_order(root_id)
        if root.status not in _DERIVED_ROOT_STATUSES:
            return
        statuses = self._child_statuses(root)
        resolved = (
            PO_STATUS_CANCELLED
            if all(status == PO_STATUS_CANCELLED for status in statuses)
            else PO_STATUS_PARTIALLY_CANCELLED
        )
        self._replenishment.set_status(root_id, resolved)

    def _refresh_root_after_expiry(self, root_id: str) -> None:
        root = self._replenishment.require_order(root_id)
        if root.status not in _DERIVED_ROOT_STATUSES:
            return
        statuses = self._child_statuses(root)
        if all(status == PO_STATUS_EXPIRED for status in statuses):
            resolved = PO_STATUS_EXPIRED
        elif all(status == PO_STATUS_CANCELLED for status in statuses):
            resolved = PO_STATUS_CANCELLED
        else:
            resolved = PO_STATUS_PARTIALLY_CANCELLED
        self._replenishment.set_status(root_id, resolved)

    def _child_statuses(self, root: PurchaseOrder) -> list[str]:
        return [
            self._replenishment.require_order(child_id).status
            for child_id in root.children
        ]

    # --- release rule (shared by cancellation and expiry) -----------------

    def _release_plan(
        self, order: PurchaseOrder, *, cause_id: str
    ) -> tuple[list[MovementRequest], int, dict[str, int], bool]:
        """Single release rule: movements, released EACH, credit refund, lot use.

        Refunds are grouped per supplier so each bucket is refunded exactly the
        amount it was charged; a `BACKORDERED` PO was never charged, so it
        refunds nothing.
        """
        if order.status == PO_STATUS_RESERVED:
            source_bucket = dc_reserved_bucket(order.dc_id)
        elif order.status == PO_STATUS_STAGED:
            source_bucket = dc_outbound_staging_bucket(order.dc_id)
        elif order.status == PO_STATUS_BACKORDERED:
            return [], 0, {}, False
        else:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{order.po_id}' is '{order.status}' and cannot be released.",
            )
        target_bucket = dc_available_bucket(order.dc_id)
        movements = [
            MovementRequest(
                movement_id=f"PO:{order.po_id}:RELEASE:{index}",
                from_bucket=source_bucket,
                to_bucket=target_bucket,
                sku_id=line.sku_id,
                quantity_each=line.quantity_each,
                cause_id=cause_id,
            )
            for index, line in enumerate(order.lines)
        ]
        released_each = lines_each(order.lines)
        uses_lots = order.status == PO_STATUS_RESERVED and self._lots.has_po_allocations(
            order.po_id
        )
        refunds = order.base_charges()
        return movements, released_each, refunds, uses_lots

    # --- decrease-only amendment -----------------------------------------

    def amend_po(self, *, po_id: str, lines: Sequence[PoLineRequest]) -> dict[str, Any]:
        """Shrink a RESERVED non-FEFO leaf PO's lines, releasing the difference."""
        order = self._replenishment.require_order(po_id)
        if order.children:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is a split root and cannot be amended.",
            )
        if order.status != PO_STATUS_RESERVED:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is '{order.status}', not '{PO_STATUS_RESERVED}'.",
            )
        if self._lots.has_po_allocations(po_id):
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is lot-allocated (FEFO) and cannot be amended.",
            )

        requested = self._aggregate_requested(lines)
        existing = order.lines
        existing_by_sku = {line.sku_id: line.quantity_each for line in existing}
        for sku_id, quantity in requested.items():
            if sku_id not in existing_by_sku:
                raise DomainError(
                    ERROR_VALIDATION,
                    f"Amendment cannot introduce new SKU '{sku_id}'.",
                )
            if quantity > existing_by_sku[sku_id]:
                raise DomainError(
                    ERROR_VALIDATION,
                    f"Amendment cannot increase SKU '{sku_id}' from "
                    f"{existing_by_sku[sku_id]} to {quantity} each.",
                )

        amended_lines: list[PoLine] = []
        released_movements: list[tuple[int, str, int]] = []
        released_each = 0
        for index, line in enumerate(existing):
            new_quantity = requested.get(line.sku_id, 0)
            if new_quantity > 0:
                self._order_rules.require_order_multiple(line.sku_id, new_quantity)
            kept, released = take_parts(line.parts, new_quantity)
            if kept:
                amended_lines.append(PoLine(sku_id=line.sku_id, parts=kept))
            released_quantity = sum(part.quantity_each for part in released)
            if released_quantity > 0:
                released_each += released_quantity
                released_movements.append((index, line.sku_id, released_quantity))

        original_total = sum(line.quantity_each for line in existing)
        amended_total = sum(line.quantity_each for line in amended_lines)
        if amended_total == 0:
            raise DomainError(
                ERROR_VALIDATION, "Amendment cannot reduce every line to zero."
            )
        if amended_total >= original_total:
            raise DomainError(
                ERROR_VALIDATION, "Amendment must reduce the order quantity."
            )

        self._ledger.record_many(
            [
                MovementRequest(
                    movement_id=f"PO:{po_id}:AMEND:{amended_total}:{index}",
                    from_bucket=dc_reserved_bucket(order.dc_id),
                    to_bucket=dc_available_bucket(order.dc_id),
                    sku_id=sku_id,
                    quantity_each=quantity_each,
                    cause_id=po_id,
                )
                for index, sku_id, quantity_each in released_movements
            ]
        )

        # FX-locked refund: the PO keeps its order-time rate, so the refunded
        # base credit is exactly old base charges minus the reduced base charges.
        old_charges = order.base_charges()
        new_quote = build_quote(
            currency=order.currency,
            rate_ppm=order.fx_rate_ppm,
            original_costs=supplier_charges(amended_lines, order.unit_price),
        )
        refunds = {
            supplier_id: amount - new_quote.base_costs.get(supplier_id, 0)
            for supplier_id, amount in old_charges.items()
            if amount - new_quote.base_costs.get(supplier_id, 0) > 0
        }
        self._credit.reverse_for(order.store_id, refunds)
        updated = self._replenishment.apply_amendment(
            po_id,
            lines=amended_lines,
            total_cost=new_quote.base_total_cost,
            original_total_cost=new_quote.original_total_cost,
        )
        self._outbox.append(
            event_type=EVENT_PO_AMENDED,
            entity_id=po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(updated.lines),
            quantity_each=released_each,
            amount=sum(refunds.values()),
        )
        return {
            "po_id": po_id,
            "status": updated.status,
            "released_each": released_each,
            "refunded_credit": sum(refunds.values()),
            "total_cost": updated.total_cost,
            "lines": [line.to_dict() for line in updated.lines],
        }

    def _aggregate_requested(self, lines: Sequence[PoLineRequest]) -> dict[str, int]:
        """Convert amendment lines to EACH and merge repeats per SKU."""
        totals: dict[str, int] = {}
        for line in lines:
            quantity_each = self._master.to_each(
                line.sku_id, line.quantity, line.unit, supplier_id=line.supplier_id
            )
            totals[line.sku_id] = totals.get(line.sku_id, 0) + quantity_each
        return totals

    # --- clock-driven expiry ---------------------------------------------

    def expire_due(self, as_of: str) -> ExpiryOutcome:
        """Expire every due reservation in `(expires_at, id)` order."""
        candidates: list[tuple[str, str, str]] = [
            (expires_at, po_id, _MOVEMENT_KIND_PO)
            for expires_at, po_id in self._replenishment.reserved_due(as_of)
        ]
        candidates.extend(
            (expires_at, allocation_id, _MOVEMENT_KIND_ALLOCATION)
            for expires_at, allocation_id in self._allocations.active_due(as_of)
        )
        candidates.sort()

        expired_ids: list[str] = []
        released_each = 0
        refunded_credit = 0
        for _, target_id, kind in candidates:
            if kind == _MOVEMENT_KIND_ALLOCATION:
                released_each += self._allocations.expire_allocation(target_id)
            else:
                released, refunded = self._expire_po(target_id)
                released_each += released
                refunded_credit += refunded
            expired_ids.append(target_id)
        return ExpiryOutcome(
            expired_ids=tuple(expired_ids),
            released_each=released_each,
            refunded_credit=refunded_credit,
        )

    def _expire_po(self, po_id: str) -> tuple[int, int]:
        """Expire one RESERVED PO with full release semantics; returns released/refunded."""
        order = self._replenishment.require_order(po_id)
        if order.status != PO_STATUS_RESERVED:
            return 0, 0
        movements, released_each, refunds, uses_lots = self._release_plan(
            order, cause_id=po_id
        )
        if uses_lots:
            self._lots.require_po_allocations_releasable(po_id)
        self._ledger.record_many(movements)
        if uses_lots:
            self._lots.release_po_allocations(po_id)
        self._credit.reverse_for(order.store_id, refunds)
        self._replenishment.set_status(po_id, PO_STATUS_EXPIRED)
        parent = self._replenishment.root_of(po_id)
        if parent is not None:
            self._refresh_root_after_expiry(parent.po_id)
        refunded = sum(refunds.values())
        self._outbox.append(
            event_type=EVENT_PO_EXPIRED,
            entity_id=po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(order.lines),
            quantity_each=released_each,
            amount=refunded,
        )
        return released_each, refunded


# --- operation handlers ---------------------------------------------------


def _cancel_po(service: PoLifecycleService, request: Request) -> dict[str, Any]:
    po_id = require_text(request.get("po_id"), "po_id")
    require_text(request.get("reason"), "reason")
    return service.cancel_po(po_id=po_id)


def _amend_po(service: PoLifecycleService, request: Request) -> dict[str, Any]:
    return service.amend_po(
        po_id=require_text(request.get("po_id"), "po_id"),
        lines=parse_lines(request),
    )


def handlers(service: PoLifecycleService) -> dict[str, Handler]:
    return {
        "cancel_po": lambda request: _cancel_po(service, request),
        "amend_po": lambda request: _amend_po(service, request),
    }
