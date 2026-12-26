"""Vendor-managed inventory: agreements, store consumption, and capped replenishment."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .clock import BusinessClock, resolve_as_of_date
from .contract import (
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .dates import add_days, optional_iso_date, require_iso_date
from .fx import CurrencyService
from .ledger import (
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import MasterData
from .order_rules import OrderRules
from .reconciliation import FreezeRegistry
from .replenishment import PoLine, ReplenishmentService, supplier_charges
from .uom import require_unit
from .validation import (
    require_non_negative_int,
    require_positive_int,
    require_text,
)

# Length of the trailing consumption window a replenishment cap is derived from.
TRAILING_CONSUMPTION_DAYS = 7


@dataclass(frozen=True)
class VmiConfig:
    """A vendor-managed inventory agreement for one (supplier, store, SKU) triple."""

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


class VmiService:
    """VMI configuration, store consumption reporting, and capped replenishment."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        order_rules: OrderRules,
        replenishment: ReplenishmentService,
        clock: BusinessClock,
        credit: CreditRegistry,
        currency: CurrencyService,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._order_rules = order_rules
        self._replenishment = replenishment
        self._clock = clock
        self._credit = credit
        self._currency = currency
        self._configs: dict[tuple[str, str, str], VmiConfig] = {}
        self._consumption: dict[tuple[str, str, str], int] = {}

    # --- configuration ----------------------------------------------------

    def set_config(
        self,
        *,
        supplier_id: str,
        store_id: str,
        sku_id: str,
        dc_id: str,
        cover_days: int,
        unit_price: int,
    ) -> dict[str, Any]:
        """Create or replace the VMI agreement for `(supplier_id, store_id, sku_id)`."""
        sku = self._master.require_sku(sku_id)
        # Validates the supplier is the SKU's default supplier or has a vendor pack.
        self._master.resolve_pack(sku.sku_id, supplier_id)
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        config = VmiConfig(
            supplier_id=supplier_id,
            store_id=store_id,
            sku_id=sku.sku_id,
            dc_id=dc_id,
            cover_days=cover_days,
            unit_price=unit_price,
        )
        self._configs[(supplier_id, store_id, sku.sku_id)] = config
        return config.to_dict()

    # --- consumption ------------------------------------------------------

    def report_consumption(
        self, *, store_id: str, sku_id: str, consumed_each: int, day: str
    ) -> dict[str, Any]:
        """Accumulate one day of store consumption for `(store_id, sku_id)`."""
        self._master.require_store(store_id)
        sku = self._master.require_sku(sku_id)
        key = (store_id, sku.sku_id, day)
        total = self._consumption.get(key, 0) + consumed_each
        self._consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku.sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    def trailing_consumption_each(
        self, store_id: str, sku_id: str, as_of_date: str
    ) -> int:
        """Reported consumption across `[as_of_date - 6 days, as_of_date]` inclusive."""
        window_start = add_days(as_of_date, -(TRAILING_CONSUMPTION_DAYS - 1))
        return sum(
            total
            for (owner_store_id, owner_sku_id, day), total in self._consumption.items()
            if owner_store_id == store_id
            and owner_sku_id == sku_id
            and window_start <= day <= as_of_date
        )

    # --- replenishment ----------------------------------------------------

    def replenish(
        self,
        *,
        po_id: str,
        supplier_id: str,
        store_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        as_of_date: str | None = None,
    ) -> dict[str, Any]:
        """Reserve a VMI replenishment PO capped by trailing store consumption."""
        config = self._require_config(supplier_id, store_id, sku_id)
        resolved_as_of = resolve_as_of_date(as_of_date, self._clock, "as_of_date")
        self._replenishment.require_new_po_id(po_id)
        quantity_each = self._master.resolve_pack(config.sku_id, supplier_id).to_each(
            quantity, unit
        )
        max_replenish_each = self._max_replenish_each(config, resolved_as_of)
        if quantity_each > max_replenish_each:
            raise DomainError(
                ERROR_VALIDATION,
                f"Quantity {quantity_each} each exceeds the VMI cap of "
                f"{max_replenish_each} each for SKU '{config.sku_id}' at store "
                f"'{config.store_id}' on {resolved_as_of}.",
            )
        self._order_rules.require_order_multiple(config.sku_id, quantity_each)
        self._freezes.require_unfrozen(config.dc_id, (config.sku_id,))
        # The agreement's unit price is explicit, but it is still charged in the
        # base currency at the store's effective rate.
        quote = self._currency.quote(store_id)
        line = PoLine.single(
            config.sku_id, supplier_id, quantity_each, config.unit_price
        )
        self._credit.require_available_for(
            store_id, quote.base_costs(supplier_charges((line,)))
        )

        # record_many validates availability (and movement-id uniqueness) before
        # applying anything, so a rejected replenishment leaves zero state behind.
        self._ledger.record_many(
            (
                MovementRequest(
                    movement_id=f"PO:{po_id}:0",
                    from_bucket=dc_available_bucket(config.dc_id),
                    to_bucket=dc_reserved_bucket(config.dc_id),
                    sku_id=config.sku_id,
                    quantity_each=quantity_each,
                    cause_id=po_id,
                ),
            )
        )
        order = self._replenishment.record_reserved_order(
            po_id=po_id,
            store_id=store_id,
            dc_id=config.dc_id,
            quote=quote,
            lines=(line,),
        )
        return {
            "po_id": order.po_id,
            "supplier_id": supplier_id,
            "store_id": order.store_id,
            "dc_id": order.dc_id,
            "sku_id": config.sku_id,
            "quantity_each": quantity_each,
            "total_cost": order.total_cost,
            "max_replenish_each": max_replenish_each,
            "status": order.status,
        }

    def _max_replenish_each(self, config: VmiConfig, as_of_date: str) -> int:
        """The single VMI cap rule: `(trailing_7d_each * cover_days) // 7`."""
        trailing_each = self.trailing_consumption_each(
            config.store_id, config.sku_id, as_of_date
        )
        return (trailing_each * config.cover_days) // TRAILING_CONSUMPTION_DAYS

    def _require_config(
        self, supplier_id: str, store_id: str, sku_id: str
    ) -> VmiConfig:
        sku = self._master.require_sku(sku_id)
        config = self._configs.get((supplier_id, store_id, sku.sku_id))
        if config is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No VMI configuration for supplier '{supplier_id}', store "
                f"'{store_id}', and SKU '{sku.sku_id}'.",
            )
        return config

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every VMI config and the consumption history."""
        return copy.deepcopy(
            {"configs": self._configs, "consumption": self._consumption}
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace the configs and consumption history with fresh deep copies."""
        state = copy.deepcopy(snapshot)
        self._configs = state["configs"]
        self._consumption = state["consumption"]


# --- operation handlers ---------------------------------------------------


def _set_vmi_config(service: VmiService, request: Request) -> dict[str, Any]:
    return service.set_config(
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        store_id=require_text(request.get("store_id"), "store_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        cover_days=require_positive_int(request.get("cover_days"), "cover_days"),
        unit_price=require_non_negative_int(request.get("unit_price"), "unit_price"),
    )


def _report_store_consumption(service: VmiService, request: Request) -> dict[str, Any]:
    return service.report_consumption(
        store_id=require_text(request.get("store_id"), "store_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        consumed_each=require_positive_int(
            request.get("consumed_each"), "consumed_each"
        ),
        day=require_iso_date(request.get("day"), "day"),
    )


def _vmi_replenish(service: VmiService, request: Request) -> dict[str, Any]:
    return service.replenish(
        po_id=require_text(request.get("po_id"), "po_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        store_id=require_text(request.get("store_id"), "store_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def handlers(service: VmiService) -> dict[str, Handler]:
    return {
        "set_vmi_config": lambda request: _set_vmi_config(service, request),
        "report_store_consumption": lambda request: _report_store_consumption(
            service, request
        ),
        "vmi_replenish": lambda request: _vmi_replenish(service, request),
    }
