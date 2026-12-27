"""Store replenishment PO submission engine.

Supports single-DC or affinity-routed DC selection, per-supplier store credit
checks, atomic DC reservation, and deterministic order splitting with
backordered children when ``allow_split`` is enabled. Lines may name a
``supplier_id`` to convert through that vendor's pack configuration, and every
aggregated SKU quantity must respect the SKU's ``order_multiple_each``.
"""

from copy import deepcopy

from . import credit, outbox
from .clock import resolve_expiry
from .errors import DomainError
from .master_data import require_dc, require_sku, require_store
from .order_rules import floor_to_multiple, order_multiple_for, require_multiple
from .reconciliation import is_frozen
from .uom import convert_supplier_quantity
from .validation import (
    dc_available_bucket,
    dc_reserved_bucket,
    get_non_negative_int,
    get_nonempty_str,
    get_optional_bool,
    get_optional_nonempty_str,
    get_positive_int,
    get_unit,
)

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_SPLIT = "SPLIT"

SPLIT_SUFFIX_IMMEDIATE = "-A"
SPLIT_SUFFIX_BACKORDER = "-B"


# --- Line aggregation -------------------------------------------------------
def aggregate_lines_with_suppliers(state, raw_lines):
    """Validate PO lines, aggregate per SKU, and resolve each line's supplier.

    Returns ``(lines, suppliers)`` where *lines* keeps the first-seen SKU order
    and *suppliers* maps each aggregated ``sku_id`` to the supplier its credit
    is charged against (the line's own ``supplier_id`` when provided, else the
    SKU's default registered supplier).
    """
    if not isinstance(raw_lines, list) or not raw_lines:
        raise DomainError("INVALID_ARGUMENT", "lines must be a non-empty list")

    order = []
    totals = {}
    suppliers = {}
    for index, raw in enumerate(raw_lines):
        if not isinstance(raw, dict):
            raise DomainError("INVALID_ARGUMENT", f"lines[{index}] must be a dict")
        sku_id = get_nonempty_str(raw, "sku_id")
        sku = require_sku(state, sku_id)
        quantity = get_positive_int(raw, "quantity")
        unit = get_unit(raw)
        supplier_id = get_optional_nonempty_str(raw, "supplier_id")
        quantity_each = convert_supplier_quantity(
            state, sku, quantity, unit, supplier_id
        )
        if sku_id not in totals:
            totals[sku_id] = 0
            suppliers[sku_id] = credit.supplier_for_line(sku, supplier_id)
            order.append(sku_id)
        totals[sku_id] += quantity_each
    lines = [
        {"sku_id": sku_id, "quantity_each": totals[sku_id]} for sku_id in order
    ]
    return lines, suppliers


def aggregate_lines(state, raw_lines):
    """Validate PO lines and aggregate repeated SKUs (first-seen order kept)."""
    lines, _suppliers = aggregate_lines_with_suppliers(state, raw_lines)
    return lines


# --- Freeze / routing / ledger helpers --------------------------------------
def _reject_if_frozen(state, dc_id, lines):
    for line in lines:
        if is_frozen(state, dc_id, line["sku_id"]):
            raise DomainError(
                "INVALID_STATE",
                f"stock for sku {line['sku_id']} at dc {dc_id} is frozen "
                f"pending reconciliation",
            )


def _any_frozen(state, dc_id, lines):
    return any(is_frozen(state, dc_id, line["sku_id"]) for line in lines)


def _affinity_priority(state, store_id):
    priority = state.store_dc_affinity.get(store_id)
    if not priority:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"store {store_id} has no DC affinity configured and dc_id was omitted",
        )
    return priority


def _select_single_dc(state, store_id, lines):
    """First non-frozen DC in affinity order able to fulfil every SKU in full."""
    for dc_id in _affinity_priority(state, store_id):
        if _any_frozen(state, dc_id, lines):
            continue
        available_bucket = dc_available_bucket(dc_id)
        if all(
            state.ledger.balance(available_bucket, line["sku_id"])
            >= line["quantity_each"]
            for line in lines
        ):
            return dc_id
    raise DomainError(
        "INSUFFICIENT_STOCK",
        f"no eligible dc for store {store_id} can fulfil the order in full",
    )


def _immediate_fulfillable(state, dc_id, lines):
    available_bucket = dc_available_bucket(dc_id)
    total = 0
    for line in lines:
        available = state.ledger.balance(available_bucket, line["sku_id"])
        reservable = min(max(0, available), line["quantity_each"])
        total += floor_to_multiple(
            reservable, order_multiple_for(state, line["sku_id"])
        )
    return total


def _select_split_dc(state, store_id, lines):
    """Non-frozen DC with the largest immediately fulfillable Each total."""
    best_dc_id = None
    best_fulfillable = -1
    for dc_id in _affinity_priority(state, store_id):
        if _any_frozen(state, dc_id, lines):
            continue
        fulfillable = _immediate_fulfillable(state, dc_id, lines)
        if fulfillable > best_fulfillable:
            best_dc_id = dc_id
            best_fulfillable = fulfillable
    if best_dc_id is None:
        raise DomainError(
            "INSUFFICIENT_STOCK",
            f"no eligible non-frozen dc for store {store_id}",
        )
    return best_dc_id


def _reserve_lines(state, po_id, dc_id, lines):
    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)
    for index, line in enumerate(lines):
        movement_id = state.ledger.unique_movement_id(f"PO:{po_id}:LINE:{index + 1}")
        state.ledger.apply(
            movement_id,
            available_bucket,
            reserved_bucket,
            line["sku_id"],
            line["quantity_each"],
        )


def _copy_lines(lines):
    return [dict(line) for line in lines]


def _po_record(po_id, store_id, dc_id, status, total_cost, lines, children=None):
    record = {
        "po_id": po_id,
        "store_id": store_id,
        "dc_id": dc_id,
        "status": status,
        "total_cost": total_cost,
        "lines": _copy_lines(lines),
    }
    if children is not None:
        record["children"] = list(children)
    return record


# --- Operations -------------------------------------------------------------
def op_submit_po(state, request):
    po_id = get_nonempty_str(request, "po_id")
    store_id = get_nonempty_str(request, "store_id")
    dc_id = get_optional_nonempty_str(request, "dc_id")
    unit_price = get_non_negative_int(request, "unit_price")
    allow_split = get_optional_bool(request, "allow_split", default=False)
    expires_at = resolve_expiry(state, request)

    require_store(state, store_id)
    if dc_id is not None:
        require_dc(state, dc_id)
    if po_id in state.pos:
        raise DomainError("DUPLICATE_ID", f"po already exists: {po_id}")

    lines, suppliers = aggregate_lines_with_suppliers(
        state, request.get("lines")
    )
    for line in lines:
        require_multiple(
            order_multiple_for(state, line["sku_id"]),
            line["quantity_each"],
            line["sku_id"],
            "po line",
        )
    requested_each = sum(line["quantity_each"] for line in lines)
    full_cost = requested_each * unit_price
    supplier_costs = credit.costs_by_supplier(lines, unit_price, suppliers)

    if allow_split:
        return _submit_split(
            state,
            store_id,
            po_id,
            dc_id,
            unit_price,
            lines,
            suppliers,
            supplier_costs,
            full_cost,
            expires_at,
        )

    # --- All-or-nothing submission -----------------------------------------
    # Every touched supplier bucket is proven before any bucket is charged.
    credit.ensure_headroom_costs(state, store_id, supplier_costs)

    if dc_id is None:
        dc_id = _select_single_dc(state, store_id, lines)
    else:
        _reject_if_frozen(state, dc_id, lines)

    available_bucket = dc_available_bucket(dc_id)
    for line in lines:
        available = state.ledger.balance(available_bucket, line["sku_id"])
        if available < line["quantity_each"]:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {available_bucket} for {line['sku_id']}: "
                f"available={available}, requested={line['quantity_each']}",
            )

    # Commit atomically: reserve stock, charge each supplier bucket, persist.
    _reserve_lines(state, po_id, dc_id, lines)
    for supplier_id, cost in supplier_costs.items():
        credit.charge(state, store_id, supplier_id, cost)
    credit.record_po_charges(state, po_id, supplier_costs)
    state.po_line_suppliers[po_id] = dict(suppliers)

    record = _po_record(
        po_id, store_id, dc_id, PO_STATUS_RESERVED, full_cost, lines
    )
    state.pos[po_id] = record
    state.po_unit_prices[po_id] = unit_price
    if expires_at is not None:
        state.po_expiry[po_id] = expires_at
    outbox.emit_po_event(
        state, outbox.EVENT_PO_RESERVED, po_id, record, requested_each, full_cost
    )
    return deepcopy(record)


def _submit_split(
    state,
    store_id,
    po_id,
    dc_id,
    unit_price,
    lines,
    suppliers,
    supplier_costs,
    full_cost,
    expires_at,
):
    """Handle ``allow_split=True``: reserve what is on hand, backorder the rest."""
    if dc_id is None:
        dc_id = _select_split_dc(state, store_id, lines)
    else:
        _reject_if_frozen(state, dc_id, lines)

    # The *full* requested cost must fit every touched supplier bucket; only
    # the immediately reserved portion is actually charged afterwards.
    credit.ensure_headroom_costs(state, store_id, supplier_costs)

    available_bucket = dc_available_bucket(dc_id)
    immediate_lines = []
    backorder_lines = []
    for line in lines:
        available = state.ledger.balance(available_bucket, line["sku_id"])
        reservable = floor_to_multiple(
            min(max(0, available), line["quantity_each"]),
            order_multiple_for(state, line["sku_id"]),
        )
        shortfall = line["quantity_each"] - reservable
        if reservable > 0:
            immediate_lines.append(
                {"sku_id": line["sku_id"], "quantity_each": reservable}
            )
        if shortfall > 0:
            backorder_lines.append(
                {"sku_id": line["sku_id"], "quantity_each": shortfall}
            )

    # Full availability: one fully reserved PO.
    if not backorder_lines:
        _reserve_lines(state, po_id, dc_id, immediate_lines)
        for supplier_id, cost in supplier_costs.items():
            credit.charge(state, store_id, supplier_id, cost)
        credit.record_po_charges(state, po_id, supplier_costs)
        state.po_line_suppliers[po_id] = dict(suppliers)
        record = _po_record(
            po_id, store_id, dc_id, PO_STATUS_RESERVED, full_cost, lines
        )
        state.pos[po_id] = record
        state.po_unit_prices[po_id] = unit_price
        if expires_at is not None:
            state.po_expiry[po_id] = expires_at
        outbox.emit_po_event(
            state,
            outbox.EVENT_PO_RESERVED,
            po_id,
            record,
            sum(line["quantity_each"] for line in lines),
            full_cost,
        )
        return deepcopy(record)

    # Zero availability: one fully backordered PO (no ledger / credit effect).
    if not immediate_lines:
        record = _po_record(
            po_id, store_id, dc_id, PO_STATUS_BACKORDERED, 0, lines
        )
        state.pos[po_id] = record
        state.po_unit_prices[po_id] = unit_price
        return deepcopy(record)

    # Partial availability: split into an immediate child and a backorder child.
    immediate_id = f"{po_id}{SPLIT_SUFFIX_IMMEDIATE}"
    backorder_id = f"{po_id}{SPLIT_SUFFIX_BACKORDER}"
    for child_id in (immediate_id, backorder_id):
        if child_id in state.pos:
            raise DomainError("DUPLICATE_ID", f"po already exists: {child_id}")

    immediate_each = sum(line["quantity_each"] for line in immediate_lines)
    backorder_each = sum(line["quantity_each"] for line in backorder_lines)
    immediate_cost = immediate_each * unit_price
    backorder_cost = backorder_each * unit_price

    _reserve_lines(state, immediate_id, dc_id, immediate_lines)
    immediate_costs = credit.costs_by_supplier(
        immediate_lines, unit_price, suppliers
    )
    for supplier_id, cost in immediate_costs.items():
        credit.charge(state, store_id, supplier_id, cost)
    credit.record_po_charges(state, immediate_id, immediate_costs)
    state.po_line_suppliers[immediate_id] = {
        line["sku_id"]: suppliers[line["sku_id"]] for line in immediate_lines
    }
    state.po_line_suppliers[backorder_id] = {
        line["sku_id"]: suppliers[line["sku_id"]] for line in backorder_lines
    }

    state.pos[immediate_id] = _po_record(
        immediate_id,
        store_id,
        dc_id,
        PO_STATUS_RESERVED,
        immediate_cost,
        immediate_lines,
    )
    state.pos[backorder_id] = _po_record(
        backorder_id,
        store_id,
        dc_id,
        PO_STATUS_BACKORDERED,
        backorder_cost,
        backorder_lines,
    )
    root = _po_record(
        po_id,
        store_id,
        dc_id,
        PO_STATUS_SPLIT,
        immediate_cost,
        lines,
        children=[immediate_id, backorder_id],
    )
    state.pos[po_id] = root
    state.po_unit_prices[po_id] = unit_price
    state.po_unit_prices[immediate_id] = unit_price
    state.po_unit_prices[backorder_id] = unit_price
    if expires_at is not None:
        # ``ttl_days`` applies to the RESERVED immediate child only.
        state.po_expiry[immediate_id] = expires_at
    outbox.append_event(
        state,
        outbox.EVENT_PO_RESERVED,
        immediate_id,
        store_id=store_id,
        dc_id=dc_id,
        sku_id=outbox.lines_sku_id(immediate_lines),
        quantity_each=immediate_each,
        amount=immediate_cost,
    )
    return deepcopy(root)


def op_get_po(state, request):
    po_id = get_nonempty_str(request, "po_id")
    po = state.pos.get(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {po_id}")
    return deepcopy(po)
