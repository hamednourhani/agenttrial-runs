"""Vendor-managed inventory (VMI): configs, store consumption, capped replenishment.

A VMI config pairs one ``(supplier, store, sku)`` with the DC that serves it,
the days of cover the supplier must hold and the per-EACH price it charges.
Stores report their daily consumption; ``vmi_replenish`` then reserves a store
purchase order whose EACH quantity may not exceed the store's trailing 7-day
consumption scaled to the configured cover::

    max_replenish_each = (trailing_7d_each * cover_days) // 7

Every rule is evaluated before any mutation, and the resulting order is a
regular ``RESERVED`` purchase order so ``get_po``, ``ingest_wms_dispatch`` and
``cancel_po`` work on it unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .business_clock import BusinessClock
from .credit import CreditBook, CreditCharge
from .currency import base_charges
from .errors import DomainError
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef
from .order_rules import OrderRulesBook, assert_whole_multiple
from .outbox import EVENT_PO_RESERVED, EventOutbox
from .price_lists import PricingService
from .purchase_orders import (
    PO_STATUS_RESERVED,
    PurchaseOrder,
    PurchaseOrderBook,
    po_line,
    record_order_event,
)
from .reconciliation import FreezeBook
from .uom import UOM_UNITS, convert_to_each
from .validation import (
    optional_iso_date,
    require_choice,
    require_int,
    require_iso_date,
    require_non_empty_str,
)
from .vendor_packs import VendorPackBook

#: Length in days (inclusive of the as-of date) of the consumption lookback.
TRAILING_CONSUMPTION_DAYS = 7

#: Key of one VMI configuration: ``(supplier_id, store_id, sku_id)``.
ConfigKey = tuple[str, str, str]
#: Key of one day of reported consumption: ``(store_id, sku_id, day)``.
ConsumptionKey = tuple[str, str, str]


def trailing_window_start(
    as_of_date: str, *, days: int = TRAILING_CONSUMPTION_DAYS
) -> str:
    """Return the first date of the inclusive ``days``-long window ending ``as_of_date``."""
    start = date.fromisoformat(as_of_date) - timedelta(days=days - 1)
    return start.isoformat()


def vmi_movement_id(po_id: str) -> str:
    """Return the deterministic ledger movement id reserving a VMI purchase order."""
    return f"VMI:{po_id}"


@dataclass(frozen=True)
class VmiConfig:
    """One ``(supplier, store, sku)`` VMI configuration."""

    supplier_id: str
    store_id: str
    sku_id: str
    dc_id: str
    cover_days: int
    unit_price: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "dc_id": self.dc_id,
            "cover_days": self.cover_days,
            "unit_price": self.unit_price,
        }


@dataclass(frozen=True)
class VmiConfigDraft:
    """Validated ``set_vmi_config`` request fields."""

    supplier_id: str
    store_id: str
    sku_id: str
    dc_id: str
    cover_days: int
    unit_price: int


@dataclass(frozen=True)
class ConsumptionDraft:
    """Validated ``report_store_consumption`` request fields."""

    store_id: str
    sku_id: str
    consumed_each: int
    day: str


@dataclass(frozen=True)
class ConsumptionReport:
    """Outcome of one succeeded ``report_store_consumption``."""

    store_id: str
    sku_id: str
    day: str
    total_consumed_day_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "day": self.day,
            "total_consumed_day_each": self.total_consumed_day_each,
        }


@dataclass(frozen=True)
class VmiReplenishDraft:
    """Validated ``vmi_replenish`` request fields, still in the request unit.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    po_id: str
    supplier_id: str
    store_id: str
    sku_id: str
    quantity: int
    unit: str
    as_of_date: str | None
    occurred_at: str | None = None


@dataclass(frozen=True)
class VmiReplenishment:
    """Outcome of one succeeded ``vmi_replenish``."""

    po_id: str
    supplier_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_cost: int
    max_replenish_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "total_cost": self.total_cost,
            "max_replenish_each": self.max_replenish_each,
            "status": self.status,
        }


class VmiBook:
    """Per-instance VMI configs and accumulated per-day store consumption."""

    def __init__(self) -> None:
        self._configs: dict[ConfigKey, VmiConfig] = {}
        self._consumption: dict[ConsumptionKey, int] = {}

    def put_config(self, config: VmiConfig) -> VmiConfig:
        """Store ``config``, replacing any prior config for its key."""
        key = (config.supplier_id, config.store_id, config.sku_id)
        self._configs[key] = config
        return config

    def config_for(self, supplier_id: str, store_id: str, sku_id: str) -> VmiConfig:
        """Return the config of ``(supplier_id, store_id, sku_id)``; reject when unset."""
        config = self._configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise DomainError(
                "NOT_FOUND",
                f"No VMI config for supplier '{supplier_id}', store "
                f"'{store_id}' and sku '{sku_id}'.",
            )
        return config

    def add_consumption(
        self, store_id: str, sku_id: str, day: str, consumed_each: int
    ) -> int:
        """Add ``consumed_each`` to one day and return that day's running total."""
        key = (store_id, sku_id, day)
        total = self._consumption.get(key, 0) + consumed_each
        self._consumption[key] = total
        return total

    def trailing_consumption(
        self, store_id: str, sku_id: str, as_of_date: str
    ) -> int:
        """Sum ``(store_id, sku_id)`` consumption over the trailing 7-day window."""
        start = trailing_window_start(as_of_date)
        total = 0
        for (entry_store_id, entry_sku_id, day), consumed_each in (
            self._consumption.items()
        ):
            if entry_store_id != store_id or entry_sku_id != sku_id:
                continue
            if start <= day <= as_of_date:
                total += consumed_each
        return total


def parse_vmi_config(request: dict[str, Any]) -> VmiConfigDraft:
    """Validate the field shapes of a ``set_vmi_config`` request."""
    return VmiConfigDraft(
        supplier_id=require_non_empty_str(request, "supplier_id"),
        store_id=require_non_empty_str(request, "store_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        dc_id=require_non_empty_str(request, "dc_id"),
        cover_days=require_int(request, "cover_days", minimum=1),
        unit_price=require_int(request, "unit_price", minimum=0),
    )


def parse_consumption_report(request: dict[str, Any]) -> ConsumptionDraft:
    """Validate the field shapes of a ``report_store_consumption`` request."""
    return ConsumptionDraft(
        store_id=require_non_empty_str(request, "store_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        consumed_each=require_int(request, "consumed_each", minimum=1),
        day=require_iso_date(request, "day"),
    )


def parse_vmi_replenish(request: dict[str, Any]) -> VmiReplenishDraft:
    """Validate the field shapes of a ``vmi_replenish`` request."""
    return VmiReplenishDraft(
        po_id=require_non_empty_str(request, "po_id"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
        store_id=require_non_empty_str(request, "store_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
        as_of_date=optional_iso_date(request, "as_of_date"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class VmiService:
    """Owns VMI configs, consumption reporting and consumption-capped replenishment."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        freezes: FreezeBook,
        packs: VendorPackBook,
        rules: OrderRulesBook,
        clock: BusinessClock,
        book: VmiBook,
        outbox: EventOutbox,
        pricing: PricingService,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._freezes = freezes
        self._packs = packs
        self._rules = rules
        self._clock = clock
        self._book = book
        self._outbox = outbox
        self._pricing = pricing

    def set_config(self, draft: VmiConfigDraft) -> VmiConfig:
        """Validate every reference, then store (or replace) the VMI config."""
        sku = self._catalog.get_sku(draft.sku_id)
        self._packs.resolve(sku, draft.supplier_id)
        self._catalog.get_store(draft.store_id)
        self._catalog.get_dc(draft.dc_id)
        return self._book.put_config(
            VmiConfig(
                supplier_id=draft.supplier_id,
                store_id=draft.store_id,
                sku_id=sku.sku_id,
                dc_id=draft.dc_id,
                cover_days=draft.cover_days,
                unit_price=draft.unit_price,
            )
        )

    def report_consumption(self, draft: ConsumptionDraft) -> ConsumptionReport:
        """Accumulate one day of a store's consumption of one SKU."""
        store = self._catalog.get_store(draft.store_id)
        sku = self._catalog.get_sku(draft.sku_id)
        total = self._book.add_consumption(
            store.store_id, sku.sku_id, draft.day, draft.consumed_each
        )
        return ConsumptionReport(
            store_id=store.store_id,
            sku_id=sku.sku_id,
            day=draft.day,
            total_consumed_day_each=total,
        )

    def replenish(self, draft: VmiReplenishDraft) -> VmiReplenishment:
        """Evaluate every VMI rule, then reserve stock, charge credit and store the PO."""
        config = self._book.config_for(
            draft.supplier_id, draft.store_id, draft.sku_id
        )
        self._assert_new_order_id(draft.po_id)
        as_of_date = self._clock.as_of_date(draft.as_of_date)
        sku = self._catalog.get_sku(draft.sku_id)
        store = self._catalog.get_store(draft.store_id)
        pack = self._packs.resolve(sku, draft.supplier_id)
        quantity_each = convert_to_each(pack, draft.quantity, draft.unit)
        max_replenish_each = self._max_replenish_each(
            draft, config.cover_days, as_of_date
        )
        self._assert_within_cap(quantity_each, max_replenish_each, draft)
        assert_whole_multiple(
            quantity_each,
            self._rules.order_multiple_for(draft.sku_id),
            label=f"VMI quantity of sku '{draft.sku_id}'",
        )
        self._freezes.assert_not_frozen(config.dc_id, draft.sku_id)
        self._assert_available(config.dc_id, draft.sku_id, quantity_each)
        pricing = self._pricing.pricing_for(
            draft.store_id,
            quantity_each * config.unit_price,
            draft.occurred_at,
        )
        charges = base_charges(
            (
                CreditCharge(
                    supplier_id=draft.supplier_id,
                    amount=quantity_each * config.unit_price,
                ),
            ),
            pricing.fx_rate_ppm,
        )
        self._credit.assert_can_charge_all(store, charges)
        order = PurchaseOrder(
            po_id=draft.po_id,
            store_id=draft.store_id,
            dc_id=config.dc_id,
            status=PO_STATUS_RESERVED,
            pricing=pricing,
            lines=(
                po_line(
                    sku.sku_id,
                    quantity_each,
                    draft.supplier_id,
                    config.unit_price,
                ),
            ),
            credit_charges=charges,
        )
        self._reserve(order, quantity_each, draft.occurred_at)
        self._credit.charge_all(store, charges)
        self._orders.add(order)
        record_order_event(
            self._outbox,
            EVENT_PO_RESERVED,
            order,
            quantity_each=quantity_each,
            amount=order.total_cost,
        )
        return VmiReplenishment(
            po_id=order.po_id,
            supplier_id=draft.supplier_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            total_cost=order.total_cost,
            max_replenish_each=max_replenish_each,
            status=order.status,
        )

    def _max_replenish_each(
        self, draft: VmiReplenishDraft, cover_days: int, as_of_date: str
    ) -> int:
        """Return the EACH cap implied by trailing consumption and ``cover_days``."""
        trailing_7d_each = self._book.trailing_consumption(
            draft.store_id, draft.sku_id, as_of_date
        )
        return (trailing_7d_each * cover_days) // TRAILING_CONSUMPTION_DAYS

    def _assert_new_order_id(self, po_id: str) -> None:
        if self._orders.has(po_id):
            raise DomainError(
                "CONFLICT", f"Purchase order '{po_id}' already exists."
            )

    def _assert_within_cap(
        self,
        quantity_each: int,
        max_replenish_each: int,
        draft: VmiReplenishDraft,
    ) -> None:
        if quantity_each > max_replenish_each:
            raise DomainError(
                "VALIDATION",
                f"Replenishing {quantity_each} EACH of sku '{draft.sku_id}' for "
                f"store '{draft.store_id}' exceeds the consumption-capped "
                f"maximum of {max_replenish_each} EACH.",
            )

    def _assert_available(self, dc_id: str, sku_id: str, quantity_each: int) -> None:
        available_bucket = dc_available_bucket(dc_id)
        if self._ledger.balance(available_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"Bucket '{available_bucket}' has insufficient stock "
                f"of sku '{sku_id}'.",
            )

    def _reserve(
        self,
        order: PurchaseOrder,
        quantity_each: int,
        occurred_at: str | None,
    ) -> None:
        """Move the VMI order's quantity from DC availability into reservation."""
        self._ledger.record(
            movement_id=vmi_movement_id(order.po_id),
            from_bucket=dc_available_bucket(order.dc_id),
            to_bucket=dc_reserved_bucket(order.dc_id),
            sku_id=order.lines[0].sku_id,
            quantity_each=quantity_each,
            occurred_at=self._clock.date_or_clock(occurred_at),
            cause_ref=CauseRef(op="vmi_replenish", id=order.po_id),
        )
