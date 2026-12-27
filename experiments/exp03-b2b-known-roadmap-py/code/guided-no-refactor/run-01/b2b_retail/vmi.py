"""Vendor-Managed Inventory (VMI): replenishment configs, consumption, and capped replenishment.

Store consumption is reported per `(store_id, sku_id, day)`; a VMI replenishment is capped
by the trailing 7-day consumption of the pair scaled to the config's `cover_days`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Iterator

from .clock import BusinessClock
from .contract import DomainError
from .credit import CreditService
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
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
    require_enum,
    require_iso_date,
    require_non_empty_text,
    require_positive_int,
    require_strict_int,
)

ORDER_MULTIPLE_VIOLATION = "ORDER_MULTIPLE_VIOLATION"
VMI_CONFIG_NOT_FOUND = "VMI_CONFIG_NOT_FOUND"
REPLENISH_LIMIT_EXCEEDED = "REPLENISH_LIMIT_EXCEEDED"

# The trailing consumption window is inclusive: [as_of_date - 6 days, as_of_date].
TRAILING_WINDOW_DAYS = 7


@dataclass(frozen=True)
class VmiConfig:
    """A VMI agreement for one `(supplier_id, store_id, sku_id)` triple."""

    supplier_id: str
    store_id: str
    sku_id: str
    dc_id: str
    cover_days: int
    unit_price: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "dc_id": self.dc_id,
            "cover_days": self.cover_days,
            "unit_price": self.unit_price,
        }


def _days_between(start: date, end: date) -> Iterator[date]:
    """Every calendar day in `[start, end]` inclusive."""
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


class VmiService:
    """Owns VMI configs, reported store consumption, and `vmi_replenish`."""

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
        self._configs: dict[tuple[str, str, str], VmiConfig] = {}
        self._consumption: dict[tuple[str, str, str], int] = {}

    # --- config ----------------------------------------------------------

    def set_vmi_config(self, request: dict[str, Any]) -> dict[str, Any]:
        supplier_id = require_non_empty_text(request, "supplier_id")
        self._master.require_supplier(supplier_id)
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        self._master.require_supplier_for_sku(sku_id, supplier_id)
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        cover_days = require_strict_int(request, "cover_days", min_value=1)
        unit_price = require_strict_int(request, "unit_price", min_value=0)

        config = VmiConfig(
            supplier_id=supplier_id,
            store_id=store_id,
            sku_id=sku_id,
            dc_id=dc_id,
            cover_days=cover_days,
            unit_price=unit_price,
        )
        self._configs[(supplier_id, store_id, sku_id)] = config
        return config.to_dict()

    # --- consumption -----------------------------------------------------

    def report_store_consumption(self, request: dict[str, Any]) -> dict[str, Any]:
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        consumed_each = require_positive_int(request, "consumed_each")
        day = require_iso_date(request, "day")

        key = (store_id, sku_id, day)
        total = self._consumption.get(key, 0) + consumed_each
        self._consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    # --- replenishment ---------------------------------------------------

    def vmi_replenish(self, request: dict[str, Any]) -> dict[str, Any]:
        po_id = require_non_empty_text(request, "po_id")
        if self._orders.exists(po_id):
            raise DomainError(DUPLICATE_ENTITY, f"PO '{po_id}' already exists.")
        supplier_id = require_non_empty_text(request, "supplier_id")
        store_id = require_non_empty_text(request, "store_id")
        sku_id = require_non_empty_text(request, "sku_id")
        config = self._configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise DomainError(
                VMI_CONFIG_NOT_FOUND,
                f"No VMI config for supplier '{supplier_id}', store '{store_id}', "
                f"SKU '{sku_id}'.",
            )
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        as_of_date = self._clock.require_as_of(optional_iso_date(request, "as_of_date"))
        quantity_each = self._master.to_each(sku_id, quantity, unit, supplier_id)
        self._master.require_store(store_id)

        max_replenish_each = self._max_replenish_each(
            store_id, sku_id, as_of_date, config.cover_days
        )
        if quantity_each > max_replenish_each:
            raise DomainError(
                REPLENISH_LIMIT_EXCEEDED,
                f"Replenishing {quantity_each} EACH exceeds the VMI cap of "
                f"{max_replenish_each} EACH for store '{store_id}' SKU '{sku_id}'.",
            )
        mult = self._rules.order_multiple_each(sku_id)
        if quantity_each % mult != 0:
            raise DomainError(
                ORDER_MULTIPLE_VIOLATION,
                f"SKU '{sku_id}' quantity {quantity_each} is not a multiple of {mult}.",
            )
        self._freezes.require_unfrozen(config.dc_id, (sku_id,))
        available_bucket = dc_available_bucket(config.dc_id)
        self._ledger.require_available(available_bucket, sku_id, quantity_each)
        total_cost = quantity_each * config.unit_price
        self._credit.require_headroom(store_id, supplier_id, total_cost)

        # Nothing below can fail: every effect is pre-validated above.
        self._ledger.post(
            f"PO:{po_id}:LINE:1",
            available_bucket,
            dc_reserved_bucket(config.dc_id),
            sku_id,
            quantity_each,
        )
        self._credit.charge(store_id, supplier_id, total_cost)
        self._orders.add(
            PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=config.dc_id,
                status=STATUS_RESERVED,
                total_cost=total_cost,
                lines=(PurchaseOrderLine(sku_id=sku_id, quantity_each=quantity_each),),
                unit_price=config.unit_price,
                supplier_quantities=supplier_quantities_from(
                    {(sku_id, supplier_id): quantity_each}
                ),
            )
        )
        self._outbox.append(
            PO_RESERVED,
            entity_id=po_id,
            store_id=store_id,
            dc_id=config.dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
        )
        return {
            "po_id": po_id,
            "supplier_id": supplier_id,
            "store_id": store_id,
            "dc_id": config.dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_cost": total_cost,
            "max_replenish_each": max_replenish_each,
            "status": STATUS_RESERVED,
        }

    # --- trailing consumption --------------------------------------------

    def _max_replenish_each(
        self, store_id: str, sku_id: str, as_of_date: str, cover_days: int
    ) -> int:
        trailing_7d_each = self._trailing_consumption_each(store_id, sku_id, as_of_date)
        return (trailing_7d_each * cover_days) // TRAILING_WINDOW_DAYS

    def _trailing_consumption_each(
        self, store_id: str, sku_id: str, as_of_date: str
    ) -> int:
        """Sum reported consumption over `[as_of_date - 6 days, as_of_date]` inclusive."""
        end = date.fromisoformat(as_of_date)
        start = end - timedelta(days=TRAILING_WINDOW_DAYS - 1)
        return sum(
            self._consumption.get((store_id, sku_id, day.isoformat()), 0)
            for day in _days_between(start, end)
        )
