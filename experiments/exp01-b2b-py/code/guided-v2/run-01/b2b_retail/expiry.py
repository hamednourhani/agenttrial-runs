"""Automatic expiry of reservations as the business clock advances.

``advance_clock`` moves the clock forward and then expires, in deterministic
``(expires_at, id)`` order, every ``RESERVED`` purchase order and every
``ACTIVE`` fair-share allocation whose ``expires_at`` the clock has reached.

Each expiry applies the same full release semantics as a cancellation: reserved
stock returns from ``DC:<dc>:RESERVED`` to ``DC:<dc>:AVAILABLE``, any FEFO lot
allocation is restored (``reserved_each`` back to ``available_each``), the
order's committed credit is refunded to the ``(store, supplier)`` buckets it
charged (floored at zero) and the reservation is marked ``EXPIRED``. A split root whose child expires is re-derived from its
children's statuses through ``PurchaseOrderBook.refresh_split_root``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from .business_clock import BusinessClock
from .credit import CreditBook, CreditCharge
from .fair_share import AllocationBook, FairShareAllocation
from .ledger import (
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .lots import Lot, LotBook
from .models import CauseRef
from .outbox import EVENT_PO_EXPIRED, EventOutbox
from .purchase_orders import (
    PurchaseOrder,
    PurchaseOrderBook,
    order_total_each,
    record_order_event,
)


def expiry_movement_id(po_id: str, line_index: int) -> str:
    """Return the deterministic, per-line ledger movement id of an expired PO."""
    return f"EXPIRE:{po_id}:{line_index}"


def allocation_expiry_movement_id(allocation_id: str, store_id: str) -> str:
    """Return the ledger movement id releasing one expired allocation's grant."""
    return f"EXPIRE:{allocation_id}:{store_id}"


@dataclass(frozen=True)
class ExpiryResult:
    """Outcome of one succeeded ``advance_clock``."""

    now: str
    expired_ids: tuple[str, ...]
    released_each: int
    refunded_credit: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "now": self.now,
            "expired_ids": list(self.expired_ids),
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class _ExpiryPlan:
    """Everything one expiry will change, computed before any mutation."""

    identifier: str
    expires_at: str | None
    movements: tuple[MovementDraft, ...]
    released_each: int
    refund_store_id: str | None
    refund_charges: tuple[CreditCharge, ...]
    lots: tuple[Lot, ...] = ()
    order: PurchaseOrder | None = None
    allocation: FairShareAllocation | None = None


class ExpiryService:
    """Advances the business clock and expires every reservation it overtook."""

    def __init__(
        self,
        *,
        clock: BusinessClock,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        lots: LotBook,
        allocations: AllocationBook,
        outbox: EventOutbox,
    ) -> None:
        self._clock = clock
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._lots = lots
        self._allocations = allocations
        self._outbox = outbox

    def advance_to(
        self, target: str, *, occurred_at: str | None = None
    ) -> ExpiryResult:
        """Move the clock to ``target`` and expire everything that lapsed."""
        now = self._clock.advance_to(target)
        booked_at = self._clock.date_or_clock(occurred_at)
        plans = sorted(
            self._plans(now, booked_at),
            key=lambda plan: (plan.expires_at or "", plan.identifier),
        )
        expired_ids, released_each, refunded_credit = self._commit(plans)
        return ExpiryResult(
            now=now,
            expired_ids=expired_ids,
            released_each=released_each,
            refunded_credit=refunded_credit,
        )

    def _plans(self, now: str, occurred_at: str | None) -> list[_ExpiryPlan]:
        """Collect the expiry plan of every reservation lapsed by ``now``."""
        return [
            *(
                self._plan_order(order, occurred_at)
                for order in self._orders.due_reservations(now)
            ),
            *(
                self._plan_allocation(allocation, occurred_at)
                for allocation in self._allocations.due_allocations(now)
            ),
        ]

    def _plan_order(
        self, order: PurchaseOrder, occurred_at: str | None
    ) -> _ExpiryPlan:
        """Plan the full release of one ``RESERVED`` order."""
        cause_ref = CauseRef(op="advance_clock", id=order.po_id)
        return _ExpiryPlan(
            identifier=order.po_id,
            expires_at=order.expires_at,
            movements=tuple(
                MovementDraft(
                    movement_id=expiry_movement_id(order.po_id, index),
                    from_bucket=dc_reserved_bucket(order.dc_id),
                    to_bucket=dc_available_bucket(order.dc_id),
                    sku_id=line.sku_id,
                    quantity_each=line.quantity_each,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
                for index, line in enumerate(order.lines)
            ),
            released_each=order_total_each(order),
            refund_store_id=order.store_id,
            refund_charges=order.credit_charges,
            lots=self._lots.restored(order.lot_reservations),
            order=order,
        )

    def _plan_allocation(
        self, allocation: FairShareAllocation, occurred_at: str | None
    ) -> _ExpiryPlan:
        """Plan the release of one ``ACTIVE`` allocation's store grants."""
        cause_ref = CauseRef(op="advance_clock", id=allocation.allocation_id)
        return _ExpiryPlan(
            identifier=allocation.allocation_id,
            expires_at=allocation.expires_at,
            movements=tuple(
                MovementDraft(
                    movement_id=allocation_expiry_movement_id(
                        allocation.allocation_id, line.store_id
                    ),
                    from_bucket=dc_reserved_bucket(allocation.dc_id),
                    to_bucket=dc_available_bucket(allocation.dc_id),
                    sku_id=allocation.sku_id,
                    quantity_each=line.allocated_each,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
                for line in allocation.lines
                if line.allocated_each > 0
            ),
            released_each=allocation.total_allocated_each,
            refund_store_id=None,
            refund_charges=(),
            allocation=allocation,
        )

    def _commit(
        self, plans: Sequence[_ExpiryPlan]
    ) -> tuple[tuple[str, ...], int, int]:
        """Apply every planned expiry in order; return ids, released and refunded."""
        expired_ids: list[str] = []
        released_each = 0
        refunded_credit = 0
        for plan in plans:
            if plan.movements:
                self._ledger.record_all(plan.movements)
            for lot in plan.lots:
                self._lots.replace(lot)
            refunded = 0
            if plan.refund_store_id is not None:
                refunded = self._credit.refund_all(
                    plan.refund_store_id, plan.refund_charges
                )
                refunded_credit += refunded
            if plan.order is not None:
                self._orders.replace(plan.order.with_expired())
                self._orders.refresh_split_root(plan.order.po_id)
                record_order_event(
                    self._outbox,
                    EVENT_PO_EXPIRED,
                    plan.order,
                    quantity_each=plan.released_each,
                    amount=refunded,
                )
            if plan.allocation is not None:
                self._allocations.replace(plan.allocation.with_expired())
            expired_ids.append(plan.identifier)
            released_each += plan.released_each
        return tuple(expired_ids), released_each, refunded_credit
