"""Vendor-Managed Inventory (VMI) replenishment.

Suppliers replenish store stock against a per-(supplier, store, SKU) VMI
agreement.  Replenishment is capped by trailing 7-day store consumption scaled
by the configured days of cover, and follows the same reservation, freeze and
credit invariants as ordinary store purchase orders.
"""

import datetime

from .errors import DomainError
from .ledger import dc_available, dc_reserved
from .orders import RESERVED
from .validation import (
    require_date,
    require_int,
    require_positive_int,
    require_str,
    require_unit,
    resolve_as_of_date,
)


def _as_date(iso_date):
    return datetime.date(
        int(iso_date[0:4]), int(iso_date[5:7]), int(iso_date[8:10])
    )


class VmiService:
    """VMI agreements, store consumption reports and capped replenishment."""

    def __init__(
        self, master, ledger, reconciliation, orders, clock=None, outbox=None
    ):
        self.master = master
        self.ledger = ledger
        self.reconciliation = reconciliation
        self.orders = orders
        self.clock = clock
        self.outbox = outbox
        # (supplier_id, store_id, sku_id) -> config dict
        self.configs = {}
        # (store_id, sku_id, day) -> accumulated consumed_each
        self.consumption = {}

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _trailing_7d(self, store_id, sku_id, as_of_date):
        end = _as_date(as_of_date)
        start = end - datetime.timedelta(days=6)
        total = 0
        for offset in range(7):
            day = (start + datetime.timedelta(days=offset)).isoformat()
            total += self.consumption.get((store_id, sku_id, day), 0)
        return total

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def set_vmi_config(self, request):
        supplier_id = require_str(request, "supplier_id")
        store_id = require_str(request, "store_id")
        sku_id = require_str(request, "sku_id")
        dc_id = require_str(request, "dc_id")
        cover_days = require_int(request, "cover_days", minimum=1)
        unit_price = require_int(request, "unit_price", minimum=0)

        sku = self.master.get_sku(sku_id)
        self.master.get_store(store_id)
        self.master.get_dc(dc_id)
        # Rejects suppliers that are neither the SKU's default supplier nor
        # carry a registered vendor pack for the SKU.
        self.master.resolve_pack(sku, supplier_id)

        config = {
            "supplier_id": supplier_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "dc_id": dc_id,
            "cover_days": cover_days,
            "unit_price": unit_price,
        }
        self.configs[(supplier_id, store_id, sku_id)] = dict(config)
        return dict(config)

    def report_store_consumption(self, request):
        store_id = require_str(request, "store_id")
        sku_id = require_str(request, "sku_id")
        consumed_each = require_positive_int(request, "consumed_each")
        day = require_date(request, "day")

        self.master.get_store(store_id)
        self.master.get_sku(sku_id)

        key = (store_id, sku_id, day)
        total = self.consumption.get(key, 0) + consumed_each
        self.consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    def vmi_replenish(self, request):
        po_id = require_str(request, "po_id")
        supplier_id = require_str(request, "supplier_id")
        store_id = require_str(request, "store_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)
        as_of_date = resolve_as_of_date(request, self.clock)

        config = self.configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise DomainError(
                "NOT_FOUND",
                f"no VMI config for ({supplier_id}, {store_id}, {sku_id})",
            )
        if po_id in self.orders.pos:
            raise DomainError("DUPLICATE", f"po_id already exists: {po_id}")

        self.master.get_store(store_id)
        sku = self.master.get_sku(sku_id)
        dc_id = config["dc_id"]

        quantity_each = self.master.to_each(
            sku, quantity, unit, supplier_id=supplier_id
        )

        if self.reconciliation.is_frozen(dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN", f"sku {sku_id} is frozen at {dc_id}"
            )

        mult = self.master.get_order_multiple(sku_id)
        if quantity_each % mult != 0:
            raise DomainError(
                "VALIDATION_ERROR",
                f"quantity_each {quantity_each} for {sku_id} must be a "
                f"multiple of {mult}",
            )

        trailing_7d_each = self._trailing_7d(store_id, sku_id, as_of_date)
        max_replenish_each = (trailing_7d_each * config["cover_days"]) // 7
        if quantity_each > max_replenish_each:
            raise DomainError(
                "VMI_LIMIT_EXCEEDED",
                f"quantity_each {quantity_each} exceeds VMI cap "
                f"{max_replenish_each}",
            )

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        if self.ledger.balance(available_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient available stock for {sku_id} in {dc_id}",
            )

        total_cost = quantity_each * config["unit_price"]
        charges = {supplier_id: total_cost}
        self.master.credit.check(store_id, charges)

        # All invariants satisfied - apply atomically.
        movement_id = self.ledger.next_movement_id(f"PO:{po_id}")
        self.ledger.apply(
            movement_id, available_bucket, reserved_bucket, sku_id, quantity_each
        )
        self.master.credit.charge(store_id, charges)

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "supplier_id": supplier_id,
            "status": RESERVED,
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
            "unit_price": config["unit_price"],
            "expires_at": None,
            "sku_suppliers": {sku_id: {supplier_id: quantity_each}},
            "credit_charges": dict(charges),
        }
        self.orders.pos[po_id] = po
        if self.outbox is not None:
            self.outbox.append(
                "PO_RESERVED",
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
            "status": RESERVED,
        }
