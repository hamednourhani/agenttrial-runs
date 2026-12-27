"""Store replenishment PO submission: credit checks, DC routing, splitting, and reservation."""

from __future__ import annotations

from typing import Any

from .clock import BusinessClock
from .contract import DomainError
from .credit import CreditService
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import PO_RESERVED, EventOutbox, single_sku_id
from .purchase_orders import (
    DUPLICATE_ENTITY,
    STATUS_BACKORDERED,
    STATUS_RESERVED,
    STATUS_SPLIT,
    LineKey,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    parse_requested_lines,
    quantities_by_sku,
    quantities_by_supplier,
    supplier_quantities_from,
)
from .reconciliation import FreezeRegistry
from .validation import (
    optional_positive_int,
    optional_strict_bool,
    require_non_empty_text,
    require_strict_int,
)

INVALID_ARGUMENT = "INVALID_ARGUMENT"
NO_DC_AFFINITY = "NO_DC_AFFINITY"
NO_ELIGIBLE_DC = "NO_ELIGIBLE_DC"
ORDER_MULTIPLE_VIOLATION = "ORDER_MULTIPLE_VIOLATION"


class ReplenishmentService:
    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        freezes: FreezeRegistry,
        rules: OrderRules,
        clock: BusinessClock,
        credit: CreditService,
        outbox: EventOutbox,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._orders = orders
        self._freezes = freezes
        self._rules = rules
        self._clock = clock
        self._credit = credit
        self._outbox = outbox

    def submit_po(self, request: dict[str, Any]) -> dict[str, Any]:
        po_id = require_non_empty_text(request, "po_id")
        if self._orders.exists(po_id):
            raise DomainError(DUPLICATE_ENTITY, f"PO '{po_id}' already exists.")
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        unit_price = require_strict_int(request, "unit_price", min_value=0)
        allow_split = optional_strict_bool(request, "allow_split", default=False)
        ttl_days = optional_positive_int(request, "ttl_days")
        expires_at = self._clock.expiry_for(ttl_days) if ttl_days is not None else None
        aggregated = parse_requested_lines(self._master, request)
        sku_totals = quantities_by_sku(aggregated)
        self._require_order_multiples(sku_totals)

        dc_id = self._resolve_dc(request, store_id, sku_totals, allow_split)
        self._freezes.require_unfrozen(dc_id, sku_totals)

        requested_cost = self._cost_by_supplier(aggregated, unit_price)
        for supplier_id, cost in requested_cost.items():
            self._credit.require_headroom(store_id, supplier_id, cost)

        if not allow_split:
            self._require_full_availability(dc_id, sku_totals)
            lines = self._reserve(po_id, dc_id, sku_totals)
            self._charge_credit(store_id, requested_cost)
            order = PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=STATUS_RESERVED,
                total_cost=sum(aggregated.values()) * unit_price,
                lines=lines,
                unit_price=unit_price,
                expires_at=expires_at,
                supplier_quantities=supplier_quantities_from(aggregated),
            )
            self._orders.add(order)
            self._record_reservation(po_id, store_id, dc_id, sku_totals, order.total_cost)
            return order.to_dict()

        immediate, backordered = self._split_availability(dc_id, aggregated, sku_totals)
        immediate_cost = sum(immediate.values()) * unit_price
        backordered_cost = sum(backordered.values()) * unit_price

        if not backordered:
            immediate_cost_by_supplier = self._cost_by_supplier(immediate, unit_price)
            lines = self._reserve(po_id, dc_id, sku_totals)
            self._charge_credit(store_id, immediate_cost_by_supplier)
            order = PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=STATUS_RESERVED,
                total_cost=immediate_cost,
                lines=lines,
                unit_price=unit_price,
                expires_at=expires_at,
                supplier_quantities=supplier_quantities_from(immediate),
            )
            self._orders.add(order)
            self._record_reservation(po_id, store_id, dc_id, sku_totals, immediate_cost)
            return order.to_dict()

        if not immediate:
            order = PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=STATUS_BACKORDERED,
                total_cost=0,
                lines=self._to_lines(sku_totals),
                unit_price=unit_price,
                supplier_quantities=supplier_quantities_from(aggregated),
            )
            self._orders.add(order)
            return order.to_dict()

        immediate_po_id = f"{po_id}-A"
        backorder_po_id = f"{po_id}-B"
        for child_id in (immediate_po_id, backorder_po_id):
            if self._orders.exists(child_id):
                raise DomainError(DUPLICATE_ENTITY, f"PO '{child_id}' already exists.")

        immediate_cost_by_supplier = self._cost_by_supplier(immediate, unit_price)
        immediate_order = PurchaseOrder(
            po_id=immediate_po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=STATUS_RESERVED,
            total_cost=immediate_cost,
            lines=self._reserve(immediate_po_id, dc_id, quantities_by_sku(immediate)),
            unit_price=unit_price,
            expires_at=expires_at,
            supplier_quantities=supplier_quantities_from(immediate),
        )
        self._charge_credit(store_id, immediate_cost_by_supplier)
        backorder_order = PurchaseOrder(
            po_id=backorder_po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=STATUS_BACKORDERED,
            total_cost=backordered_cost,
            lines=self._to_lines(quantities_by_sku(backordered)),
            unit_price=unit_price,
            supplier_quantities=supplier_quantities_from(backordered),
        )
        root = PurchaseOrder(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=STATUS_SPLIT,
            total_cost=immediate_cost,
            lines=self._to_lines(sku_totals),
            children=(immediate_po_id, backorder_po_id),
            unit_price=unit_price,
            supplier_quantities=supplier_quantities_from(aggregated),
        )
        self._orders.add(immediate_order)
        self._orders.add(backorder_order)
        self._orders.add(root)
        self._record_reservation(
            immediate_po_id,
            store_id,
            dc_id,
            quantities_by_sku(immediate),
            immediate_cost,
        )
        return root.to_dict()

    def get_po(self, request: dict[str, Any]) -> dict[str, Any]:
        po_id = require_non_empty_text(request, "po_id")
        return self._orders.get(po_id).to_dict()

    # --- outbox ----------------------------------------------------------

    def _record_reservation(
        self,
        po_id: str,
        store_id: str,
        dc_id: str,
        reserved_quantities: dict[str, int],
        reserved_cost: int,
    ) -> None:
        """Append the `PO_RESERVED` event for the immediately reserved portion."""
        self._outbox.append(
            PO_RESERVED,
            entity_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=single_sku_id(reserved_quantities),
            quantity_each=sum(reserved_quantities.values()),
            amount=reserved_cost,
        )

    # --- DC selection ---------------------------------------------------

    def _resolve_dc(
        self,
        request: dict[str, Any],
        store_id: str,
        aggregated: dict[str, int],
        allow_split: bool,
    ) -> str:
        raw_dc_id = request.get("dc_id")
        if raw_dc_id is not None:
            if not isinstance(raw_dc_id, str) or not raw_dc_id.strip():
                raise DomainError(INVALID_ARGUMENT, "'dc_id' must be a non-empty string.")
            self._master.require_dc(raw_dc_id)
            return raw_dc_id
        return self._resolve_dc_by_affinity(store_id, aggregated, allow_split)

    def _resolve_dc_by_affinity(
        self, store_id: str, aggregated: dict[str, int], allow_split: bool
    ) -> str:
        priority = self._master.dc_priority(store_id)
        if priority is None:
            raise DomainError(
                NO_DC_AFFINITY, f"Store '{store_id}' has no DC affinity configured."
            )
        eligible = [
            dc_id
            for dc_id in priority
            if not any(self._freezes.is_frozen(dc_id, sku_id) for sku_id in aggregated)
        ]
        if not eligible:
            raise DomainError(
                NO_ELIGIBLE_DC,
                f"No non-frozen DC is available in the affinity list for store '{store_id}'.",
            )
        if not allow_split:
            for dc_id in eligible:
                if all(
                    self._ledger.balance(dc_available_bucket(dc_id), sku_id) >= requested_each
                    for sku_id, requested_each in aggregated.items()
                ):
                    return dc_id
            raise DomainError(
                NO_ELIGIBLE_DC,
                f"No DC in the affinity list can fully fulfill the PO for store '{store_id}'.",
            )
        best_dc_id = eligible[0]
        best_fulfillable = -1
        for dc_id in eligible:
            fulfillable = sum(
                self._fulfillable_each(dc_id, sku_id, requested_each)
                for sku_id, requested_each in aggregated.items()
            )
            if fulfillable > best_fulfillable:
                best_dc_id, best_fulfillable = dc_id, fulfillable
        return best_dc_id

    # --- availability ---------------------------------------------------

    def _fulfillable_each(self, dc_id: str, sku_id: str, requested_each: int) -> int:
        available_each = max(0, self._ledger.balance(dc_available_bucket(dc_id), sku_id))
        mult = self._rules.order_multiple_each(sku_id)
        return (min(available_each, requested_each) // mult) * mult

    def _require_order_multiples(self, sku_totals: dict[str, int]) -> None:
        for sku_id, quantity_each in sku_totals.items():
            mult = self._rules.order_multiple_each(sku_id)
            if quantity_each % mult != 0:
                raise DomainError(
                    ORDER_MULTIPLE_VIOLATION,
                    f"SKU '{sku_id}' quantity {quantity_each} is not a multiple of {mult}.",
                )

    def _split_availability(
        self,
        dc_id: str,
        aggregated: dict[LineKey, int],
        sku_totals: dict[str, int],
    ) -> tuple[dict[LineKey, int], dict[LineKey, int]]:
        """Split each SKU's fulfillable EACH across its supplier lines, in line order."""
        remaining_fulfillable = {
            sku_id: self._fulfillable_each(dc_id, sku_id, requested_each)
            for sku_id, requested_each in sku_totals.items()
        }
        immediate: dict[LineKey, int] = {}
        backordered: dict[LineKey, int] = {}
        for (sku_id, supplier_id), requested_each in aggregated.items():
            fulfilled = min(remaining_fulfillable[sku_id], requested_each)
            remaining_fulfillable[sku_id] -= fulfilled
            if fulfilled > 0:
                immediate[(sku_id, supplier_id)] = fulfilled
            shortfall = requested_each - fulfilled
            if shortfall > 0:
                backordered[(sku_id, supplier_id)] = shortfall
        return immediate, backordered

    def _require_full_availability(self, dc_id: str, sku_totals: dict[str, int]) -> None:
        available_bucket = dc_available_bucket(dc_id)
        for sku_id, quantity_each in sku_totals.items():
            self._ledger.require_available(available_bucket, sku_id, quantity_each)

    # --- credit helpers -------------------------------------------------

    @staticmethod
    def _cost_by_supplier(
        quantities: dict[LineKey, int], unit_price: int
    ) -> dict[str, int]:
        return {
            supplier_id: quantity_each * unit_price
            for supplier_id, quantity_each in quantities_by_supplier(quantities).items()
        }

    def _charge_credit(self, store_id: str, cost_by_supplier: dict[str, int]) -> None:
        for supplier_id, cost in cost_by_supplier.items():
            self._credit.charge(store_id, supplier_id, cost)

    # --- ledger + PO helpers --------------------------------------------

    def _reserve(
        self, po_id: str, dc_id: str, sku_totals: dict[str, int]
    ) -> tuple[PurchaseOrderLine, ...]:
        """Post one movement per SKU (a PO line per SKU, whatever its suppliers)."""
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        lines: list[PurchaseOrderLine] = []
        for index, (sku_id, quantity_each) in enumerate(sku_totals.items(), start=1):
            movement = self._ledger.post(
                f"PO:{po_id}:LINE:{index}",
                available_bucket,
                reserved_bucket,
                sku_id,
                quantity_each,
            )
            lines.append(PurchaseOrderLine(sku_id=sku_id, quantity_each=movement.quantity_each))
        return tuple(lines)

    def _to_lines(self, sku_totals: dict[str, int]) -> tuple[PurchaseOrderLine, ...]:
        return tuple(
            PurchaseOrderLine(sku_id=sku_id, quantity_each=quantity_each)
            for sku_id, quantity_each in sku_totals.items()
        )
