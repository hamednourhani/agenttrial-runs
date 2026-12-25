"""Physical cycle count reconciliation against DC stock, lots and reservations.

A cycle count compares what a distribution centre physically holds with the
materialized stock the ledger projects for one `(dc_id, sku_id)`. A gain is
stocked in from the external adjustment bucket and a loss is written off to it;
a loss that available stock cannot absorb shortens the newest active
reservations, cutting their PO lines, refunding the vendor credit they charged
and parking those POs `SHORT_PICKED`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from b2b_retail.credit import CreditBook
from b2b_retail.errors import duplicate_id
from b2b_retail.ledger import (
    MovementMeta,
    MovementStamp,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from b2b_retail.lots import LotBook, allocate_fefo
from b2b_retail.master_data import MasterData
from b2b_retail.outbox import EVENT_CYCLE_COUNT_ADJUSTED, EventOutbox
from b2b_retail.replenishment import (
    PO_STATUS_SHORT_PICKED,
    PoLine,
    PurchaseOrder,
    PurchaseOrderBook,
    base_charges,
    charge_reductions,
    line_quantity_each,
    lines_original_cost,
    supplier_charges,
)


@dataclass(frozen=True)
class CycleCountDraft:
    """A shape-validated `submit_cycle_count` request, before any business rule."""

    count_id: str
    dc_id: str
    sku_id: str
    counted_each: int


@dataclass(frozen=True)
class ShortPick:
    """One reserved PO a cycle count loss shortened, and the credit it refunded."""

    po_id: str
    shorted_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "shorted_each": self.shorted_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class CycleCountResult:
    """The immutable outcome of one submitted cycle count."""

    count_id: str
    dc_id: str
    sku_id: str
    expected_each: int
    counted_each: int
    variance_each: int
    short_picked_pos: tuple[ShortPick, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "count_id": self.count_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "expected_each": self.expected_each,
            "counted_each": self.counted_each,
            "variance_each": self.variance_each,
            "short_picked_pos": [
                short_pick.to_dict() for short_pick in self.short_picked_pos
            ],
        }


class CycleCountBook:
    """Owns the submitted cycle count ids; one instance per system."""

    def __init__(self) -> None:
        self._count_ids: set[str] = set()

    def exists(self, count_id: str) -> bool:
        """Report whether a count id has already been submitted."""
        return count_id in self._count_ids

    def add(self, count_id: str) -> str:
        """Remember a submitted count id, rejecting a repeat."""
        if count_id in self._count_ids:
            raise duplicate_id("cycle_count", count_id)
        self._count_ids.add(count_id)
        return count_id


class CycleCountService:
    """Reconciles physical counts, adjusting stock, lots and reservations.

    A count is a location-level correction, so it is allowed on a location that
    reconciliation has frozen: it is precisely how physical reality is put back
    into the projection.
    """

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        lots: LotBook,
        counts: CycleCountBook,
        outbox: EventOutbox,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._lots = lots
        self._counts = counts
        self._outbox = outbox

    def submit(
        self, draft: CycleCountDraft, *, stamp: MovementStamp
    ) -> CycleCountResult:
        """Apply one physical count to stock, lots and active reservations."""
        if self._counts.exists(draft.count_id):
            raise duplicate_id("cycle_count", draft.count_id)
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        dc_id, sku_id = dc.dc_id, sku.sku_id
        expected_each = self._available_each(dc_id, sku_id) + self._reserved_each(
            dc_id, sku_id
        )
        variance_each = draft.counted_each - expected_each
        short_picks: tuple[ShortPick, ...] = ()
        if variance_each > 0:
            self._ledger.record_adjustment_gain(
                dc_id,
                sku_id,
                variance_each,
                meta=stamp.for_entity(draft.count_id),
            )
        elif variance_each < 0:
            short_picks = self._apply_loss(
                dc_id,
                sku_id,
                -variance_each,
                self._available_each(dc_id, sku_id),
                stamp.for_entity(draft.count_id),
            )
        self._counts.add(draft.count_id)
        # A count that agrees with the projection corrects nothing, so it moves
        # no stock and publishes no event.
        if variance_each != 0:
            self._outbox.append(
                event_type=EVENT_CYCLE_COUNT_ADJUSTED,
                entity_id=draft.count_id,
                store_id=None,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=abs(variance_each),
                amount=0,
            )
        return CycleCountResult(
            count_id=draft.count_id,
            dc_id=dc_id,
            sku_id=sku_id,
            expected_each=expected_each,
            counted_each=draft.counted_each,
            variance_each=variance_each,
            short_picked_pos=short_picks,
        )

    # -- internals ---------------------------------------------------------
    def _apply_loss(
        self,
        dc_id: str,
        sku_id: str,
        loss_each: int,
        available_each: int,
        meta: MovementMeta,
    ) -> tuple[ShortPick, ...]:
        """Write a loss off available stock first, then the reserved stock left.

        Available stock and its lots absorb as much as they can; only what is
        still missing after that is taken from reservations, and then only from
        their newest POs first.
        """
        take_available = min(available_each, loss_each)
        remaining_loss = loss_each - take_available
        plans = self._short_pick_plans(dc_id, sku_id, remaining_loss)
        self._ledger.record_adjustment_loss(
            dc_id, sku_id, take_available, remaining_loss, meta=meta
        )
        self._reduce_lots(dc_id, sku_id, take_available)
        return tuple(
            self._apply_short_pick(order, sku_id, shorted_each)
            for order, shorted_each in plans
        )

    def _short_pick_plans(
        self, dc_id: str, sku_id: str, remaining_loss: int
    ) -> tuple[tuple[PurchaseOrder, int], ...]:
        """Plan which reserved POs a shortfall cuts, newest reservation first."""
        plans: list[tuple[PurchaseOrder, int]] = []
        for order in self._orders.reserved_with_sku_newest_first(dc_id, sku_id):
            if remaining_loss <= 0:
                break
            shorted_each = min(line_quantity_each(order.lines, sku_id), remaining_loss)
            if shorted_each <= 0:
                continue
            plans.append((order, shorted_each))
            remaining_loss -= shorted_each
        return tuple(plans)

    def _apply_short_pick(
        self, order: PurchaseOrder, sku_id: str, shorted_each: int
    ) -> ShortPick:
        """Cut one PO's line, refund what it charged and park it `SHORT_PICKED`."""
        new_lines = _shortened_lines(order.lines, sku_id, shorted_each)
        # Re-price the surviving lines in the PO's own currency and convert with
        # the rate it locked, exactly as an amendment does, so the refund
        # reverses what the shortened lines actually charged.
        new_original_cost = lines_original_cost(new_lines)
        new_charges = base_charges(
            supplier_charges(new_lines), order.money.fx_rate_ppm
        )
        refunded_credit = self._credit.refund_all(
            order.store_id,
            charge_reductions(order.credit_charges, new_charges),
        )
        if self._lots.has_po_allocations(order.po_id):
            self._lots.short_pick_po_allocations(order.po_id, shorted_each)
        self._orders.replace(
            replace(
                order,
                status=PO_STATUS_SHORT_PICKED,
                lines=new_lines,
                total_cost=order.money.base_amount(new_original_cost),
                original_total_cost=new_original_cost,
                credit_charges=new_charges,
            )
        )
        return ShortPick(
            po_id=order.po_id,
            shorted_each=shorted_each,
            refunded_credit=refunded_credit,
        )

    def _reduce_lots(self, dc_id: str, sku_id: str, quantity_each: int) -> None:
        """Write `quantity_each` off the nearest-expiry lots at the location.

        `allocate_fefo` owns the `(expiry_date, lot_id)` order, so the lots a
        count writes off are the very lots a reservation would have consumed
        first.
        """
        lots = self._lots.lots_at(dc_id, sku_id)
        for allocation in allocate_fefo(lots, quantity_each):
            lot = self._lots.require(allocation.lot_id)
            self._lots.replace(
                replace(
                    lot,
                    available_each=lot.available_each - allocation.quantity_each,
                )
            )

    def _available_each(self, dc_id: str, sku_id: str) -> int:
        """Return the materialized available stock a count may rely on."""
        return max(0, self._ledger.balance(dc_available_bucket(dc_id), sku_id))

    def _reserved_each(self, dc_id: str, sku_id: str) -> int:
        """Return the materialized reserved stock a count may rely on."""
        return max(0, self._ledger.balance(dc_reserved_bucket(dc_id), sku_id))


def _shortened_lines(
    lines: Sequence[PoLine], sku_id: str, shorted_each: int
) -> tuple[PoLine, ...]:
    """Cut `shorted_each` off the lines carrying `sku_id`, keeping line order.

    A line a cut empties is dropped, exactly as an amendment drops it, so a
    serialized PO never reports a zero-quantity line and any supplier split on
    the SKU refunds each supplier's own bucket.
    """
    remaining = shorted_each
    shortened: list[PoLine] = []
    for line in lines:
        cut = min(line.quantity_each, remaining) if line.sku_id == sku_id else 0
        remaining -= cut
        quantity_each = line.quantity_each - cut
        if quantity_each > 0:
            shortened.append(replace(line, quantity_each=quantity_each))
    return tuple(shortened)
