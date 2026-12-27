"""Vendor-Managed Inventory (VMI): configs, store consumption and replenishment.

A VMI config pins a ``(supplier_id, store_id, sku_id)`` agreement to a DC, a
days-of-cover target and a per-EACH unit price.  Stores report daily
consumption; suppliers then replenish with a quantity capped by the trailing
7-day consumption scaled to ``cover_days``::

    max_replenish_each = (trailing_7d_each * cover_days) // 7

Replenishment is a normal ``RESERVED`` store PO: stock moves from
``DC:<dc_id>:AVAILABLE`` to ``DC:<dc_id>:RESERVED`` and the store credit used
is increased by ``quantity_each * unit_price``.  Every rejection happens
before any ledger / credit / PO mutation.
"""

from .clock import add_days, resolve_as_of_date, resolve_ttl_days
from .constants import dc_available_bucket, dc_reserved_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    NOT_FOUND,
    VALIDATION_ERROR,
)
from .outbox import PO_RESERVED
from .validation import (
    require_iso_date,
    require_non_empty_str,
    require_strict_int,
    require_unit,
)

#: Length of the trailing consumption window (inclusive day span).
CONSUMPTION_WINDOW_DAYS = 7


class VmiEngine:
    """VMI config + consumption registry and replenishment (one per system)."""

    def __init__(
        self, master, ledger, freeze_registry, replenishment, clock, credit, outbox
    ):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry
        self._replenishment = replenishment
        self._clock = clock
        self._credit = credit
        self._outbox = outbox
        self._configs = {}  # (supplier_id, store_id, sku_id) -> config
        self._consumption = {}  # (store_id, sku_id, day) -> consumed each

    # -------------------------------------------------------------- lookups
    def vmi_config(self, supplier_id, store_id, sku_id):
        """Return the live config for the trio, or ``None``."""
        return self._configs.get((supplier_id, store_id, sku_id))

    def trailing_consumption_each(self, store_id, sku_id, as_of_date):
        """Consumption summed over ``[as_of_date - 6d, as_of_date]`` (7 days)."""
        total = 0
        for offset in range(CONSUMPTION_WINDOW_DAYS):
            day = add_days(as_of_date, -offset)
            total += self._consumption.get((store_id, sku_id, day), 0)
        return total

    # ----------------------------------------------------------- operations
    def set_vmi_config(self, request):
        supplier_id = require_non_empty_str(request, "supplier_id")
        store_id = require_non_empty_str(request, "store_id")
        sku_id = require_non_empty_str(request, "sku_id")
        dc_id = require_non_empty_str(request, "dc_id")
        cover_days = require_strict_int(request, "cover_days", minimum=1)
        unit_price = require_strict_int(request, "unit_price", minimum=0)

        sku = self._master.require_sku(sku_id)
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        # supplier must be the SKU's default supplier or a registered vendor pack
        self._master.require_linked_supplier(sku, supplier_id)

        config = {
            "supplier_id": supplier_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "dc_id": dc_id,
            "cover_days": cover_days,
            "unit_price": unit_price,
        }
        self._configs[(supplier_id, store_id, sku_id)] = config
        return dict(config)

    def report_store_consumption(self, request):
        store_id = require_non_empty_str(request, "store_id")
        sku_id = require_non_empty_str(request, "sku_id")
        consumed_each = require_strict_int(request, "consumed_each", minimum=1)
        day = require_iso_date(request, "day")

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

    def vmi_replenish(self, request):
        po_id = require_non_empty_str(request, "po_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        store_id = require_non_empty_str(request, "store_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")

        config = self._configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise ApiError(
                NOT_FOUND,
                "no vmi config for supplier {} store {} sku {}".format(
                    supplier_id, store_id, sku_id
                ),
            )
        if self._replenishment.po_exists(po_id):
            raise ApiError(DUPLICATE_ID, "po already exists: {}".format(po_id))

        as_of_date = resolve_as_of_date(request, self._clock)

        self._master.require_store(store_id)
        dc_id = config["dc_id"]
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)

        quantity_each = self._master.quantity_each(sku, quantity, unit, supplier_id)

        trailing_7d_each = self.trailing_consumption_each(
            store_id, sku_id, as_of_date
        )
        max_replenish_each = (trailing_7d_each * config["cover_days"]) // 7
        if quantity_each > max_replenish_each:
            raise ApiError(
                VALIDATION_ERROR,
                "quantity_each {} exceeds max_replenish_each {} (trailing 7d "
                "consumption {} each over {} cover days)".format(
                    quantity_each,
                    max_replenish_each,
                    trailing_7d_each,
                    config["cover_days"],
                ),
            )

        multiple = self._master.order_multiple_each(sku_id)
        if quantity_each % multiple != 0:
            raise ApiError(
                VALIDATION_ERROR,
                "quantity_each {} for sku {} must be a multiple of "
                "order_multiple_each {}".format(quantity_each, sku_id, multiple),
            )

        if self._freeze.is_frozen(dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(dc_id, sku_id),
            )

        available_bucket = dc_available_bucket(dc_id)
        available = self._ledger.balance(available_bucket, sku_id)
        if available < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient available stock for sku {} in dc {} "
                "(have {}, need {})".format(sku_id, dc_id, available, quantity_each),
            )

        total_cost = quantity_each * config["unit_price"]
        # --- credit invariant: enforced on the (store, supplier) bucket
        self._credit.require_headroom(store_id, supplier_id, total_cost)

        expires_at = resolve_ttl_days(request, self._clock)

        # --- commit: reserve stock, charge credit and store a RESERVED PO
        reserved_bucket = dc_reserved_bucket(dc_id)
        movement_id = self._ledger.unique_movement_id(
            "VMI:{}:{}".format(po_id, sku_id)
        )
        self._ledger.record(
            movement_id, available_bucket, reserved_bucket, sku_id, quantity_each
        )
        self._credit.charge(store_id, supplier_id, total_cost)
        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._replenishment.put_po(po)
        self._replenishment.record_unit_price(po_id, config["unit_price"])
        self._replenishment.set_po_expires_at(po_id, expires_at)
        self._replenishment.record_po_charge(
            po_id,
            {supplier_id: total_cost},
            {sku_id: [(supplier_id, quantity_each)]},
        )
        self._outbox.append(
            PO_RESERVED,
            po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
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
            "status": "RESERVED",
        }


__all__ = ["VmiEngine", "CONSUMPTION_WINDOW_DAYS"]
