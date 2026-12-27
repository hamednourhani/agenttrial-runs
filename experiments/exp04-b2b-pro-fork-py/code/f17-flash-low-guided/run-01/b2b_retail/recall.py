"""Lot recall: quarantine recalled stock and repair or backorder FEFO POs."""

from __future__ import annotations

from typing import Any

from .clock import BusinessClock
from .contract import (
    ERROR_INVALID_STATE,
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
    LOT_STATUS_ACTIVE,
    LOT_STATUS_RECALLED,
    Lot,
    LotAllocation,
    LotRegistry,
    allocate_fefo,
    require_lot_id,
    select_available_lots,
)
from .outbox import EVENT_LOT_RECALLED, EventOutbox
from .replenishment import ReplenishmentService
from .rma import RmaService
from .validation import require_text


class RecallService:
    """Marks a lot recalled, quarantining its stock everywhere it is held."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        lots: LotRegistry,
        replenishment: ReplenishmentService,
        credit: CreditRegistry,
        rma: RmaService,
        outbox: EventOutbox,
        clock: BusinessClock,
    ) -> None:
        self._ledger = ledger
        self._lots = lots
        self._replenishment = replenishment
        self._credit = credit
        self._rma = rma
        self._outbox = outbox
        self._clock = clock

    def recall_lot(self, *, lot_id: str, reason: str) -> dict[str, Any]:
        target = self._lots.require_lot(lot_id)
        if target.status != LOT_STATUS_ACTIVE:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Lot '{lot_id}' is '{target.status}' and cannot be recalled again.",
            )

        working: dict[str, Lot] = {
            lot.lot_id: lot for lot in self._lots.all_lots()
        }
        changed: set[str] = {lot_id}
        movements: list[MovementRequest] = []
        allocation_updates: list[tuple[str, tuple[LotAllocation, ...] | None]] = []
        backordered_po_ids: list[str] = []
        credit_refunds: dict[str, dict[str, int]] = {}
        repicked_pos: list[str] = []
        backordered_pos: list[str] = []
        recall_rmas: list[str] = []
        rma_specs: list[tuple[str, str, int]] = []

        # 1. DC available stock of the recalled lot goes straight to quarantine.
        quarantined_available = working[lot_id].available_each
        if quarantined_available > 0:
            movements.append(
                MovementRequest(
                    movement_id=f"RECALL:{lot_id}:AVAILABLE",
                    from_bucket=dc_available_bucket(target.dc_id),
                    to_bucket=dc_quarantine_bucket(target.dc_id),
                    sku_id=target.sku_id,
                    quantity_each=quarantined_available,
                    cause_id=lot_id,
                )
            )
            working[lot_id] = working[lot_id].with_available_to_quarantine(
                quarantined_available
            )

        # 2. Undispatched RESERVED FEFO POs holding the recalled lot.
        as_of_date = self._clock.now
        quarantined_reserved = 0
        for po_id in sorted(self._replenishment.reserved_po_ids()):
            recalled_qty = self._lots.po_allocation_for_lot(po_id, lot_id)
            if recalled_qty <= 0:
                continue
            order = self._replenishment.require_order(po_id)
            allocations = self._lots.po_allocations(po_id)
            other = tuple(
                allocation
                for allocation in allocations
                if allocation.lot_id != lot_id
            )
            movements.append(
                MovementRequest(
                    movement_id=f"RECALL:{lot_id}:RESERVED:{po_id}",
                    from_bucket=dc_reserved_bucket(order.dc_id),
                    to_bucket=dc_quarantine_bucket(order.dc_id),
                    sku_id=target.sku_id,
                    quantity_each=recalled_qty,
                    cause_id=lot_id,
                )
            )
            working[lot_id] = working[lot_id].with_reserved_to_quarantine(
                recalled_qty
            )
            quarantined_reserved += recalled_qty

            candidates = tuple(
                lot
                for lot in select_available_lots(
                    working.values(), order.dc_id, target.sku_id, as_of_date
                )
                if lot.lot_id != lot_id
            )
            new_allocations = allocate_fefo(candidates, recalled_qty)
            if sum(a.quantity_each for a in new_allocations) == recalled_qty:
                for index, allocation in enumerate(new_allocations):
                    movements.append(
                        MovementRequest(
                            movement_id=f"RECALL:{lot_id}:REPICK:{po_id}:{index}",
                            from_bucket=dc_available_bucket(order.dc_id),
                            to_bucket=dc_reserved_bucket(order.dc_id),
                            sku_id=target.sku_id,
                            quantity_each=allocation.quantity_each,
                            cause_id=po_id,
                        )
                    )
                    working[allocation.lot_id] = working[
                        allocation.lot_id
                    ].with_available_to_reserved(allocation.quantity_each)
                    changed.add(allocation.lot_id)
                combined = _merge_allocations(other + tuple(new_allocations))
                allocation_updates.append((po_id, combined))
                repicked_pos.append(po_id)
            else:
                # Not enough eligible stock: unwind the rest of the PO.
                for index, allocation in enumerate(other):
                    movements.append(
                        MovementRequest(
                            movement_id=f"RECALL:{lot_id}:RELEASE:{po_id}:{index}",
                            from_bucket=dc_reserved_bucket(order.dc_id),
                            to_bucket=dc_available_bucket(order.dc_id),
                            sku_id=target.sku_id,
                            quantity_each=allocation.quantity_each,
                            cause_id=lot_id,
                        )
                    )
                    working[allocation.lot_id] = working[
                        allocation.lot_id
                    ].with_reserved_to_available(allocation.quantity_each)
                    changed.add(allocation.lot_id)
                allocation_updates.append((po_id, None))
                backordered_po_ids.append(po_id)
                refunds = order.base_charges()
                store_refunds = credit_refunds.setdefault(order.store_id, {})
                for supplier_id, amount in refunds.items():
                    store_refunds[supplier_id] = (
                        store_refunds.get(supplier_id, 0) + amount
                    )
                backordered_pos.append(po_id)

        # 3. Store on-hand stock of the recalled lot (ordered by store id).
        quarantined_store = 0
        for store_id, quantity in sorted(
            (
                (store_id, quantity)
                for store_id, quantity in working[lot_id].store_balances.items()
                if quantity > 0
            )
        ):
            rma_id = f"RCL-{lot_id}-{store_id}"
            self._rma.require_new_rma_id(rma_id)
            movements.append(
                MovementRequest(
                    movement_id=f"RECALL:{lot_id}:STORE:{store_id}",
                    from_bucket=store_on_hand_bucket(store_id),
                    to_bucket=dc_quarantine_bucket(target.dc_id),
                    sku_id=target.sku_id,
                    quantity_each=quantity,
                    cause_id=lot_id,
                )
            )
            working[lot_id] = working[lot_id].with_store_to_quarantine(
                store_id, quantity
            )
            quarantined_store += quantity
            recall_rmas.append(rma_id)
            rma_specs.append((rma_id, store_id, quantity))

        # 4. In-transit stock is only flagged; it stays in transit until receipt.
        in_transit_flagged = working[lot_id].in_transit_each

        # 5. Mark the lot recalled.
        working[lot_id] = working[lot_id].with_status(LOT_STATUS_RECALLED)
        changed.add(lot_id)

        self._ledger.record_many(movements)
        for changed_lot_id in changed:
            self._lots.replace_lot(working[changed_lot_id])
        for po_id, combined in allocation_updates:
            if combined is None:
                self._lots.clear_po_allocations(po_id)
            else:
                self._lots.set_po_allocations(po_id, combined)
        for po_id in backordered_po_ids:
            self._replenishment.mark_backordered(po_id)
        for store_id, refunds in credit_refunds.items():
            self._credit.reverse_for(store_id, refunds)
        for rma_id, store_id, quantity in rma_specs:
            self._rma.create_recall_rma(
                rma_id=rma_id,
                store_id=store_id,
                dc_id=target.dc_id,
                sku_id=target.sku_id,
                quantity_each=quantity,
                reason=reason,
            )

        total_quarantined = (
            quarantined_available + quarantined_reserved + quarantined_store
        )
        self._outbox.append(
            event_type=EVENT_LOT_RECALLED,
            entity_id=lot_id,
            dc_id=target.dc_id,
            sku_id=target.sku_id,
            quantity_each=total_quarantined,
            amount=0,
        )
        return {
            "lot_id": lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": quarantined_available,
            "quarantined_reserved_each": quarantined_reserved,
            "quarantined_store_each": quarantined_store,
            "in_transit_flagged_each": in_transit_flagged,
            "repicked_pos": repicked_pos,
            "backordered_pos": backordered_pos,
            "recall_rmas": recall_rmas,
        }


def _merge_allocations(
    allocations: tuple[LotAllocation, ...],
) -> tuple[LotAllocation, ...]:
    """Consolidate allocations per lot id, FEFO-ordered."""
    totals: dict[str, tuple[str, int]] = {}
    for allocation in allocations:
        expiry_date, quantity = totals.get(
            allocation.lot_id, (allocation.expiry_date, 0)
        )
        totals[allocation.lot_id] = (expiry_date, quantity + allocation.quantity_each)
    merged = [
        LotAllocation(lot_id=lot_id, expiry_date=expiry_date, quantity_each=quantity)
        for lot_id, (expiry_date, quantity) in totals.items()
        if quantity > 0
    ]
    merged.sort(key=lambda allocation: (allocation.expiry_date, allocation.lot_id))
    return tuple(merged)


# --- operation handlers ---------------------------------------------------


def _recall_lot(service: RecallService, request: Request) -> dict[str, Any]:
    lot_id = require_lot_id(request.get("lot_id"))
    reason = require_text(request.get("reason"), "reason")
    return service.recall_lot(lot_id=lot_id, reason=reason)


def handlers(service: RecallService) -> dict[str, Handler]:
    return {"recall_lot": lambda request: _recall_lot(service, request)}
