"""Vendor-managed inventory: agreements, store consumption and replenishment.

A VMI agreement binds one ``(supplier, store, sku)`` triple to a serving DC, a
days-of-cover target and a unit price.  Stores report their consumption daily;
replenishment may then reserve at most the trailing seven-day consumption
scaled to the configured cover, and is capped by the same order rules, freezes,
DC stock and store credit as every other store PO — the resulting PO is an
ordinary ``RESERVED`` store PO.
"""

from datetime import date, timedelta

from .clock import resolve_as_of_date
from .constants import PO_STATUS_RESERVED, dc_available_bucket
from .ledger import require_bucket_stock
from .master_data import convert_to_each
from .purchasing import po_line_detail
from .reconciliation import require_unfrozen
from .validation import (
    DomainError,
    require_field,
    require_int_field,
    require_iso_date_field,
    require_str_field,
)

# Consumption is measured over a trailing week, then scaled to ``cover_days``.
TRAILING_CONSUMPTION_DAYS = 7


def _config_key(supplier_id, store_id, sku_id):
    """Key identifying one VMI agreement (replaced wholesale on reconfigure)."""
    return (supplier_id, store_id, sku_id)


class VmiService:
    """VMI configuration, consumption history and capped replenishment."""

    def __init__(self, master_data, ledger, freezes, replenishment, clock):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._replenishment = replenishment
        self._clock = clock
        self._configs = {}
        self._consumption = {}

    # ------------------------------------------------------------------
    # VMI agreements
    # ------------------------------------------------------------------
    def set_vmi_config(self, request):
        supplier_id = require_str_field(request, "supplier_id")
        store_id = require_str_field(request, "store_id")
        sku_id = require_str_field(request, "sku_id")
        dc_id = require_str_field(request, "dc_id")
        cover_days = require_int_field(request, "cover_days", minimum=1)
        unit_price = require_int_field(request, "unit_price", minimum=0)

        self._master.require_supplier(supplier_id)
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        # The supplier must be the SKU's default supplier or carry a vendor pack.
        self._master.resolve_pack(sku, supplier_id)

        config = {
            "supplier_id": supplier_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "dc_id": dc_id,
            "cover_days": cover_days,
            "unit_price": unit_price,
        }
        self._configs[_config_key(supplier_id, store_id, sku_id)] = config
        return dict(config)

    # ------------------------------------------------------------------
    # Store consumption reporting
    # ------------------------------------------------------------------
    def report_store_consumption(self, request):
        store_id = require_str_field(request, "store_id")
        sku_id = require_str_field(request, "sku_id")
        consumed_each = require_int_field(request, "consumed_each", minimum=1)
        day = require_iso_date_field(request, "day")

        self._master.require_store(store_id)
        self._master.require_sku(sku_id)

        key = (store_id, sku_id, day)
        total = self._consumption.get(key, 0) + consumed_each
        self._consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    # ------------------------------------------------------------------
    # Capped replenishment
    # ------------------------------------------------------------------
    def vmi_replenish(self, request):
        po_id = require_str_field(request, "po_id")
        supplier_id = require_str_field(request, "supplier_id")
        store_id = require_str_field(request, "store_id")
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")
        as_of_date = resolve_as_of_date(request, self._clock)

        config = self._require_config(supplier_id, store_id, sku_id)
        self._replenishment.require_po_unique(po_id)

        sku = self._master.require_sku(sku_id)
        pack = self._master.resolve_pack(sku, supplier_id)
        quantity_each = convert_to_each(pack, quantity, unit)

        trailing_7d_each = self._trailing_consumption_each(
            store_id, sku_id, as_of_date
        )
        max_replenish_each = (
            trailing_7d_each * config["cover_days"]
        ) // TRAILING_CONSUMPTION_DAYS
        if quantity_each > max_replenish_each:
            raise DomainError(
                "VMI_CAP_EXCEEDED",
                f"quantity_each {quantity_each} exceeds the VMI cap "
                f"{max_replenish_each} for sku '{sku_id}' on store '{store_id}'",
            )
        self._master.require_order_multiple(sku_id, quantity_each)

        dc_id = config["dc_id"]
        require_unfrozen(self._freezes, dc_id, sku_id)
        require_bucket_stock(
            self._ledger, dc_available_bucket(dc_id), sku_id, quantity_each
        )
        total_cost = quantity_each * config["unit_price"]

        # Every rule holds: the shared reservation path checks and charges the
        # credit of the agreement's supplier, reserves the stock and records an
        # ordinary RESERVED store PO, so a rejected replenishment leaves no
        # trace anywhere.
        self._replenishment.reserve_po(
            po_id,
            store_id,
            dc_id,
            config["unit_price"],
            [po_line_detail(sku_id, supplier_id, quantity_each)],
        )
        return {
            "po_id": po_id,
            "supplier_id": supplier_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_cost": total_cost,
            "max_replenish_each": max_replenish_each,
            "status": PO_STATUS_RESERVED,
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _require_config(self, supplier_id, store_id, sku_id):
        config = self._configs.get(_config_key(supplier_id, store_id, sku_id))
        if config is None:
            raise DomainError(
                "VMI_CONFIG_NOT_FOUND",
                f"no VMI config for supplier '{supplier_id}', store "
                f"'{store_id}' and sku '{sku_id}'",
            )
        return config

    def _trailing_consumption_each(self, store_id, sku_id, as_of_date):
        """Consumption of ``(store_id, sku_id)`` over the trailing seven days."""
        as_of = date.fromisoformat(as_of_date)
        total = 0
        for offset in range(TRAILING_CONSUMPTION_DAYS):
            day = (as_of - timedelta(days=offset)).isoformat()
            total += self._consumption.get((store_id, sku_id, day), 0)
        return total
