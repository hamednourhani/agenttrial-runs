"""End-to-end lot identity: the location trace and the atomic lot recall.

Every EACH received into a lot is always in exactly one location, and this
module is the single place that reports that split (``get_lot_trace``) and the
single place that recalls a lot out of circulation (``recall_lot``).

A recall quarantines everything the lot still holds at its DC and at its
stores, flags whatever is already in transit, and settles every undispatched
``RESERVED`` FEFO purchase order that was holding the lot: the order is either
re-picked from other eligible ``ACTIVE`` lots (earliest expiry first) or, when
they cannot cover it, released and backordered with its supplier credit
refunded. Recalled lots are never allocated again.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from .business_clock import BusinessClock
from .credit import CreditBook, CreditCharge
from .errors import DomainError
from .ledger import (
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .lots import (
    LOT_STATUS_RECALLED,
    Lot,
    LotAllocation,
    LotBook,
    plan_fefo,
)
from .models import CauseRef
from .outbox import EVENT_LOT_RECALLED, EventOutbox
from .purchase_orders import (
    PO_STATUS_RESERVED,
    LotReservation,
    PurchaseOrder,
    PurchaseOrderBook,
)
from .rma import RMA_STATUS_IN_QUARANTINE, Rma, RmaBook
from .validation import optional_iso_date, require_non_empty_str


def recall_available_movement_id(lot_id: str) -> str:
    """Return the ledger movement id quarantining a lot's available stock."""
    return f"RCL:{lot_id}:AVAILABLE"


def recall_reserved_movement_id(lot_id: str, po_id: str) -> str:
    """Return the ledger movement id quarantining a lot's reservation on one PO."""
    return f"RCL:{lot_id}:RESERVED:{po_id}"


def recall_store_movement_id(lot_id: str, store_id: str) -> str:
    """Return the ledger movement id quarantining a lot's stock at one store."""
    return f"RCL:{lot_id}:STORE:{store_id}"


def recall_repick_movement_id(
    recalled_lot_id: str, po_id: str, lot_index: int
) -> str:
    """Return the ledger movement id reserving one re-picked lot for a PO.

    The recalled lot is part of the id because one PO may hold several lots
    that are recalled one after another; a lot is recalled at most once.
    """
    return f"RCL:{recalled_lot_id}:{po_id}:REPICK:{lot_index}"


def recall_release_movement_id(
    recalled_lot_id: str, po_id: str, lot_index: int
) -> str:
    """Return the ledger movement id releasing one lot allocation of a PO."""
    return f"RCL:{recalled_lot_id}:{po_id}:RELEASE:{lot_index}"


def recall_rma_id(lot_id: str, store_id: str) -> str:
    """Return the deterministic id of the recall RMA of one lot at one store."""
    return f"RCL-{lot_id}-{store_id}"


@dataclass(frozen=True)
class LotRecallRequest:
    """Validated ``recall_lot`` request fields.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    lot_id: str
    reason: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class LotRecallResult:
    """Outcome of one succeeded ``recall_lot``, every quantity in EACH."""

    lot_id: str
    quarantined_available_each: int
    quarantined_reserved_each: int
    quarantined_store_each: int
    in_transit_flagged_each: int
    repicked_pos: tuple[str, ...]
    backordered_pos: tuple[str, ...]
    recall_rmas: tuple[str, ...]

    @property
    def total_quarantined_each(self) -> int:
        """Return every EACH the recall moved into ``DC:<dc>:QUARANTINE``."""
        return (
            self.quarantined_available_each
            + self.quarantined_reserved_each
            + self.quarantined_store_each
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": self.quarantined_available_each,
            "quarantined_reserved_each": self.quarantined_reserved_each,
            "quarantined_store_each": self.quarantined_store_each,
            "in_transit_flagged_each": self.in_transit_flagged_each,
            "repicked_pos": list(self.repicked_pos),
            "backordered_pos": list(self.backordered_pos),
            "recall_rmas": list(self.recall_rmas),
        }


@dataclass(frozen=True)
class LotTrace:
    """The current location breakdown of one lot, all quantities in EACH."""

    lot: Lot

    def as_dict(self) -> dict[str, Any]:
        lot = self.lot
        return {
            "lot_id": lot.lot_id,
            "dc_id": lot.dc_id,
            "sku_id": lot.sku_id,
            "expiry_date": lot.expiry_date,
            "status": lot.status,
            "available_each": lot.available_each,
            "reserved_each": lot.reserved_each,
            "in_transit_each": lot.in_transit_each,
            "store_on_hand_each": lot.store_on_hand_each,
            "quarantined_each": lot.quarantined_each,
            "expired_each": lot.expired_each,
            "store_breakdown": [
                {
                    "store_id": balance.store_id,
                    "quantity_each": balance.quantity_each,
                }
                for balance in lot.store_balances
                if balance.quantity_each > 0
            ],
        }


@dataclass(frozen=True)
class _CreditRefund:
    """The ``(store, supplier)`` buckets a backordered order gives back."""

    store_id: str
    charges: tuple[CreditCharge, ...]


@dataclass(frozen=True)
class _RecallPlan:
    """Everything one recall will change, computed before any mutation."""

    movements: tuple[MovementDraft, ...]
    lots: tuple[Lot, ...]
    orders: tuple[PurchaseOrder, ...]
    refunds: tuple[_CreditRefund, ...]
    rmas: tuple[Rma, ...]
    result: LotRecallResult


def parse_lot_recall(request: dict[str, Any]) -> LotRecallRequest:
    """Validate the field shapes of a ``recall_lot`` request."""
    return LotRecallRequest(
        lot_id=require_non_empty_str(request, "lot_id"),
        reason=require_non_empty_str(request, "reason"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


def lot_reservation_each(order: PurchaseOrder, lot_id: str) -> int:
    """Return the EACH quantity ``order`` holds from ``lot_id``."""
    return sum(
        reservation.quantity_each
        for reservation in order.lot_reservations
        if reservation.lot_id == lot_id
    )


def _merged_reservations(
    kept: Sequence[LotReservation], repick: Sequence[LotAllocation]
) -> tuple[LotReservation, ...]:
    """Combine a PO's kept allocations with its re-picked ones, per lot."""
    totals: dict[str, int] = {}
    for reservation in kept:
        totals[reservation.lot_id] = (
            totals.get(reservation.lot_id, 0) + reservation.quantity_each
        )
    for allocation in repick:
        totals[allocation.lot_id] = (
            totals.get(allocation.lot_id, 0) + allocation.quantity_each
        )
    return tuple(
        LotReservation(lot_id=lot_id, quantity_each=quantity_each)
        for lot_id, quantity_each in totals.items()
        if quantity_each > 0
    )


class LotRecallService:
    """Reports lot location traces and recalls lots out of circulation."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        lots: LotBook,
        rmas: RmaBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._lots = lots
        self._rmas = rmas
        self._clock = clock
        self._outbox = outbox

    # -- reads ----------------------------------------------------------

    def trace(self, lot_id: str) -> LotTrace:
        """Return the current location breakdown of ``lot_id``, read-only."""
        return LotTrace(lot=self._lots.get(lot_id))

    # -- recall ---------------------------------------------------------

    def recall(self, request: LotRecallRequest) -> LotRecallResult:
        """Quarantine everything ``request.lot_id`` holds and settle its POs."""
        lot = self._lots.get(request.lot_id)
        if lot.is_recalled:
            raise DomainError(
                "INVALID_STATE", f"Lot '{lot.lot_id}' has already been recalled."
            )
        plan = self._plan(
            lot,
            request,
            as_of_date=self._clock.date_or_clock(None),
            occurred_at=self._clock.date_or_clock(request.occurred_at),
        )
        self._commit(plan)
        return plan.result

    def _plan(
        self,
        lot: Lot,
        request: LotRecallRequest,
        *,
        as_of_date: str | None,
        occurred_at: str | None,
    ) -> _RecallPlan:
        """Compute the whole recall before touching any state."""
        planner = _RecallPlanner(
            lot=lot,
            reason=request.reason,
            as_of_date=as_of_date,
            occurred_at=occurred_at,
            lots=self._lots,
            orders=self._orders,
            rmas=self._rmas,
        )
        return planner.plan()

    def _commit(self, plan: _RecallPlan) -> None:
        """Apply ``plan`` atomically, then emit its outbox event."""
        if plan.movements:
            self._ledger.record_all(plan.movements)
        self._lots.apply(plan.lots)
        for refund in plan.refunds:
            self._credit.refund_all(refund.store_id, refund.charges)
        for order in plan.orders:
            self._orders.replace(order)
        for rma in plan.rmas:
            self._rmas.add(rma)
        recalled = self._lots.get(plan.result.lot_id)
        self._outbox.append(
            EVENT_LOT_RECALLED,
            entity_id=recalled.lot_id,
            dc_id=recalled.dc_id,
            sku_id=recalled.sku_id,
            quantity_each=plan.result.total_quarantined_each,
            amount=0,
        )


class _RecallPlanner:
    """Builds one :class:`_RecallPlan` without mutating any owner's state."""

    def __init__(
        self,
        *,
        lot: Lot,
        reason: str,
        as_of_date: str | None,
        occurred_at: str | None,
        lots: LotBook,
        orders: PurchaseOrderBook,
        rmas: RmaBook,
    ) -> None:
        self._lot = lot
        self._reason = reason
        self._as_of_date = as_of_date
        self._occurred_at = occurred_at
        self._lots = lots
        self._orders = orders
        self._rmas = rmas
        self._cause_ref = CauseRef(op="recall_lot", id=lot.lot_id)
        self._working: dict[str, Lot] = {lot.lot_id: lot}
        self._movements: list[MovementDraft] = []
        self._replacements: list[PurchaseOrder] = []
        self._refunds: list[_CreditRefund] = []

    # -- working lot versions -------------------------------------------

    def _current(self, lot_id: str) -> Lot:
        """Return the version of ``lot_id`` this plan has reached so far."""
        staged = self._working.get(lot_id)
        return self._lots.get(lot_id) if staged is None else staged

    def _stage(self, lot: Lot) -> Lot:
        """Record ``lot`` as this plan's current version and return it."""
        self._working[lot.lot_id] = lot
        return lot

    # -- planning -------------------------------------------------------

    def plan(self) -> _RecallPlan:
        """Plan the recall of ``self._lot`` in its four settlement steps."""
        quarantined_available = self._quarantine_available()
        quarantined_reserved, repicked, backordered = self._settle_reserved_pos()
        quarantined_store, rmas = self._quarantine_store_stock()
        self._stage(self._current(self._lot.lot_id).with_recalled())
        result = LotRecallResult(
            lot_id=self._lot.lot_id,
            quarantined_available_each=quarantined_available,
            quarantined_reserved_each=quarantined_reserved,
            quarantined_store_each=quarantined_store,
            in_transit_flagged_each=self._lot.in_transit_each,
            repicked_pos=tuple(repicked),
            backordered_pos=tuple(backordered),
            recall_rmas=tuple(rma.rma_id for rma in rmas),
        )
        return _RecallPlan(
            movements=tuple(self._movements),
            lots=tuple(self._working.values()),
            orders=tuple(self._replacements),
            refunds=tuple(self._refunds),
            rmas=tuple(rmas),
            result=result,
        )

    def _quarantine_available(self) -> int:
        """Move the lot's available stock at its DC into quarantine."""
        lot = self._current(self._lot.lot_id)
        quantity_each = lot.available_each
        if quantity_each <= 0:
            return 0
        self._movements.append(
            MovementDraft(
                movement_id=recall_available_movement_id(self._lot.lot_id),
                from_bucket=dc_available_bucket(self._lot.dc_id),
                to_bucket=dc_quarantine_bucket(self._lot.dc_id),
                sku_id=self._lot.sku_id,
                quantity_each=quantity_each,
                occurred_at=self._occurred_at,
                cause_ref=self._cause_ref,
            )
        )
        self._stage(lot.with_available_quarantined(quantity_each))
        return quantity_each

    def _settle_reserved_pos(self) -> tuple[int, list[str], list[str]]:
        """Quarantine every reserved FEFO PO's recalled stock, then re-pick or backorder."""
        quarantined = 0
        repicked: list[str] = []
        backordered: list[str] = []
        for order in self._reserved_pos_holding_lot():
            recalled_each = lot_reservation_each(order, self._lot.lot_id)
            quarantined += self._quarantine_reserved(order, recalled_each)
            kept = tuple(
                reservation
                for reservation in order.lot_reservations
                if reservation.lot_id != self._lot.lot_id
                and reservation.quantity_each > 0
            )
            repick = plan_fefo(self._repick_candidates(), recalled_each)
            if repick is None:
                self._release_allocations(order, kept)
                self._replacements.append(order.with_backordered())
                self._refunds.append(
                    _CreditRefund(
                        store_id=order.store_id, charges=order.credit_charges
                    )
                )
                backordered.append(order.po_id)
                continue
            self._reserve_repick(order, repick)
            self._replacements.append(
                order.with_lot_reservations(_merged_reservations(kept, repick))
            )
            repicked.append(order.po_id)
        return quarantined, repicked, backordered

    def _reserved_pos_holding_lot(self) -> tuple[PurchaseOrder, ...]:
        """Return every ``RESERVED`` FEFO PO holding this lot, ordered by id."""
        return tuple(
            sorted(
                (
                    order
                    for order in self._orders.reserved_orders_at(
                        self._lot.dc_id, self._lot.sku_id
                    )
                    if order.status == PO_STATUS_RESERVED
                    and lot_reservation_each(order, self._lot.lot_id) > 0
                ),
                key=lambda order: order.po_id,
            )
        )

    def _quarantine_reserved(
        self, order: PurchaseOrder, quantity_each: int
    ) -> int:
        """Move ``quantity_each`` of the recalled lot's reservation into quarantine."""
        self._movements.append(
            MovementDraft(
                movement_id=recall_reserved_movement_id(
                    self._lot.lot_id, order.po_id
                ),
                from_bucket=dc_reserved_bucket(order.dc_id),
                to_bucket=dc_quarantine_bucket(order.dc_id),
                sku_id=self._lot.sku_id,
                quantity_each=quantity_each,
                occurred_at=self._occurred_at,
                cause_ref=self._cause_ref,
            )
        )
        self._stage(
            self._current(self._lot.lot_id).with_reserved_quarantined(
                quantity_each
            )
        )
        return quantity_each

    def _repick_candidates(self) -> tuple[Lot, ...]:
        """Return the other eligible ``ACTIVE`` lots of this ``(dc_id, sku_id)``, FEFO order."""
        candidates: list[Lot] = []
        for candidate in self._lots.lots_at(
            self._lot.dc_id, self._lot.sku_id, self._as_of_date
        ):
            if candidate.lot_id == self._lot.lot_id:
                continue
            effective = self._current(candidate.lot_id)
            if not effective.is_recalled and effective.available_each > 0:
                candidates.append(effective)
        return tuple(candidates)

    def _reserve_repick(
        self, order: PurchaseOrder, allocations: Sequence[LotAllocation]
    ) -> None:
        """Reserve each re-picked allocation from ``AVAILABLE`` into ``RESERVED``."""
        for index, allocation in enumerate(allocations):
            self._movements.append(
                MovementDraft(
                    movement_id=recall_repick_movement_id(
                        self._lot.lot_id, order.po_id, index
                    ),
                    from_bucket=dc_available_bucket(order.dc_id),
                    to_bucket=dc_reserved_bucket(order.dc_id),
                    sku_id=self._lot.sku_id,
                    quantity_each=allocation.quantity_each,
                    occurred_at=self._occurred_at,
                    cause_ref=self._cause_ref,
                )
            )
            self._stage(
                self._current(allocation.lot_id).with_reserved(
                    allocation.quantity_each
                )
            )

    def _release_allocations(
        self,
        order: PurchaseOrder,
        kept: Sequence[LotReservation],
    ) -> None:
        """Return ``order``'s remaining lot allocations to ``AVAILABLE``."""
        for index, reservation in enumerate(kept):
            self._movements.append(
                MovementDraft(
                    movement_id=recall_release_movement_id(
                        self._lot.lot_id, order.po_id, index
                    ),
                    from_bucket=dc_reserved_bucket(order.dc_id),
                    to_bucket=dc_available_bucket(order.dc_id),
                    sku_id=self._lot.sku_id,
                    quantity_each=reservation.quantity_each,
                    occurred_at=self._occurred_at,
                    cause_ref=self._cause_ref,
                )
            )
            self._stage(
                self._current(reservation.lot_id).with_released(
                    reservation.quantity_each
                )
            )

    def _quarantine_store_stock(self) -> tuple[int, list[Rma]]:
        """Quarantine every store's on-hand stock of the lot and open a recall RMA."""
        quarantined = 0
        rmas: list[Rma] = []
        balances = self._current(self._lot.lot_id).store_balances
        for balance in balances:
            if balance.quantity_each <= 0:
                continue
            rma_id = recall_rma_id(self._lot.lot_id, balance.store_id)
            if self._rmas.has(rma_id):
                raise DomainError(
                    "CONFLICT", f"RMA '{rma_id}' already exists."
                )
            self._movements.append(
                MovementDraft(
                    movement_id=recall_store_movement_id(
                        self._lot.lot_id, balance.store_id
                    ),
                    from_bucket=store_on_hand_bucket(balance.store_id),
                    to_bucket=dc_quarantine_bucket(self._lot.dc_id),
                    sku_id=self._lot.sku_id,
                    quantity_each=balance.quantity_each,
                    occurred_at=self._occurred_at,
                    cause_ref=self._cause_ref,
                )
            )
            self._stage(
                self._current(self._lot.lot_id).with_store_quarantined(
                    balance.store_id, balance.quantity_each
                )
            )
            quarantined += balance.quantity_each
            rmas.append(
                Rma(
                    rma_id=rma_id,
                    store_id=balance.store_id,
                    dc_id=self._lot.dc_id,
                    sku_id=self._lot.sku_id,
                    quantity_each=balance.quantity_each,
                    total_credit=0,
                    reason=self._reason,
                    status=RMA_STATUS_IN_QUARANTINE,
                )
            )
        return quarantined, rmas
