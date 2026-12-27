"""Vendor-Managed Inventory: config, store consumption, and VMI replenishment.

A VMI config binds ``(supplier_id, store_id, sku_id)`` to a serving ``dc_id``,
a ``cover_days`` horizon, and a ``unit_price``. Store consumption is
accumulated per ``(store_id, sku_id, day)`` and caps each replenishment at the
trailing 7-day demand scaled by the cover horizon:
``max_replenish_each = (trailing_7d_each * cover_days) // 7``.
"""

import datetime

from . import credit, outbox
from .clock import resolve_as_of_date
from .errors import DomainError
from .master_data import require_dc, require_sku, require_store
from .order_rules import order_multiple_for, require_multiple
from .reconciliation import is_frozen
from .uom import convert_supplier_quantity, is_valid_supplier_for_sku
from .validation import (
    dc_available_bucket,
    dc_reserved_bucket,
    get_iso_date,
    get_non_negative_int,
    get_nonempty_str,
    get_positive_int,
    get_unit,
)

PO_STATUS_RESERVED = "RESERVED"
CONSUMPTION_WINDOW_DAYS = 7


# --- Date / consumption helpers ---------------------------------------------
def _to_date(value):
    return datetime.date(
        int(value[0:4]), int(value[5:7]), int(value[8:10])
    )


def trailing_consumption_each(state, store_id, sku_id, as_of_date):
    """Sum reported consumption over ``[as_of - 6 days, as_of]`` inclusive."""
    as_of = _to_date(as_of_date)
    start = as_of - datetime.timedelta(days=CONSUMPTION_WINDOW_DAYS - 1)
    total = 0
    for (owner_store, owner_sku, day), consumed in state.store_consumption.items():
        if owner_store != store_id or owner_sku != sku_id:
            continue
        day_date = _to_date(day)
        if start <= day_date <= as_of:
            total += consumed
    return total


# --- Operations -------------------------------------------------------------
def op_set_vmi_config(state, request):
    """Create or replace the VMI config for ``(supplier, store, sku)``."""
    supplier_id = get_nonempty_str(request, "supplier_id")
    store_id = get_nonempty_str(request, "store_id")
    sku_id = get_nonempty_str(request, "sku_id")
    dc_id = get_nonempty_str(request, "dc_id")
    cover_days = get_positive_int(request, "cover_days")
    unit_price = get_non_negative_int(request, "unit_price")

    require_store(state, store_id)
    require_dc(state, dc_id)
    sku = require_sku(state, sku_id)
    if not is_valid_supplier_for_sku(state, sku, supplier_id):
        raise DomainError(
            "INVALID_ARGUMENT",
            f"supplier {supplier_id} is not a valid supplier for sku {sku_id}",
        )

    record = {
        "supplier_id": supplier_id,
        "store_id": store_id,
        "sku_id": sku_id,
        "dc_id": dc_id,
        "cover_days": cover_days,
        "unit_price": unit_price,
    }
    state.vmi_configs[(supplier_id, store_id, sku_id)] = record
    return dict(record)


def op_report_store_consumption(state, request):
    """Accumulate store consumption for ``(store, sku, day)``."""
    store_id = get_nonempty_str(request, "store_id")
    sku_id = get_nonempty_str(request, "sku_id")
    consumed_each = get_positive_int(request, "consumed_each")
    day = get_iso_date(request, "day")

    require_store(state, store_id)
    require_sku(state, sku_id)

    key = (store_id, sku_id, day)
    total = state.store_consumption.get(key, 0) + consumed_each
    state.store_consumption[key] = total
    return {
        "store_id": store_id,
        "sku_id": sku_id,
        "day": day,
        "total_consumed_day_each": total,
    }


def op_vmi_replenish(state, request):
    """Supplier-initiated replenishment PO capped by trailing 7-day demand."""
    po_id = get_nonempty_str(request, "po_id")
    supplier_id = get_nonempty_str(request, "supplier_id")
    store_id = get_nonempty_str(request, "store_id")
    sku_id = get_nonempty_str(request, "sku_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    as_of_date = resolve_as_of_date(state, request)

    require_store(state, store_id)
    sku = require_sku(state, sku_id)
    config = state.vmi_configs.get((supplier_id, store_id, sku_id))
    if config is None:
        raise DomainError(
            "NOT_FOUND",
            f"no vmi config for supplier {supplier_id}, store {store_id}, "
            f"sku {sku_id}",
        )
    if po_id in state.pos:
        raise DomainError("DUPLICATE_ID", f"po already exists: {po_id}")

    dc_id = config["dc_id"]
    cover_days = config["cover_days"]
    unit_price = config["unit_price"]

    quantity_each = convert_supplier_quantity(
        state, sku, quantity, unit, supplier_id
    )
    require_multiple(
        order_multiple_for(state, sku_id), quantity_each, sku_id, "vmi po"
    )

    trailing_7d_each = trailing_consumption_each(
        state, store_id, sku_id, as_of_date
    )
    max_replenish_each = (trailing_7d_each * cover_days) // 7
    if quantity_each > max_replenish_each:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"vmi replenishment quantity {quantity_each} for sku {sku_id} at "
            f"store {store_id} exceeds max_replenish_each={max_replenish_each} "
            f"(trailing_7d_each={trailing_7d_each}, cover_days={cover_days})",
        )

    if is_frozen(state, dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {dc_id} is frozen "
            f"pending reconciliation",
        )

    available_bucket = dc_available_bucket(dc_id)
    available = state.ledger.balance(available_bucket, sku_id)
    if available < quantity_each:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient stock in {available_bucket} for {sku_id}: "
            f"available={available}, requested={quantity_each}",
        )

    total_cost = quantity_each * unit_price
    credit.ensure_headroom(state, store_id, supplier_id, total_cost)

    # Commit atomically: reserve DC stock, charge store credit, persist the PO.
    movement_id = state.ledger.unique_movement_id(f"PO:{po_id}:LINE:1")
    state.ledger.apply(
        movement_id,
        available_bucket,
        dc_reserved_bucket(dc_id),
        sku_id,
        quantity_each,
    )
    credit.charge(state, store_id, supplier_id, total_cost)
    credit.add_po_charge(state, po_id, supplier_id, total_cost)
    state.po_line_suppliers[po_id] = {sku_id: supplier_id}

    record = {
        "po_id": po_id,
        "store_id": store_id,
        "dc_id": dc_id,
        "status": PO_STATUS_RESERVED,
        "total_cost": total_cost,
        "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
    }
    state.pos[po_id] = record
    state.po_unit_prices[po_id] = unit_price
    outbox.emit_po_event(
        state, outbox.EVENT_PO_RESERVED, po_id, record, quantity_each, total_cost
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
