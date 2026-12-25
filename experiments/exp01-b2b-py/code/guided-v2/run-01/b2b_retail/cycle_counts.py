"""Physical cycle counts reconciled against the ledger of one DC location.

A cycle count reports how many EACH of one SKU are physically on hand at a DC.
The expected figure is the materialized ``DC:<dc>:AVAILABLE`` plus
``DC:<dc>:RESERVED`` balance (each floored at zero) and the variance is
``counted - expected``:

* **no variance** -- nothing moves and no outbox event is appended;
* **gain** -- the surplus arrives from the external adjustment bucket
  (``EXTERNAL_ADJUSTMENT`` -> ``DC:<dc>:AVAILABLE``);
* **loss** -- the shortage is absorbed by available stock first
  (``DC:<dc>:AVAILABLE`` -> ``EXTERNAL_ADJUSTMENT``, taking the newest-expiry
  lots with it, in ``(expiry_date, lot_id)`` order) and then by the DC's
  reserved stock (``DC:<dc>:RESERVED`` -> ``EXTERNAL_ADJUSTMENT``), which is
  freed by shortening the newest active ``RESERVED`` purchase orders holding
  that SKU first: each shortened order gives back the credit of the quantity
  it loses, is recosted and becomes ``SHORT_PICKED``.

Because a cycle count is how an operator *discovers* a discrepancy, it is
deliberately allowed on a frozen ``(dc_id, sku_id)`` pair.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .business_clock import BusinessClock
from .credit import CreditBook, CreditCharge, charge_delta
from .currency import base_charges
from .errors import DomainError
from .ledger import (
    EXTERNAL_ADJUSTMENT_BUCKET,
    MovementDraft,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .lots import Lot, LotBook
from .master_data import MasterDataCatalog
from .models import CauseRef
from .outbox import EVENT_CYCLE_COUNT_ADJUSTED, EventOutbox
from .purchase_orders import (
    LotReservation,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    credit_charges_for,
    order_cost,
    trailing_supplier_each,
)
from .validation import optional_iso_date, require_int, require_non_empty_str


def cycle_count_movement_id(count_id: str, leg: str) -> str:
    """Return the deterministic ledger movement id of one cycle-count leg.

    ``count_id`` is unique, so the ``(count_id, leg)`` pair identifies each of
    the three legs (``GAIN``, ``AVAILABLE``, ``RESERVED``) of one count.
    """
    return f"CYCLE:{count_id}:{leg}"


@dataclass(frozen=True)
class CycleCountRequest:
    """Validated ``submit_cycle_count`` request fields.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    count_id: str
    dc_id: str
    sku_id: str
    counted_each: int
    occurred_at: str | None = None


@dataclass(frozen=True)
class ShortPickedPo:
    """One purchase order a cycle-count loss shortened, and its credit refund."""

    po_id: str
    shorted_each: int
    refunded_credit: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "shorted_each": self.shorted_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class CycleCountResult:
    """Outcome of one succeeded ``submit_cycle_count``."""

    count_id: str
    dc_id: str
    sku_id: str
    expected_each: int
    counted_each: int
    variance_each: int
    short_picked_pos: tuple[ShortPickedPo, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "count_id": self.count_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expected_each": self.expected_each,
            "counted_each": self.counted_each,
            "variance_each": self.variance_each,
            "short_picked_pos": [po.as_dict() for po in self.short_picked_pos],
        }


class CycleCountBook:
    """Per-instance registry of submitted cycle counts, keyed by ``count_id``."""

    def __init__(self) -> None:
        self._counts: dict[str, CycleCountResult] = {}

    def has(self, count_id: str) -> bool:
        return count_id in self._counts

    def add(self, result: CycleCountResult) -> CycleCountResult:
        """Record one submitted count, rejecting a reused ``count_id``."""
        if result.count_id in self._counts:
            raise DomainError(
                "CONFLICT", f"Cycle count '{result.count_id}' already exists."
            )
        self._counts[result.count_id] = result
        return result


@dataclass(frozen=True)
class _PoShortage:
    """Everything one short-picked purchase order will change.

    ``order`` is the ``SHORT_PICKED`` replacement version (already recosted and
    re-charged for what remains), ``refunds`` the per-supplier credit to give
    back for the quantity it lost.
    """

    order: PurchaseOrder
    shorted_each: int
    refunds: tuple[CreditCharge, ...]


@dataclass(frozen=True)
class _AdjustmentPlan:
    """Everything one cycle-count adjustment will change, before any mutation."""

    movements: tuple[MovementDraft, ...] = ()
    lots: tuple[Lot, ...] = ()
    shortages: tuple[_PoShortage, ...] = ()


def _shortened_lines(
    lines: tuple[PurchaseOrderLine, ...], sku_id: str, shorted_each: int
) -> tuple[PurchaseOrderLine, ...]:
    """Return ``lines`` with ``shorted_each`` taken off ``sku_id``'s line.

    The reduction consumes the line's per-supplier shares from the front
    (``trailing_supplier_each``), exactly like an amendment, and a line left
    with nothing ordered loses its line.
    """
    shortened: list[PurchaseOrderLine] = []
    for line in lines:
        if line.sku_id == sku_id:
            line = replace(
                line,
                supplier_each=trailing_supplier_each(
                    line.supplier_each, shorted_each
                ),
            )
        if line.quantity_each > 0:
            shortened.append(line)
    return tuple(shortened)


def parse_cycle_count(request: dict[str, Any]) -> CycleCountRequest:
    """Validate the fields of a ``submit_cycle_count`` request (registration aside)."""
    return CycleCountRequest(
        count_id=require_non_empty_str(request, "count_id"),
        dc_id=require_non_empty_str(request, "dc_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        counted_each=require_int(request, "counted_each", minimum=0),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class CycleCountService:
    """Reconciles counted DC stock, adjusting balances, lots and reservations."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        lots: LotBook,
        book: CycleCountBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._lots = lots
        self._book = book
        self._clock = clock
        self._outbox = outbox

    def submit(self, request: CycleCountRequest) -> CycleCountResult:
        """Reconcile one count: adjust balances, lots and reservations atomically."""
        if self._book.has(request.count_id):
            raise DomainError(
                "CONFLICT", f"Cycle count '{request.count_id}' already exists."
            )
        self._catalog.get_dc(request.dc_id)
        sku = self._catalog.get_sku(request.sku_id)
        available = self._ledger.balance(
            dc_available_bucket(request.dc_id), sku.sku_id
        )
        reserved = self._ledger.balance(
            dc_reserved_bucket(request.dc_id), sku.sku_id
        )
        expected_each = max(0, available) + max(0, reserved)
        variance_each = request.counted_each - expected_each
        plan = self._plan(request, sku.sku_id, available, variance_each)
        short_picked_pos = self._commit(plan)
        if variance_each != 0:
            self._outbox.append(
                EVENT_CYCLE_COUNT_ADJUSTED,
                entity_id=request.count_id,
                store_id=None,
                dc_id=request.dc_id,
                sku_id=sku.sku_id,
                quantity_each=abs(variance_each),
                amount=0,
            )
        return self._book.add(
            CycleCountResult(
                count_id=request.count_id,
                dc_id=request.dc_id,
                sku_id=sku.sku_id,
                expected_each=expected_each,
                counted_each=request.counted_each,
                variance_each=variance_each,
                short_picked_pos=short_picked_pos,
            )
        )

    def _occurred_at(self, request: CycleCountRequest) -> str | None:
        """Return the business date the count's movements are booked at."""
        return self._clock.date_or_clock(request.occurred_at)

    @staticmethod
    def _cause_ref(request: CycleCountRequest) -> CauseRef:
        """Return the cause every movement of ``request`` shares."""
        return CauseRef(op="submit_cycle_count", id=request.count_id)

    # -- planning -------------------------------------------------------

    def _plan(
        self,
        request: CycleCountRequest,
        sku_id: str,
        available_each: int,
        variance_each: int,
    ) -> _AdjustmentPlan:
        """Compute the whole adjustment of one count before touching any state."""
        if variance_each > 0:
            return _AdjustmentPlan(
                movements=(
                    MovementDraft(
                        movement_id=cycle_count_movement_id(
                            request.count_id, "GAIN"
                        ),
                        from_bucket=EXTERNAL_ADJUSTMENT_BUCKET,
                        to_bucket=dc_available_bucket(request.dc_id),
                        sku_id=sku_id,
                        quantity_each=variance_each,
                        occurred_at=self._occurred_at(request),
                        cause_ref=self._cause_ref(request),
                    ),
                )
            )
        if variance_each < 0:
            return self._plan_loss(
                request, sku_id, available_each, -variance_each
            )
        return _AdjustmentPlan()

    def _plan_loss(
        self,
        request: CycleCountRequest,
        sku_id: str,
        available_each: int,
        loss_each: int,
    ) -> _AdjustmentPlan:
        """Absorb ``loss_each`` with available stock first, then reservations."""
        movements: list[MovementDraft] = []
        available_removed: dict[str, int] = {}
        reserved_removed: dict[str, int] = {}
        take_avail = min(max(0, available_each), loss_each)
        if take_avail > 0:
            movements.append(
                MovementDraft(
                    movement_id=cycle_count_movement_id(
                        request.count_id, "AVAILABLE"
                    ),
                    from_bucket=dc_available_bucket(request.dc_id),
                    to_bucket=EXTERNAL_ADJUSTMENT_BUCKET,
                    sku_id=sku_id,
                    quantity_each=take_avail,
                    occurred_at=self._occurred_at(request),
                    cause_ref=self._cause_ref(request),
                )
            )
            self._available_lot_takes(
                request.dc_id, sku_id, take_avail, available_removed
            )
        remaining_loss = loss_each - take_avail
        shortages: list[_PoShortage] = []
        reserved_total = 0
        if remaining_loss > 0:
            for order in reversed(
                self._orders.reserved_orders_at(request.dc_id, sku_id)
            ):
                if remaining_loss <= 0:
                    break
                shortage = self._shorten_order(
                    order, sku_id, remaining_loss, reserved_removed
                )
                if shortage is None:
                    continue
                shortages.append(shortage)
                reserved_total += shortage.shorted_each
                remaining_loss -= shortage.shorted_each
        if reserved_total > 0:
            movements.append(
                MovementDraft(
                    movement_id=cycle_count_movement_id(
                        request.count_id, "RESERVED"
                    ),
                    from_bucket=dc_reserved_bucket(request.dc_id),
                    to_bucket=EXTERNAL_ADJUSTMENT_BUCKET,
                    sku_id=sku_id,
                    quantity_each=reserved_total,
                    occurred_at=self._occurred_at(request),
                    cause_ref=self._cause_ref(request),
                )
            )
        return _AdjustmentPlan(
            movements=tuple(movements),
            lots=self._changed_lots(available_removed, reserved_removed),
            shortages=tuple(shortages),
        )

    def _available_lot_takes(
        self,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        available_removed: dict[str, int],
    ) -> None:
        """Accumulate writing ``quantity_each`` off the newest-expiry lots first."""
        remaining = quantity_each
        for lot in self._lots.lots_at(dc_id, sku_id):
            if remaining <= 0:
                break
            take = min(lot.available_each, remaining)
            if take <= 0:
                continue
            available_removed[lot.lot_id] = (
                available_removed.get(lot.lot_id, 0) + take
            )
            remaining -= take

    def _shorten_order(
        self,
        order: PurchaseOrder,
        sku_id: str,
        remaining_loss: int,
        reserved_removed: dict[str, int],
    ) -> _PoShortage | None:
        """Plan shortening ``order`` by the loss it can absorb, or ``None``."""
        line = next(
            (
                candidate
                for candidate in order.lines
                if candidate.sku_id == sku_id and candidate.quantity_each > 0
            ),
            None,
        )
        if line is None:
            return None
        shorted = min(line.quantity_each, remaining_loss)
        new_lines = _shortened_lines(order.lines, line.sku_id, shorted)
        new_charges = base_charges(
            credit_charges_for(new_lines), order.pricing.fx_rate_ppm
        )
        short_picked = order.with_short_picked(
            lines=new_lines,
            pricing=order.pricing.with_original_total(order_cost(new_lines)),
            credit_charges=new_charges,
            lot_reservations=self._shortened_lot_reservations(
                order, shorted, reserved_removed
            ),
        )
        return _PoShortage(
            order=short_picked,
            shorted_each=shorted,
            refunds=charge_delta(order.credit_charges, new_charges),
        )

    def _shortened_lot_reservations(
        self,
        order: PurchaseOrder,
        shorted_each: int,
        reserved_removed: dict[str, int],
    ) -> tuple[LotReservation, ...]:
        """Return ``order``'s lot reservations with ``shorted_each`` taken off
        the last-consumed lots first."""
        remaining = shorted_each
        kept: list[LotReservation] = []
        for reservation in reversed(order.lot_reservations):
            take = min(reservation.quantity_each, remaining) if remaining > 0 else 0
            remaining -= take
            if take > 0:
                reserved_removed[reservation.lot_id] = (
                    reserved_removed.get(reservation.lot_id, 0) + take
                )
            left = reservation.quantity_each - take
            if left > 0:
                kept.append(
                    LotReservation(lot_id=reservation.lot_id, quantity_each=left)
                )
        kept.reverse()
        return tuple(kept)

    def _changed_lots(
        self,
        available_removed: dict[str, int],
        reserved_removed: dict[str, int],
    ) -> tuple[Lot, ...]:
        """Return the lot versions writing off both removal kinds per lot."""
        lots: list[Lot] = []
        for lot_id in dict.fromkeys((*available_removed, *reserved_removed)):
            lot = self._lots.get(lot_id)
            if lot_id in available_removed:
                lot = lot.with_available_removed(available_removed[lot_id])
            if lot_id in reserved_removed:
                lot = lot.with_reserved_removed(reserved_removed[lot_id])
            lots.append(lot)
        return tuple(lots)

    # -- committing -----------------------------------------------------

    def _commit(
        self, plan: _AdjustmentPlan
    ) -> tuple[ShortPickedPo, ...]:
        """Apply ``plan``; return the short-picked orders in shortening order."""
        if plan.movements:
            self._ledger.record_all(plan.movements)
        for lot in plan.lots:
            self._lots.replace(lot)
        short_picked: list[ShortPickedPo] = []
        for shortage in plan.shortages:
            refunded = self._credit.refund_all(
                shortage.order.store_id, shortage.refunds
            )
            self._orders.replace(shortage.order)
            short_picked.append(
                ShortPickedPo(
                    po_id=shortage.order.po_id,
                    shorted_each=shortage.shorted_each,
                    refunded_credit=refunded,
                )
            )
        return tuple(short_picked)
