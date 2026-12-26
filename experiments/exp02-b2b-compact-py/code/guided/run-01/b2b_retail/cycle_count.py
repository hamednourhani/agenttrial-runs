"""Physical cycle count reconciliation for one `(dc_id, sku_id)` location.

A count compares the materialized `DC:<dc_id>:AVAILABLE` + `DC:<dc_id>:RESERVED`
balances with the physically counted quantity and books the difference against
the external `EXTERNAL_ADJUSTMENT` bucket. A gain adds available stock; a loss
first consumes available stock (and its FEFO lots) and, when the loss exceeds
available stock, shortens the newest active `RESERVED` POs at that location,
refunding each shortened PO's own `(store, supplier)` credit bucket.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .contract import ERROR_CONFLICT, DomainError, Handler, Request
from .credit import CreditRegistry
from .ledger import (
    EXTERNAL_ADJUSTMENT,
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .lots import LotRegistry
from .master_data import MasterData
from .outbox import EVENT_CYCLE_COUNT_ADJUSTED, EventOutbox
from .replenishment import ReplenishmentService
from .validation import require_non_negative_int, require_text


@dataclass(frozen=True)
class ShortPickedPo:
    """One `RESERVED` PO shortened to cover part of a cycle-count loss."""

    po_id: str
    shorted_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "shorted_each": self.shorted_each,
            "refunded_credit": self.refunded_credit,
        }


class CycleCountService:
    """Physical counts reconciled against DC available and reserved stock."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        lots: LotRegistry,
        replenishment: ReplenishmentService,
        credit: CreditRegistry,
        outbox: EventOutbox,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._lots = lots
        self._replenishment = replenishment
        self._credit = credit
        self._outbox = outbox
        self._count_ids: set[str] = set()

    def submit_cycle_count(
        self,
        *,
        count_id: str,
        dc_id: str,
        sku_id: str,
        counted_each: int,
    ) -> dict[str, Any]:
        """Reconcile one count; allowed even when the location is frozen."""
        if count_id in self._count_ids:
            raise DomainError(
                ERROR_CONFLICT, f"Cycle count '{count_id}' already exists."
            )
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        available_each = max(0, self._ledger.balance(dc_available_bucket(dc_id), sku.sku_id))
        reserved_each = max(0, self._ledger.balance(dc_reserved_bucket(dc_id), sku.sku_id))
        expected_each = available_each + reserved_each
        variance_each = counted_each - expected_each

        short_picked: list[ShortPickedPo] = []
        if variance_each > 0:
            self._ledger.record(
                MovementRequest(
                    movement_id=f"CC:{count_id}:AVAILABLE",
                    from_bucket=EXTERNAL_ADJUSTMENT,
                    to_bucket=dc_available_bucket(dc_id),
                    sku_id=sku.sku_id,
                    quantity_each=variance_each,
                    cause_id=count_id,
                )
            )
        elif variance_each < 0:
            short_picked = self._apply_loss(
                count_id=count_id,
                dc_id=dc_id,
                sku_id=sku.sku_id,
                available_each=available_each,
                loss_each=-variance_each,
            )

        self._count_ids.add(count_id)
        if variance_each != 0:
            self._outbox.append(
                event_type=EVENT_CYCLE_COUNT_ADJUSTED,
                entity_id=count_id,
                store_id=None,
                dc_id=dc_id,
                sku_id=sku.sku_id,
                quantity_each=abs(variance_each),
                amount=0,
            )
        return {
            "count_id": count_id,
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "expected_each": expected_each,
            "counted_each": counted_each,
            "variance_each": variance_each,
            "short_picked_pos": [entry.to_dict() for entry in short_picked],
        }

    # --- loss handling ----------------------------------------------------

    def _apply_loss(
        self,
        *,
        count_id: str,
        dc_id: str,
        sku_id: str,
        available_each: int,
        loss_each: int,
    ) -> list[ShortPickedPo]:
        """Book a loss: available stock first, then the newest reserved POs."""
        take_available = min(available_each, loss_each)
        remaining_loss = loss_each - take_available
        movements: list[MovementRequest] = []
        if take_available > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"CC:{count_id}:AVAILABLE",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=EXTERNAL_ADJUSTMENT,
                    sku_id=sku_id,
                    quantity_each=take_available,
                    cause_id=count_id,
                )
            )
        if remaining_loss > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"CC:{count_id}:RESERVED",
                    from_bucket=dc_reserved_bucket(dc_id),
                    to_bucket=EXTERNAL_ADJUSTMENT,
                    sku_id=sku_id,
                    quantity_each=remaining_loss,
                    cause_id=count_id,
                )
            )
        plan = self._plan_short_picks(dc_id, sku_id, remaining_loss)
        # record_many is all-or-nothing, so a rejected loss moves nothing.
        self._ledger.record_many(movements)
        if take_available > 0:
            self._lots.write_off_available(dc_id, sku_id, take_available)
        return [self._short_pick(po_id, sku_id, shorted) for po_id, shorted in plan]

    def _plan_short_picks(
        self, dc_id: str, sku_id: str, remaining_loss: int
    ) -> list[tuple[str, int]]:
        """Which reserved PO lines absorb `remaining_loss`, newest PO first."""
        plan: list[tuple[str, int]] = []
        remaining = remaining_loss
        for po_id in self._replenishment.active_reserved_po_ids(dc_id, sku_id):
            if remaining <= 0:
                break
            shorted = min(self._replenishment.reserved_line_each(po_id, sku_id), remaining)
            if shorted <= 0:
                continue
            plan.append((po_id, shorted))
            remaining -= shorted
        return plan

    def _short_pick(self, po_id: str, sku_id: str, shorted_each: int) -> ShortPickedPo:
        """Apply one planned short pick: lots, credit refund, and PO state."""
        outcome = self._replenishment.short_pick_reserved_line(
            po_id, sku_id=sku_id, shorted_each=shorted_each
        )
        self._lots.short_pick_po_allocations(po_id, outcome.shorted_each)
        self._credit.reverse_for(outcome.order.store_id, outcome.refunds)
        return ShortPickedPo(
            po_id=po_id,
            shorted_each=outcome.shorted_each,
            refunded_credit=outcome.refunded_credit,
        )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every cycle-count id already submitted."""
        return copy.deepcopy({"count_ids": self._count_ids})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the submitted count ids with a fresh copy of `snapshot`."""
        self._count_ids = copy.deepcopy(snapshot["count_ids"])


# --- operation handlers ---------------------------------------------------


def _submit_cycle_count(service: CycleCountService, request: Request) -> dict[str, Any]:
    return service.submit_cycle_count(
        count_id=require_text(request.get("count_id"), "count_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        counted_each=require_non_negative_int(request.get("counted_each"), "counted_each"),
    )


def handlers(service: CycleCountService) -> dict[str, Handler]:
    return {"submit_cycle_count": lambda request: _submit_cycle_count(service, request)}
