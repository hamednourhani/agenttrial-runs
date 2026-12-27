"""Lot-level expiry tracking, FEFO reservation, and expiry quarantine.

Lots live in ``state.lots`` keyed by ``lot_id``. A lot is **expired** on
``as_of_date`` iff ``expiry_date <= as_of_date``; it is **eligible** for
reservation iff ``expiry_date > as_of_date``. Expired stock is written off to
the ``LOSS:EXPIRED`` bucket.
"""

from copy import deepcopy

from . import credit, outbox
from .clock import resolve_as_of_date, resolve_expiry
from .errors import DomainError
from .master_data import require_dc, require_sku, require_store
from .order_rules import order_multiple_for, require_multiple
from .reconciliation import is_frozen
from .uom import convert_sku_quantity, convert_supplier_quantity
from .validation import (
    EXTERNAL_VENDOR,
    LOSS_EXPIRED,
    dc_available_bucket,
    dc_reserved_bucket,
    get_iso_date,
    get_non_negative_int,
    get_nonempty_str,
    get_optional_nonempty_str,
    get_positive_int,
    get_unit,
)

PO_STATUS_RESERVED = "RESERVED"


# --- Lot helpers ------------------------------------------------------------
def is_expired(lot, as_of_date):
    """True when the lot is expired on *as_of_date* (inclusive boundary)."""
    return lot["expiry_date"] <= as_of_date


def lots_for(state, dc_id, sku_id):
    """All lots at ``(dc_id, sku_id)`` sorted by ``(expiry_date, lot_id)``."""
    selected = [
        lot
        for lot in state.lots.values()
        if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
    ]
    selected.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))
    return selected


def eligible_lots(state, dc_id, sku_id, as_of_date):
    """Lots reservable on *as_of_date*: not expired and with stock on hand."""
    return [
        lot
        for lot in lots_for(state, dc_id, sku_id)
        if lot["available_each"] > 0 and not is_expired(lot, as_of_date)
    ]


def _reject_if_frozen(state, dc_id, sku_id):
    if is_frozen(state, dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {dc_id} is frozen "
            f"pending reconciliation",
        )


# --- Operations -------------------------------------------------------------
def op_receive_lot(state, request):
    """Record lot-tracked inbound stock for a DC."""
    lot_id = get_nonempty_str(request, "lot_id")
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    expiry_date = get_iso_date(request, "expiry_date")
    supplier_id = get_optional_nonempty_str(request, "supplier_id")

    require_dc(state, dc_id)
    sku = require_sku(state, sku_id)
    if lot_id in state.lots:
        raise DomainError("DUPLICATE_ID", f"lot already exists: {lot_id}")
    _reject_if_frozen(state, dc_id, sku_id)

    quantity_each = convert_supplier_quantity(
        state, sku, quantity, unit, supplier_id
    )
    movement_id = state.ledger.unique_movement_id(f"LOT:{lot_id}:RECEIVE")
    state.ledger.apply(
        movement_id,
        EXTERNAL_VENDOR,
        dc_available_bucket(dc_id),
        sku_id,
        quantity_each,
    )

    record = {
        "lot_id": lot_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "expiry_date": expiry_date,
        "available_each": quantity_each,
        "reserved_each": 0,
        "expired_each": 0,
    }
    state.lots[lot_id] = record
    return deepcopy(record)


def op_reserve_fefo_po(state, request):
    """Reserve a store PO exclusively from eligible lots, earliest expiry first."""
    po_id = get_nonempty_str(request, "po_id")
    store_id = get_nonempty_str(request, "store_id")
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    unit_price = get_non_negative_int(request, "unit_price")
    as_of_date = resolve_as_of_date(state, request)
    expires_at = resolve_expiry(state, request)

    require_store(state, store_id)
    require_dc(state, dc_id)
    sku = require_sku(state, sku_id)
    if po_id in state.pos:
        raise DomainError("DUPLICATE_ID", f"po already exists: {po_id}")
    _reject_if_frozen(state, dc_id, sku_id)

    quantity_each = convert_sku_quantity(sku, quantity, unit)
    require_multiple(
        order_multiple_for(state, sku_id), quantity_each, sku_id, "fefo po"
    )
    supplier_id = sku["supplier_id"]
    total_cost = quantity_each * unit_price
    credit.ensure_headroom(state, store_id, supplier_id, total_cost)

    # Plan the FEFO allocation before mutating anything (atomicity).
    remaining = quantity_each
    plan = []
    for lot in eligible_lots(state, dc_id, sku_id, as_of_date):
        if remaining <= 0:
            break
        take = min(lot["available_each"], remaining)
        if take <= 0:
            continue
        plan.append((lot, take))
        remaining -= take
    if remaining > 0:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"insufficient eligible lot stock at dc {dc_id} for {sku_id}: "
            f"shortfall={remaining}",
        )

    # Commit atomically: move lot stock, append ledger movements, charge credit.
    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)
    lot_allocations = []
    for lot, take in plan:
        lot["available_each"] -= take
        lot["reserved_each"] += take
        movement_id = state.ledger.unique_movement_id(
            f"FEFO:{po_id}:LOT:{lot['lot_id']}"
        )
        state.ledger.apply(movement_id, available_bucket, reserved_bucket, sku_id, take)
        lot_allocations.append(
            {
                "lot_id": lot["lot_id"],
                "expiry_date": lot["expiry_date"],
                "quantity_each": take,
            }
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
        "sku_id": sku_id,
        "quantity_each": quantity_each,
        "lot_allocations": [dict(item) for item in lot_allocations],
    }
    state.pos[po_id] = record
    state.po_unit_prices[po_id] = unit_price
    if expires_at is not None:
        state.po_expiry[po_id] = expires_at
    outbox.emit_po_event(
        state, outbox.EVENT_PO_RESERVED, po_id, record, quantity_each, total_cost
    )
    return {
        "po_id": po_id,
        "store_id": store_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "status": PO_STATUS_RESERVED,
        "total_cost": total_cost,
        "quantity_each": quantity_each,
        "lot_allocations": [dict(item) for item in lot_allocations],
    }


def op_quarantine_expired_lots(state, request):
    """Write off all expired on-hand lot stock at ``(dc_id, sku_id)`` to loss."""
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    as_of_date = resolve_as_of_date(state, request)

    require_dc(state, dc_id)
    require_sku(state, sku_id)

    available_bucket = dc_available_bucket(dc_id)
    quarantined = []
    for lot in lots_for(state, dc_id, sku_id):
        if not is_expired(lot, as_of_date):
            continue
        moved = lot["available_each"]
        if moved <= 0:
            continue
        movement_id = state.ledger.unique_movement_id(f"LOT:{lot['lot_id']}:EXPIRED")
        state.ledger.apply(movement_id, available_bucket, LOSS_EXPIRED, sku_id, moved)
        lot["available_each"] = 0
        lot["expired_each"] += moved
        quarantined.append(
            {"lot_id": lot["lot_id"], "quarantined_each": moved}
        )

    quarantined.sort(key=lambda item: item["lot_id"])
    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "as_of_date": as_of_date,
        "quarantined_each": sum(item["quarantined_each"] for item in quarantined),
        "lots": quarantined,
    }
