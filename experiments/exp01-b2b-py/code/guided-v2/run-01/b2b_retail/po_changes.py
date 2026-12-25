"""Purchase-order cancellation (with split cascade) and decrease-only amendment.

``cancel_po`` releases a pre-dispatch purchase order in one atomic step: a
``RESERVED`` order moves every line from ``DC:<dc>:RESERVED`` back to
``DC:<dc>:AVAILABLE`` (and restores any lot allocations it consumed), a
``STAGED`` cross-dock order moves every line from ``DC:<dc>:OUTBOUND_STAGING``
back to ``DC:<dc>:AVAILABLE``, a ``BACKORDERED`` order releases nothing, and a
``SPLIT`` / ``PARTIALLY_CANCELLED`` root cascade-cancels its remaining children
before becoming ``CANCELLED``. In every releasing case the order's
``(store, supplier)`` credit buckets are refunded exactly as they were charged
(floored at zero).

``amend_po`` is decrease-only: every requested SKU must already be on a
``RESERVED``, non-FEFO leaf order, no quantity may rise, a whole
``order_multiple_each`` must remain per SKU, and at least one SKU must stay
positive. Each SKU's reduction returns reserved stock to ``DC:<dc>:AVAILABLE``
and refunds the base-currency credit the reduced quantities carried.

Both refund paths are FX-locked: the refund is always derived from the order's
own locked pricing, so a later ``set_fx_rate`` never changes what an existing
order is given back. An amendment recosts the remaining lines in the order's
currency and converts them at the locked rate, so the refunded credit is exactly
the drop in the order's base cost.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from .business_clock import BusinessClock
from .credit import CreditBook, CreditCharge, charge_delta
from .currency import base_charges
from .errors import DomainError
from .ledger import (
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import Lot, LotBook
from .models import CauseRef
from .order_rules import OrderRulesBook, assert_whole_multiple
from .outbox import EVENT_PO_AMENDED, EVENT_PO_CANCELLED, EventOutbox
from .purchase_orders import (
    CANCELLABLE_PO_STATUSES,
    PO_STATUS_BACKORDERED,
    PO_STATUS_CANCELLED,
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    SPLIT_ROOT_STATUSES,
    PoAmendment,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    credit_charges_for,
    order_cost,
    order_total_each,
    record_order_event,
    trailing_supplier_each,
)


def cancel_movement_id(po_id: str, line_index: int) -> str:
    """Return the deterministic, per-line ledger movement id of a PO cancellation."""
    return f"CANCEL:{po_id}:{line_index}"


def amend_movement_id(po_id: str, total_each_after: int, sku_id: str) -> str:
    """Return the ledger movement id releasing one SKU's amendment delta.

    The total EACH of a PO strictly decreases with every amendment, so the
    ``(po_id, total_each_after, sku_id)`` triple is unique per movement.
    """
    return f"AMEND:{po_id}:{total_each_after}:{sku_id}"


def sku_totals(lines: Sequence[PurchaseOrderLine]) -> dict[str, int]:
    """Sum ``lines`` per SKU, in first-seen order."""
    totals: dict[str, int] = {}
    for line in lines:
        totals[line.sku_id] = totals.get(line.sku_id, 0) + line.quantity_each
    return totals


def _amended_lines(
    existing: Sequence[PurchaseOrderLine], new_quantities: dict[str, int]
) -> tuple[PurchaseOrderLine, ...]:
    """Return ``existing`` lines carrying the amended SKU quantities.

    Lines keep their order and their per-supplier shares; a SKU that shrinks
    gives up quantity from the front of its shares (its primary supplier
    first), and a SKU that reaches zero loses its line entirely.
    """
    lines: list[PurchaseOrderLine] = []
    for line in existing:
        quantity_each = new_quantities.get(line.sku_id, 0)
        if quantity_each <= 0:
            continue
        lines.append(
            replace(
                line,
                supplier_each=trailing_supplier_each(
                    line.supplier_each, line.quantity_each - quantity_each
                ),
            )
        )
    return tuple(lines)


@dataclass(frozen=True)
class CancellationResult:
    """Outcome of one succeeded ``cancel_po``."""

    po_id: str
    released_each: int
    refunded_credit: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "status": PO_STATUS_CANCELLED,
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class AmendmentResult:
    """Outcome of one succeeded ``amend_po``, lines in existing SKU order."""

    po_id: str
    released_each: int
    refunded_credit: int
    total_cost: int
    lines: tuple[PurchaseOrderLine, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "status": PO_STATUS_RESERVED,
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
            "total_cost": self.total_cost,
            "lines": [line.as_dict() for line in self.lines],
        }


@dataclass(frozen=True)
class _LeafCancellation:
    """Everything one leaf cancellation will change, computed before any mutation."""

    order: PurchaseOrder
    movements: tuple[MovementDraft, ...]
    released_each: int
    refund_charges: tuple[CreditCharge, ...]
    lots: tuple[Lot, ...] = ()


class PurchaseOrderChangeService:
    """Cancels pre-dispatch purchase orders and applies decrease-only amendments."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        lots: LotBook,
        rules: OrderRulesBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._lots = lots
        self._rules = rules
        self._clock = clock
        self._outbox = outbox

    # -- cancellation ---------------------------------------------------

    def cancel(
        self, po_id: str, *, occurred_at: str | None = None
    ) -> CancellationResult:
        """Cancel ``po_id``, cascading to the children of a split root."""
        order = self._orders.get(po_id)
        if order.status not in CANCELLABLE_PO_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{order.po_id}' cannot be cancelled "
                f"from status '{order.status}'.",
            )
        booked_at = self._clock.date_or_clock(occurred_at)
        if order.status in SPLIT_ROOT_STATUSES:
            return self._cancel_root(order, booked_at)
        return self._cancel_leaf(order, booked_at)

    def _cancel_root(
        self, root: PurchaseOrder, occurred_at: str | None
    ) -> CancellationResult:
        """Cancel every non-cancelled child atomically, then ``root`` itself."""
        children = tuple(
            child
            for child in self._orders.children_of(root)
            if child.status != PO_STATUS_CANCELLED
        )
        plans = tuple(self._plan_leaf(child, occurred_at) for child in children)
        released_each, refunded_credit = self._commit(plans)
        self._orders.replace(root.with_cancelled())
        return CancellationResult(
            po_id=root.po_id,
            released_each=released_each,
            refunded_credit=refunded_credit,
        )

    def _cancel_leaf(
        self, order: PurchaseOrder, occurred_at: str | None
    ) -> CancellationResult:
        """Cancel one leaf order and refresh its split root, when it has one."""
        plan = self._plan_leaf(order, occurred_at)
        released_each, refunded_credit = self._commit((plan,))
        self._orders.refresh_split_root(order.po_id)
        return CancellationResult(
            po_id=order.po_id,
            released_each=released_each,
            refunded_credit=refunded_credit,
        )

    def _plan_leaf(
        self, order: PurchaseOrder, occurred_at: str | None
    ) -> _LeafCancellation:
        """Compute one leaf cancellation, rejecting every non-cancellable status."""
        source_bucket = self._release_source_bucket(order)
        if source_bucket is None:
            return _LeafCancellation(
                order=order, movements=(), released_each=0, refund_charges=()
            )
        cause_ref = CauseRef(op="cancel_po", id=order.po_id)
        return _LeafCancellation(
            order=order,
            movements=tuple(
                MovementDraft(
                    movement_id=cancel_movement_id(order.po_id, index),
                    from_bucket=source_bucket,
                    to_bucket=dc_available_bucket(order.dc_id),
                    sku_id=line.sku_id,
                    quantity_each=line.quantity_each,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
                for index, line in enumerate(order.lines)
            ),
            released_each=order_total_each(order),
            refund_charges=order.credit_charges,
            lots=self._released_lots(order),
        )

    def _release_source_bucket(self, order: PurchaseOrder) -> str | None:
        """Return the bucket a cancellation releases, or ``None`` for no release."""
        if order.status == PO_STATUS_RESERVED:
            return dc_reserved_bucket(order.dc_id)
        if order.status == PO_STATUS_STAGED:
            return dc_outbound_staging_bucket(order.dc_id)
        if order.status == PO_STATUS_BACKORDERED:
            return None
        raise DomainError(
            "INVALID_STATE",
            f"Purchase order '{order.po_id}' cannot be cancelled "
            f"from status '{order.status}'.",
        )

    def _released_lots(self, order: PurchaseOrder) -> tuple[Lot, ...]:
        """Return the restored lot versions of a ``RESERVED`` order, if any."""
        if order.status != PO_STATUS_RESERVED:
            return ()
        return self._lots.restored(order.lot_reservations)

    def _commit(self, plans: tuple[_LeafCancellation, ...]) -> tuple[int, int]:
        """Apply every planned cancellation atomically; return released totals."""
        movements = tuple(
            movement for plan in plans for movement in plan.movements
        )
        if movements:
            self._ledger.record_all(movements)
        for plan in plans:
            for lot in plan.lots:
                self._lots.replace(lot)
        refunded_total = 0
        for plan in plans:
            refunded = self._refund(plan)
            refunded_total += refunded
            self._orders.replace(plan.order.with_cancelled())
            record_order_event(
                self._outbox,
                EVENT_PO_CANCELLED,
                plan.order,
                quantity_each=plan.released_each,
                amount=refunded,
            )
        return sum(plan.released_each for plan in plans), refunded_total

    def _refund(self, plan: _LeafCancellation) -> int:
        """Refund the ``(store, supplier)`` buckets ``plan`` charged; return the actual refund."""
        return self._credit.refund_all(
            plan.order.store_id, plan.refund_charges
        )

    # -- amendment ------------------------------------------------------

    def amend(self, amendment: PoAmendment) -> AmendmentResult:
        """Apply a decrease-only amendment to a ``RESERVED`` leaf order."""
        order = self._orders.get(amendment.po_id)
        self._assert_amendable(order)
        existing = sku_totals(order.lines)
        requested = sku_totals(amendment.lines)
        self._assert_decrease_only(order, requested, existing)
        new_quantities = {
            sku_id: requested.get(sku_id, 0) for sku_id in existing
        }
        total_after = sum(new_quantities.values())
        self._assert_net_reduction(order, total_after)
        self._assert_resulting_multiples(new_quantities)
        new_lines = _amended_lines(order.lines, new_quantities)
        deltas = tuple(
            (sku_id, existing[sku_id] - new_quantities[sku_id])
            for sku_id in existing
            if existing[sku_id] > new_quantities[sku_id]
        )
        occurred_at = self._clock.date_or_clock(amendment.occurred_at)
        cause_ref = CauseRef(op="amend_po", id=order.po_id)
        self._ledger.record_all(
            tuple(
                MovementDraft(
                    movement_id=amend_movement_id(
                        order.po_id, total_after, sku_id
                    ),
                    from_bucket=dc_reserved_bucket(order.dc_id),
                    to_bucket=dc_available_bucket(order.dc_id),
                    sku_id=sku_id,
                    quantity_each=delta,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
                for sku_id, delta in deltas
            )
        )
        new_charges = base_charges(
            credit_charges_for(new_lines), order.pricing.fx_rate_ppm
        )
        refunded_credit = self._credit.refund_all(
            order.store_id, charge_delta(order.credit_charges, new_charges)
        )
        amended = order.with_amended(
            new_lines,
            order.pricing.with_original_total(order_cost(new_lines)),
            new_charges,
        )
        self._orders.replace(amended)
        record_order_event(
            self._outbox,
            EVENT_PO_AMENDED,
            amended,
            quantity_each=sum(delta for _, delta in deltas),
            amount=refunded_credit,
        )
        return AmendmentResult(
            po_id=amended.po_id,
            released_each=sum(delta for _, delta in deltas),
            refunded_credit=refunded_credit,
            total_cost=amended.total_cost,
            lines=amended.lines,
        )

    def _assert_amendable(self, order: PurchaseOrder) -> None:
        """Raise unless ``order`` is a ``RESERVED``, non-FEFO, non-root order."""
        if order.status != PO_STATUS_RESERVED:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{order.po_id}' cannot be amended "
                f"from status '{order.status}'.",
            )
        if order.children:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{order.po_id}' is a split root and "
                f"cannot be amended.",
            )
        if order.lot_reservations:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{order.po_id}' is lot-allocated (FEFO) and "
                f"cannot be amended.",
            )

    def _assert_decrease_only(
        self,
        order: PurchaseOrder,
        requested: dict[str, int],
        existing: dict[str, int],
    ) -> None:
        """Reject any new SKU or any quantity above the ordered quantity."""
        for sku_id, quantity_each in requested.items():
            if sku_id not in existing:
                raise DomainError(
                    "VALIDATION",
                    f"sku '{sku_id}' is not on purchase order '{order.po_id}'.",
                )
            if quantity_each > existing[sku_id]:
                raise DomainError(
                    "VALIDATION",
                    f"sku '{sku_id}' of purchase order '{order.po_id}' cannot "
                    f"increase from {existing[sku_id]} to {quantity_each} EACH.",
                )

    def _assert_net_reduction(
        self, order: PurchaseOrder, total_after: int
    ) -> None:
        """Reject an amendment that leaves no quantity or reduces nothing."""
        if total_after == 0:
            raise DomainError(
                "VALIDATION",
                f"Amending purchase order '{order.po_id}' must leave at least "
                f"one sku with a positive quantity.",
            )
        if total_after >= order_total_each(order):
            raise DomainError(
                "VALIDATION",
                f"Amending purchase order '{order.po_id}' must reduce its "
                f"total quantity.",
            )

    def _assert_resulting_multiples(
        self, new_quantities: dict[str, int]
    ) -> None:
        """Reject any resulting SKU quantity that is not a whole order multiple."""
        for sku_id, quantity_each in new_quantities.items():
            assert_whole_multiple(
                quantity_each,
                self._rules.order_multiple_for(sku_id),
                label=f"Quantity of sku '{sku_id}'",
            )
