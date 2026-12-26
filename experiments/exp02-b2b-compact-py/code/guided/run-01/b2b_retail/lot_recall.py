"""Whole-lot recall: quarantine every position and re-pick the POs it was holding.

`LotRecallService.recall_lot` is the one place a lot becomes `RECALLED`. It
quarantines the lot's DC available, reserved, and store on-hand quantities,
flags whatever is still in transit, re-picks (or backorders) every `RESERVED`
FEFO purchase order that lost recalled stock, and appends one `LOT_RECALLED`
outbox event. Every movement of the recall is gathered into a single
`StockLedger.record_many`, so a rejected recall leaves zero state behind.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable, Sequence

from .clock import BusinessClock
from .contract import (
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .ledger import (
    MovementRequest,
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
    LotRegistry,
    StoreHolding,
)
from .outbox import EVENT_LOT_RECALLED, EventOutbox
from .replenishment import (
    PO_STATUS_RESERVED,
    PurchaseOrder,
    ReplenishmentService,
)
from .rma import RmaService
from .validation import require_text

RECALL_RMA_PREFIX = "RCL"


@dataclass(frozen=True)
class _Repick:
    """A `RESERVED` FEFO PO whose recalled stock eligible lots can cover."""

    po_id: str
    lost_each: int
    allocations: tuple[LotAllocation, ...]


@dataclass(frozen=True)
class _Backorder:
    """A `RESERVED` FEFO PO that cannot be re-picked and must be backordered."""

    po_id: str
    order: PurchaseOrder
    lost_each: int
    released: tuple[LotAllocation, ...]


class _EligiblePool:
    """Simulated available stock of one DC SKU, consumed FEFO across one recall."""

    def __init__(self, lots: Iterable[Lot]) -> None:
        self._lots = tuple(lots)
        self._remaining: dict[str, int] = {
            lot.lot_id: lot.available_each for lot in self._lots
        }

    def take(self, quantity_each: int) -> tuple[LotAllocation, ...] | None:
        """Allocate `quantity_each` FEFO, or `None` when the pool cannot cover it."""
        if quantity_each <= 0:
            return ()
        if sum(self._remaining.values()) < quantity_each:
            return None
        allocations: list[LotAllocation] = []
        remaining = quantity_each
        for lot in self._lots:
            if remaining <= 0:
                break
            taken = min(self._remaining[lot.lot_id], remaining)
            if taken <= 0:
                continue
            allocations.append(
                LotAllocation(
                    lot_id=lot.lot_id,
                    expiry_date=lot.expiry_date,
                    quantity_each=taken,
                )
            )
            self._remaining[lot.lot_id] -= taken
            remaining -= taken
        return tuple(allocations)


class LotRecallService:
    """Quarantine a recalled lot everywhere and repair the POs it was holding."""

    def __init__(
        self,
        *,
        lots: LotRegistry,
        ledger: StockLedger,
        replenishment: ReplenishmentService,
        credit: CreditRegistry,
        rma: RmaService,
        outbox: EventOutbox,
        clock: BusinessClock,
    ) -> None:
        self._lots = lots
        self._ledger = ledger
        self._replenishment = replenishment
        self._credit = credit
        self._rma = rma
        self._outbox = outbox
        self._clock = clock

    def recall_lot(self, *, lot_id: str, reason: Any) -> dict[str, Any]:
        """Recall `lot_id`, quarantining its stock and repairing affected POs.

        Rejections keep the documented precedence: an unknown lot is
        `NOT_FOUND`, an already-recalled lot is `INVALID_STATE`, and only then is
        the required `reason` validated (`VALIDATION`), which is why the raw
        request value is validated here rather than by the request handler.
        """
        lot = self._lots.require_lot(lot_id)
        if lot.status == LOT_STATUS_RECALLED:
            raise DomainError(
                ERROR_INVALID_STATE, f"Lot '{lot_id}' is already recalled."
            )
        reason_text = require_text(reason, "reason")

        repicks, backorders = self._plan_reserved_pos(lot)
        store_holdings = tuple(
            holding for holding in lot.store_holdings if holding.quantity_each > 0
        )
        quarantined_available = lot.available_each
        quarantined_reserved = sum(
            entry.lost_each for entry in (*repicks, *backorders)
        )

        # One atomic batch: the recall never moves part of the lot.
        self._ledger.record_many(
            self._movements(
                lot,
                quarantined_available=quarantined_available,
                repicks=repicks,
                backorders=backorders,
                store_holdings=store_holdings,
            )
        )

        recalled = self._lots.mark_recalled(lot.lot_id)
        self._lots.quarantine_available(lot.lot_id)
        self._apply_repicks(lot, repicks)
        self._apply_backorders(lot, backorders)
        recall_rmas, quarantined_store = self._quarantine_stores(
            lot, store_holdings, reason_text
        )

        self._outbox.append(
            event_type=EVENT_LOT_RECALLED,
            entity_id=lot.lot_id,
            dc_id=lot.dc_id,
            sku_id=lot.sku_id,
            quantity_each=quarantined_available
            + quarantined_reserved
            + quarantined_store,
            amount=0,
        )
        return {
            "lot_id": lot.lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": quarantined_available,
            "quarantined_reserved_each": quarantined_reserved,
            "quarantined_store_each": quarantined_store,
            "in_transit_flagged_each": recalled.flagged_in_transit_each,
            "repicked_pos": [repick.po_id for repick in repicks],
            "backordered_pos": [backorder.po_id for backorder in backorders],
            "recall_rmas": recall_rmas,
        }

    # --- planning ---------------------------------------------------------

    def _plan_reserved_pos(self, lot: Lot) -> tuple[list[_Repick], list[_Backorder]]:
        """Decide, per `RESERVED` FEFO PO holding `lot`, re-pick or backorder."""
        pool = _EligiblePool(
            candidate
            for candidate in self._lots.available_lots(
                lot.dc_id, lot.sku_id, self._clock.now
            )
            if candidate.lot_id != lot.lot_id
        )
        repicks: list[_Repick] = []
        backorders: list[_Backorder] = []
        for po_id in self._lots.po_ids_holding_lot(lot.lot_id):
            order = self._replenishment.require_order(po_id)
            if order.status != PO_STATUS_RESERVED:
                continue
            lost_each = self._lots.allocated_each(po_id, lot.lot_id)
            if lost_each <= 0:
                continue
            replacement = pool.take(lost_each)
            if replacement is not None:
                repicks.append(_Repick(po_id, lost_each, replacement))
                continue
            backorders.append(
                _Backorder(
                    po_id,
                    order,
                    lost_each,
                    tuple(
                        allocation
                        for allocation in self._lots.po_allocations(po_id)
                        if allocation.lot_id != lot.lot_id
                    ),
                )
            )
        return repicks, backorders

    def _movements(
        self,
        lot: Lot,
        *,
        quarantined_available: int,
        repicks: Sequence[_Repick],
        backorders: Sequence[_Backorder],
        store_holdings: Sequence[StoreHolding],
    ) -> list[MovementRequest]:
        """Every ledger movement of one recall, in execution order."""
        dc_id = lot.dc_id
        movements: list[MovementRequest] = []
        if quarantined_available > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"LOT:{lot.lot_id}:RECALL_AVAILABLE",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=dc_quarantine_bucket(dc_id),
                    sku_id=lot.sku_id,
                    quantity_each=quarantined_available,
                    cause_id=lot.lot_id,
                )
            )
        for repick in repicks:
            movements.append(
                self._quarantine_reserved_movement(lot, repick.po_id, repick.lost_each)
            )
            movements.extend(
                MovementRequest(
                    movement_id=f"PO:{repick.po_id}:RECALL:{lot.lot_id}:{index}",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=dc_reserved_bucket(dc_id),
                    sku_id=lot.sku_id,
                    quantity_each=allocation.quantity_each,
                    cause_id=repick.po_id,
                )
                for index, allocation in enumerate(repick.allocations)
            )
        for backorder in backorders:
            movements.append(
                self._quarantine_reserved_movement(
                    lot, backorder.po_id, backorder.lost_each
                )
            )
            released_each = sum(
                allocation.quantity_each for allocation in backorder.released
            )
            if released_each > 0:
                movements.append(
                    MovementRequest(
                        movement_id=f"PO:{backorder.po_id}:RECALL_RELEASE:{lot.lot_id}",
                        from_bucket=dc_reserved_bucket(dc_id),
                        to_bucket=dc_available_bucket(dc_id),
                        sku_id=lot.sku_id,
                        quantity_each=released_each,
                        cause_id=backorder.po_id,
                    )
                )
        movements.extend(
            MovementRequest(
                movement_id=f"LOT:{lot.lot_id}:RECALL_STORE:{holding.store_id}",
                from_bucket=store_on_hand_bucket(holding.store_id),
                to_bucket=dc_quarantine_bucket(dc_id),
                sku_id=lot.sku_id,
                quantity_each=holding.quantity_each,
                cause_id=lot.lot_id,
            )
            for holding in store_holdings
        )
        return movements

    def _quarantine_reserved_movement(
        self, lot: Lot, po_id: str, quantity_each: int
    ) -> MovementRequest:
        """Move one PO's recalled reserved stock into the DC's quarantine."""
        return MovementRequest(
            movement_id=f"LOT:{lot.lot_id}:RECALL_RESERVED:{po_id}",
            from_bucket=dc_reserved_bucket(lot.dc_id),
            to_bucket=dc_quarantine_bucket(lot.dc_id),
            sku_id=lot.sku_id,
            quantity_each=quantity_each,
            cause_id=lot.lot_id,
        )

    # --- application ------------------------------------------------------

    def _apply_repicks(self, lot: Lot, repicks: Sequence[_Repick]) -> None:
        """Quarantine each PO's recalled stock and re-pick it from eligible lots."""
        for repick in repicks:
            self._lots.quarantine_reserved(lot.lot_id, repick.lost_each)
            for allocation in repick.allocations:
                self._lots.reserve_from(allocation.lot_id, allocation.quantity_each)
            self._lots.replace_po_allocations(
                repick.po_id,
                _merge_allocations(
                    self._lots.po_allocations(repick.po_id),
                    excluded_lot_id=lot.lot_id,
                    added=repick.allocations,
                ),
            )

    def _apply_backorders(self, lot: Lot, backorders: Sequence[_Backorder]) -> None:
        """Release an un-coverable PO's lots, refund its credit, and backorder it."""
        for backorder in backorders:
            self._lots.quarantine_reserved(lot.lot_id, backorder.lost_each)
            for allocation in backorder.released:
                self._lots.release_reserved(
                    allocation.lot_id, allocation.quantity_each
                )
            self._lots.replace_po_allocations(backorder.po_id, ())
            order = self._replenishment.mark_backordered_after_recall(backorder.po_id)
            # FX-locked refund: the exact base-currency bucket charges.
            self._credit.reverse_for(order.store_id, order.base_charges())

    def _quarantine_stores(
        self,
        lot: Lot,
        store_holdings: Sequence[StoreHolding],
        reason: str,
    ) -> tuple[list[str], int]:
        """Quarantine each store's holding and record its zero-credit recall RMA."""
        recall_rmas: list[str] = []
        quarantined_store = 0
        for holding in store_holdings:
            rma_id = f"{RECALL_RMA_PREFIX}-{lot.lot_id}-{holding.store_id}"
            self._rma.register_recall_rma(
                rma_id=rma_id,
                store_id=holding.store_id,
                dc_id=lot.dc_id,
                sku_id=lot.sku_id,
                quantity_each=holding.quantity_each,
                reason=reason,
            )
            recall_rmas.append(rma_id)
            quarantined_store += self._lots.quarantine_store_holding(
                lot.lot_id, holding.store_id
            )
        return recall_rmas, quarantined_store


def _merge_allocations(
    existing: Sequence[LotAllocation],
    *,
    excluded_lot_id: str,
    added: Sequence[LotAllocation],
) -> tuple[LotAllocation, ...]:
    """Swap one lot's allocation for the re-picked lots, keeping FEFO order.

    A lot that already holds reserved stock for the PO and is also re-picked is
    merged into a single allocation, so a PO never references one lot twice.
    """
    merged: dict[str, LotAllocation] = {}
    candidates = [
        allocation
        for allocation in (*existing, *added)
        if allocation.lot_id != excluded_lot_id
    ]
    for allocation in candidates:
        previous = merged.get(allocation.lot_id)
        merged[allocation.lot_id] = replace(
            allocation,
            quantity_each=allocation.quantity_each
            + (previous.quantity_each if previous is not None else 0),
        )
    return tuple(sorted(merged.values(), key=lambda a: (a.expiry_date, a.lot_id)))


# --- operation handlers ---------------------------------------------------


def _recall_lot_id(request: Request) -> str:
    """Read a recall's `lot_id`; a missing or blank id is an unknown-lot rejection."""
    value = request.get("lot_id")
    if type(value) is not str or not value.strip():
        raise DomainError(ERROR_NOT_FOUND, f"Lot {value!r} does not exist.")
    return value.strip()


def _recall_lot(service: LotRecallService, request: Request) -> dict[str, Any]:
    return service.recall_lot(
        lot_id=_recall_lot_id(request),
        reason=request.get("reason"),
    )


def handlers(service: LotRecallService) -> dict[str, Handler]:
    return {"recall_lot": lambda request: _recall_lot(service, request)}
