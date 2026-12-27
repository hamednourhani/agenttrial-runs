"""Lot-level expiry tracking plus First-Expired-First-Out (FEFO) reservation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .clock import BusinessClock
from .contract import DomainError
from .credit import CreditService
from .ledger import (
    DUPLICATE_MOVEMENT,
    EXTERNAL_VENDOR,
    INSUFFICIENT_STOCK,
    LOSS_EXPIRED,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import UNITS, MasterData
from .order_rules import OrderRules
from .outbox import PO_RESERVED, EventOutbox
from .purchase_orders import (
    DUPLICATE_ENTITY,
    STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    supplier_quantities_from,
)
from .reconciliation import FreezeRegistry
from .validation import (
    optional_iso_date,
    optional_non_empty_text,
    optional_positive_int,
    require_enum,
    require_iso_date,
    require_non_empty_text,
    require_positive_int,
    require_strict_int,
)

ORDER_MULTIPLE_VIOLATION = "ORDER_MULTIPLE_VIOLATION"


@dataclass(frozen=True)
class Lot:
    """An immutably-described lot at one (dc_id, sku_id) location."""

    lot_id: str
    dc_id: str
    sku_id: str
    expiry_date: str
    available_each: int
    reserved_each: int
    expired_each: int

    def is_expired_on(self, as_of_date: str) -> bool:
        """A lot is expired once its expiry date is reached (`expiry_date <= as_of_date`)."""
        return self.expiry_date <= as_of_date


class LotBook:
    """Owns lots and is the only place lot quantities change."""

    def __init__(self) -> None:
        self._lots: dict[str, Lot] = {}
        self._reservations: dict[str, tuple[tuple[str, int], ...]] = {}
        self._fefo_po_ids: set[str] = set()

    def exists(self, lot_id: str) -> bool:
        return lot_id in self._lots

    def add(self, lot: Lot) -> Lot:
        if lot.lot_id in self._lots:
            raise DomainError(DUPLICATE_ENTITY, f"Lot '{lot.lot_id}' already exists.")
        self._lots[lot.lot_id] = lot
        return lot

    def lots_at(self, dc_id: str, sku_id: str) -> tuple[Lot, ...]:
        """Lots at a location ordered by `(expiry_date, lot_id)` ascending (FEFO order)."""
        matching = (
            lot
            for lot in self._lots.values()
            if lot.dc_id == dc_id and lot.sku_id == sku_id
        )
        return tuple(sorted(matching, key=lambda lot: (lot.expiry_date, lot.lot_id)))

    def reserve(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from a lot's available stock into its reserved stock."""
        lot = self._require_lot(lot_id)
        if quantity_each > lot.available_each:
            raise DomainError(
                INSUFFICIENT_STOCK,
                f"Lot '{lot_id}' has insufficient available stock.",
            )
        updated = replace(
            lot,
            available_each=lot.available_each - quantity_each,
            reserved_each=lot.reserved_each + quantity_each,
        )
        self._lots[lot_id] = updated
        return updated

    def record_reservation(self, po_id: str, allocations: tuple[tuple[str, int], ...]) -> None:
        """Remember the `(lot_id, quantity_each)` allocations behind a FEFO PO reservation."""
        self._reservations[po_id] = allocations
        self._fefo_po_ids.add(po_id)

    def is_fefo_allocation(self, po_id: str) -> bool:
        """Whether `po_id` was reserved out of specific lots (FEFO) rather than pooled stock."""
        return po_id in self._fefo_po_ids

    def release_reservation(self, po_id: str) -> int:
        """Return every lot allocation of a PO back to lot available stock."""
        allocations = self._reservations.pop(po_id, ())
        released_each = 0
        for lot_id, quantity_each in allocations:
            lot = self._require_lot(lot_id)
            self._lots[lot_id] = replace(
                lot,
                available_each=lot.available_each + quantity_each,
                reserved_each=lot.reserved_each - quantity_each,
            )
            released_each += quantity_each
        return released_each

    def expire(self, lot_id: str, quantity_each: int) -> Lot:
        """Move `quantity_each` from a lot's available stock into its expired stock."""
        lot = self._require_lot(lot_id)
        if quantity_each > lot.available_each:
            raise DomainError(
                INSUFFICIENT_STOCK,
                f"Lot '{lot_id}' has insufficient available stock.",
            )
        updated = replace(
            lot,
            available_each=lot.available_each - quantity_each,
            expired_each=lot.expired_each + quantity_each,
        )
        self._lots[lot_id] = updated
        return updated

    def _require_lot(self, lot_id: str) -> Lot:
        lot = self._lots.get(lot_id)
        if lot is None:
            raise DomainError("NOT_FOUND", f"Unknown lot: '{lot_id}'.")
        return lot


class LotService:
    """Operations over lots: receiving, FEFO reservation, and expiry quarantine."""

    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        lots: LotBook,
        orders: PurchaseOrderBook,
        freezes: FreezeRegistry,
        rules: OrderRules,
        clock: BusinessClock,
        credit: CreditService,
        outbox: EventOutbox,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._lots = lots
        self._orders = orders
        self._freezes = freezes
        self._rules = rules
        self._clock = clock
        self._credit = credit
        self._outbox = outbox

    # --- operations ------------------------------------------------------

    def receive_lot(self, request: dict[str, Any]) -> dict[str, Any]:
        lot_id = require_non_empty_text(request, "lot_id")
        if self._lots.exists(lot_id):
            raise DomainError(DUPLICATE_ENTITY, f"Lot '{lot_id}' already exists.")
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        self._freezes.require_unfrozen(dc_id, (sku_id,))
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        expiry_date = require_iso_date(request, "expiry_date")
        supplier_id = optional_non_empty_text(request, "supplier_id")
        quantity_each = self._master.to_each(sku_id, quantity, unit, supplier_id)

        self._ledger.post(
            f"LOT:{lot_id}:RECEIVE",
            EXTERNAL_VENDOR,
            dc_available_bucket(dc_id),
            sku_id,
            quantity_each,
        )
        lot = self._lots.add(
            Lot(
                lot_id=lot_id,
                dc_id=dc_id,
                sku_id=sku_id,
                expiry_date=expiry_date,
                available_each=quantity_each,
                reserved_each=0,
                expired_each=0,
            )
        )
        return {
            "lot_id": lot.lot_id,
            "dc_id": lot.dc_id,
            "sku_id": lot.sku_id,
            "expiry_date": lot.expiry_date,
            "available_each": lot.available_each,
            "reserved_each": lot.reserved_each,
            "expired_each": lot.expired_each,
        }

    def reserve_fefo_po(self, request: dict[str, Any]) -> dict[str, Any]:
        po_id = require_non_empty_text(request, "po_id")
        if self._orders.exists(po_id):
            raise DomainError(DUPLICATE_ENTITY, f"PO '{po_id}' already exists.")
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        sku = self._master.require_sku(sku_id)
        self._freezes.require_unfrozen(dc_id, (sku_id,))
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        unit_price = require_strict_int(request, "unit_price", min_value=0)
        as_of_date = self._clock.require_as_of(optional_iso_date(request, "as_of_date"))
        ttl_days = optional_positive_int(request, "ttl_days")
        expires_at = self._clock.expiry_for(ttl_days) if ttl_days is not None else None
        supplier_id = optional_non_empty_text(request, "supplier_id")
        resolved_supplier_id = supplier_id if supplier_id is not None else sku.supplier_id
        quantity_each = self._master.to_each(sku_id, quantity, unit, supplier_id)
        mult = self._rules.order_multiple_each(sku_id)
        if quantity_each % mult != 0:
            raise DomainError(
                ORDER_MULTIPLE_VIOLATION,
                f"SKU '{sku_id}' quantity {quantity_each} is not a multiple of {mult}.",
            )
        total_cost = quantity_each * unit_price

        plan = self._plan_fefo_allocations(dc_id, sku_id, quantity_each, as_of_date)
        self._credit.require_headroom(store_id, resolved_supplier_id, total_cost)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        self._ledger.require_available(available_bucket, sku_id, quantity_each)
        movement_ids = [
            f"FEFO:{po_id}:LOT:{index}" for index in range(1, len(plan) + 1)
        ]
        for movement_id in movement_ids:
            if self._ledger.movement_exists(movement_id):
                raise DomainError(
                    DUPLICATE_MOVEMENT, f"Movement '{movement_id}' already exists."
                )

        # Nothing below can fail: every effect is pre-validated above.
        for (lot, allocated_each), movement_id in zip(plan, movement_ids):
            self._lots.reserve(lot.lot_id, allocated_each)
            self._ledger.post(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                allocated_each,
            )
        self._credit.charge(store_id, resolved_supplier_id, total_cost)
        self._lots.record_reservation(
            po_id, tuple((lot.lot_id, allocated_each) for lot, allocated_each in plan)
        )
        self._orders.add(
            PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=STATUS_RESERVED,
                total_cost=total_cost,
                lines=(PurchaseOrderLine(sku_id=sku_id, quantity_each=quantity_each),),
                unit_price=unit_price,
                expires_at=expires_at,
                supplier_quantities=supplier_quantities_from(
                    {(sku_id, resolved_supplier_id): quantity_each}
                ),
            )
        )
        self._outbox.append(
            PO_RESERVED,
            entity_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
        )
        return {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": STATUS_RESERVED,
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": [
                {
                    "lot_id": lot.lot_id,
                    "expiry_date": lot.expiry_date,
                    "quantity_each": allocated_each,
                }
                for lot, allocated_each in plan
            ],
        }

    def quarantine_expired_lots(self, request: dict[str, Any]) -> dict[str, Any]:
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        as_of_date = self._clock.require_as_of(optional_iso_date(request, "as_of_date"))

        targets = [
            lot
            for lot in self._lots.lots_at(dc_id, sku_id)
            if lot.is_expired_on(as_of_date) and lot.available_each > 0
        ]
        quarantined_each = sum(lot.available_each for lot in targets)
        available_bucket = dc_available_bucket(dc_id)
        if quarantined_each > 0:
            self._ledger.require_available(available_bucket, sku_id, quarantined_each)
            for lot in targets:
                self._lots.expire(lot.lot_id, lot.available_each)
                self._ledger.post(
                    f"LOT:{lot.lot_id}:QUARANTINE",
                    available_bucket,
                    LOSS_EXPIRED,
                    sku_id,
                    lot.available_each,
                )
        entries = sorted(
            (
                {"lot_id": lot.lot_id, "quarantined_each": lot.available_each}
                for lot in targets
            ),
            key=lambda entry: entry["lot_id"],
        )
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_each,
            "lots": entries,
        }

    # --- FEFO planning ---------------------------------------------------

    def _plan_fefo_allocations(
        self, dc_id: str, sku_id: str, quantity_each: int, as_of_date: str
    ) -> list[tuple[Lot, int]]:
        """Pick eligible lots earliest-expiry-first; reject unless fully covered."""
        remaining_each = quantity_each
        plan: list[tuple[Lot, int]] = []
        for lot in self._lots.lots_at(dc_id, sku_id):
            if remaining_each == 0:
                break
            if lot.is_expired_on(as_of_date) or lot.available_each <= 0:
                continue
            allocated_each = min(lot.available_each, remaining_each)
            plan.append((lot, allocated_each))
            remaining_each -= allocated_each
        if remaining_each > 0:
            raise DomainError(
                INSUFFICIENT_STOCK,
                f"Eligible lot stock at DC '{dc_id}' is insufficient for SKU '{sku_id}'.",
            )
        return plan
