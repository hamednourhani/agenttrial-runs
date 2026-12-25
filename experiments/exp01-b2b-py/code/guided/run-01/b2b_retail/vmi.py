"""Vendor-managed inventory: replenishment configs, store consumption and POs.

A VMI config binds one `(supplier_id, store_id, sku_id)` to the DC that serves it,
the days of cover the supplier is allowed to hold and the price it charges.
Stores report what they consumed each day; a `vmi_replenish` converts the
supplier's quantity into EACH with that supplier's pack, caps it at the trailing
seven-day consumption projected over the configured days of cover, and then
reserves DC stock and charges store credit exactly like any other store PO.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from b2b_retail.clock import BusinessClock, resolve_as_of_date
from b2b_retail.credit import CreditBook
from b2b_retail.errors import (
    duplicate_id,
    insufficient_stock,
    location_frozen,
    vmi_cap_exceeded,
    vmi_config_not_found,
)
from b2b_retail.ledger import MovementStamp, StockLedger, dc_available_bucket
from b2b_retail.master_data import MasterData
from b2b_retail.order_rules import OrderRulesService, require_exact_multiple
from b2b_retail.outbox import EVENT_PO_RESERVED, EventOutbox
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.replenishment import (
    PO_STATUS_RESERVED,
    PoLine,
    PurchaseOrder,
    PurchaseOrderBook,
    supplier_charges,
)
from b2b_retail.uom import convert_to_each
from b2b_retail.vendor_packs import VendorPackService

# The replenishment cap is trailing consumption over one week, scaled by the
# config's days of cover: `max_replenish_each = trailing_7d_each * cover_days // 7`.
CONSUMPTION_WINDOW_DAYS = 7


@dataclass(frozen=True)
class VmiConfigDraft:
    """A shape-validated `set_vmi_config` request, before any business rule."""

    supplier_id: str
    store_id: str
    sku_id: str
    dc_id: str
    cover_days: int
    unit_price: int


@dataclass(frozen=True)
class VmiConfig:
    """An immutable VMI replenishment configuration for one supplier/store/SKU."""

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


@dataclass(frozen=True)
class ConsumptionDraft:
    """A shape-validated `report_store_consumption` request."""

    store_id: str
    sku_id: str
    consumed_each: int
    day: str


@dataclass(frozen=True)
class ConsumptionReport:
    """The immutable outcome of one consumption report, totalled per day."""

    store_id: str
    sku_id: str
    day: str
    total_consumed_day_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "day": self.day,
            "total_consumed_day_each": self.total_consumed_day_each,
        }


@dataclass(frozen=True)
class VmiReplenishDraft:
    """A shape-validated `vmi_replenish` request, before any business rule.

    `as_of_date` is optional: when omitted the business clock supplies it.
    """

    po_id: str
    supplier_id: str
    store_id: str
    sku_id: str
    quantity: int
    unit: str
    as_of_date: str | None = None


@dataclass(frozen=True)
class VmiReplenishment:
    """The immutable outcome of one successful VMI replenishment."""

    po_id: str
    supplier_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_cost: int
    max_replenish_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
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


class VmiConfigBook:
    """Owns VMI configs keyed by `(supplier_id, store_id, sku_id)`; one per system."""

    def __init__(self) -> None:
        self._configs: dict[tuple[str, str, str], VmiConfig] = {}

    def put(self, config: VmiConfig) -> VmiConfig:
        """Store `config`, replacing any config the same three ids already had."""
        self._configs[(config.supplier_id, config.store_id, config.sku_id)] = config
        return config

    def find(
        self, supplier_id: str, store_id: str, sku_id: str
    ) -> VmiConfig | None:
        """Return the config for the triple, or None when none is configured."""
        return self._configs.get((supplier_id, store_id, sku_id))


class ConsumptionBook:
    """Owns reported store consumption per `(store_id, sku_id, day)`; one per system."""

    def __init__(self) -> None:
        self._consumed: dict[tuple[str, str], dict[str, int]] = {}

    def add(self, store_id: str, sku_id: str, day: str, consumed_each: int) -> int:
        """Accumulate one day's consumption and return that day's new total."""
        days = self._consumed.setdefault((store_id, sku_id), {})
        days[day] = days.get(day, 0) + consumed_each
        return days[day]

    def trailing_each(
        self, store_id: str, sku_id: str, as_of_date: str, days: int
    ) -> int:
        """Total consumption of the `days` days ending on `as_of_date`, inclusive."""
        window_start = (
            date.fromisoformat(as_of_date) - timedelta(days=days - 1)
        ).isoformat()
        return sum(
            consumed_each
            for day, consumed_each in self._consumed.get(
                (store_id, sku_id), {}
            ).items()
            if window_start <= day <= as_of_date
        )


class VmiService:
    """Configures VMI, records store consumption and replenishes on the cap."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        freezes: FreezeRegistry,
        vendor_packs: VendorPackService,
        order_rules: OrderRulesService,
        clock: BusinessClock,
        configs: VmiConfigBook,
        consumption: ConsumptionBook,
        outbox: EventOutbox,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._freezes = freezes
        self._vendor_packs = vendor_packs
        self._order_rules = order_rules
        self._clock = clock
        self._configs = configs
        self._consumption = consumption
        self._outbox = outbox

    def set_config(self, draft: VmiConfigDraft) -> VmiConfig:
        """Store or replace one VMI config after validating both parties."""
        sku = self._master_data.require_sku(draft.sku_id)
        supplier = self._master_data.require_supplier(draft.supplier_id)
        store = self._master_data.require_store(draft.store_id)
        dc = self._master_data.require_dc(draft.dc_id)
        # The pack resolution contract is the one rule for "does this supplier
        # supply this SKU": the SKU's own supplier, or a registered vendor pack.
        self._vendor_packs.resolve(sku, supplier.supplier_id)
        return self._configs.put(
            VmiConfig(
                supplier_id=supplier.supplier_id,
                store_id=store.store_id,
                sku_id=sku.sku_id,
                dc_id=dc.dc_id,
                cover_days=draft.cover_days,
                unit_price=draft.unit_price,
            )
        )

    def report_consumption(self, draft: ConsumptionDraft) -> ConsumptionReport:
        """Accumulate one store's consumption of one SKU on one day."""
        store = self._master_data.require_store(draft.store_id)
        sku = self._master_data.require_sku(draft.sku_id)
        total = self._consumption.add(
            store.store_id, sku.sku_id, draft.day, draft.consumed_each
        )
        return ConsumptionReport(
            store_id=store.store_id,
            sku_id=sku.sku_id,
            day=draft.day,
            total_consumed_day_each=total,
        )

    def replenish(
        self, draft: VmiReplenishDraft, *, stamp: MovementStamp
    ) -> VmiReplenishment:
        """Reserve a consumption-capped VMI PO against stock and store credit.

        Every rule (unique PO id, configured triple, conversion, consumption cap,
        order multiple, freeze, availability and credit) is checked before any
        ledger, credit or book state changes, so a rejection is atomic.
        """
        if self._orders.exists(draft.po_id):
            raise duplicate_id("po", draft.po_id)
        config = self._configs.find(
            draft.supplier_id, draft.store_id, draft.sku_id
        )
        if config is None:
            raise vmi_config_not_found(
                draft.supplier_id, draft.store_id, draft.sku_id
            )
        sku = self._master_data.require_sku(config.sku_id)
        dc = self._master_data.require_dc(config.dc_id)
        store = self._master_data.require_store(config.store_id)
        as_of_date = resolve_as_of_date(self._clock, draft.as_of_date)
        pack = self._vendor_packs.resolve(sku, config.supplier_id)
        quantity_each = convert_to_each(pack, draft.quantity, draft.unit)
        max_replenish_each = self._max_replenish_each(config, as_of_date)
        if quantity_each > max_replenish_each:
            raise vmi_cap_exceeded(
                store.store_id, sku.sku_id, quantity_each, max_replenish_each
            )
        require_exact_multiple(
            quantity_each,
            self._order_rules.order_multiple_each(sku.sku_id),
            "quantity_each",
        )
        if self._freezes.is_frozen(dc.dc_id, sku.sku_id):
            raise location_frozen(dc.dc_id, sku.sku_id)
        bucket = dc_available_bucket(dc.dc_id)
        available = self._ledger.balance(bucket, sku.sku_id)
        if available < quantity_each:
            raise insufficient_stock(bucket, sku.sku_id, available, quantity_each)
        total_cost = quantity_each * config.unit_price
        # A VMI replenishment is charged to the configured supplier's bucket.
        lines = (
            PoLine(
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                supplier_id=config.supplier_id,
                unit_price=config.unit_price,
            ),
        )
        charges = supplier_charges(lines)
        self._credit.require_charges(store, charges)
        self._ledger.record_reservations(
            dc.dc_id,
            [(sku.sku_id, quantity_each)],
            meta=stamp.for_entity(draft.po_id),
        )
        self._credit.charge_all(store.store_id, charges)
        self._orders.add(
            PurchaseOrder(
                po_id=draft.po_id,
                store_id=store.store_id,
                dc_id=dc.dc_id,
                status=PO_STATUS_RESERVED,
                total_cost=total_cost,
                lines=lines,
                credit_charges=charges,
                # A VMI config prices in the base currency, so its original and
                # base totals agree.
                original_total_cost=total_cost,
            )
        )
        self._outbox.append(
            event_type=EVENT_PO_RESERVED,
            entity_id=draft.po_id,
            store_id=store.store_id,
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
        )
        return VmiReplenishment(
            po_id=draft.po_id,
            supplier_id=config.supplier_id,
            store_id=store.store_id,
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            total_cost=total_cost,
            max_replenish_each=max_replenish_each,
            status=PO_STATUS_RESERVED,
        )

    def _max_replenish_each(self, config: VmiConfig, as_of_date: str) -> int:
        """Cap this config's replenishment at its consumption over cover days."""
        trailing_each = self._consumption.trailing_each(
            config.store_id,
            config.sku_id,
            as_of_date,
            CONSUMPTION_WINDOW_DAYS,
        )
        return trailing_each * config.cover_days // CONSUMPTION_WINDOW_DAYS
