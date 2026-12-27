"""Direct dock-to-staging cross-docking for backordered store POs.

Inbound supplier deliveries can fulfil a ``BACKORDERED`` store PO without ever
touching ``DC:<dc_id>:AVAILABLE``: goods land in ``DC:<dc_id>:INBOUND_DOCK``
and are immediately moved on to ``DC:<dc_id>:OUTBOUND_STAGING``. A full
cross-dock turns the target PO itself ``STAGED``; a partial cross-dock spawns
a staged child PO ``<target_po_id>-CD-<n>`` and leaves the target PO
``BACKORDERED`` for the remainder. ``ingest_wms_dispatch`` then ships staged
stock straight to ``IN_TRANSIT``.
"""

from .atp import (
    backordered_each,
    in_transit_in_each,
    inbound_po_each,
    non_expired_available_each,
)
from . import credit, outbox
from .clock import resolve_as_of_date
from .errors import DomainError
from .master_data import require_dc, require_sku, require_store
from .reconciliation import is_frozen
from .receiving import (
    RECEIVABLE_STATUSES,
    SPO_PARTIALLY_RECEIVED,
    SPO_RECEIVED,
)
from .replenishment import PO_STATUS_BACKORDERED
from .uom import convert_supplier_quantity
from .validation import (
    EXTERNAL_VENDOR,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    get_nonempty_str,
    get_positive_int,
    get_unit,
)

PO_STATUS_STAGED = "STAGED"
CROSS_DOCK_CHILD_SUFFIX = "-CD-"


# --- Helpers ----------------------------------------------------------------
def unit_price_for(state, po_id, po=None):
    """Unit price attached to a store PO (falls back to the side registry)."""
    if po is not None:
        price = po.get("unit_price")
        if price is not None:
            return price
    return state.po_unit_prices.get(po_id, 0)


def _next_child_id(state, target_po_id):
    """Next free ``<target>-CD-<n>`` id plus its sequence number (no mutation)."""
    seq = state.cross_dock_child_seq.get(target_po_id, 0)
    while True:
        seq += 1
        child_id = f"{target_po_id}{CROSS_DOCK_CHILD_SUFFIX}{seq}"
        if child_id not in state.pos:
            return seq, child_id


def _matching_lines(po, sku_id):
    return [line for line in po["lines"] if line["sku_id"] == sku_id]


# --- Operations -------------------------------------------------------------
def op_receive_cross_dock(state, request):
    """Receive supplier goods straight onto the dock and stage them for a PO."""
    grn_id = get_nonempty_str(request, "grn_id")
    spo_id = get_nonempty_str(request, "spo_id")
    quantity = get_positive_int(request, "quantity")
    unit = get_unit(request)
    target_po_id = get_nonempty_str(request, "target_po_id")

    # --- Validation (no mutation until every rule has passed) --------------
    if grn_id in state.grn_ids:
        raise DomainError("DUPLICATE_ID", f"grn already recorded: {grn_id}")

    spo = state.supplier_pos.get(spo_id)
    if spo is None:
        raise DomainError("NOT_FOUND", f"supplier po not found: {spo_id}")
    if spo["status"] not in RECEIVABLE_STATUSES:
        raise DomainError(
            "INVALID_STATE",
            f"supplier po {spo_id} cannot be cross-docked from status "
            f"{spo['status']}",
        )

    dc_id = spo["dc_id"]
    sku_id = spo["sku_id"]

    po = state.pos.get(target_po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {target_po_id}")
    if po["status"] != PO_STATUS_BACKORDERED:
        raise DomainError(
            "INVALID_STATE",
            f"po {target_po_id} cannot be cross-docked from status "
            f"{po['status']} (expected {PO_STATUS_BACKORDERED})",
        )
    if po["dc_id"] != dc_id:
        raise DomainError(
            "INVALID_STATE",
            f"po {target_po_id} is assigned to dc {po['dc_id']}, "
            f"not {dc_id}",
        )
    matching = _matching_lines(po, sku_id)
    if len(matching) != 1:
        raise DomainError(
            "INVALID_STATE",
            f"po {target_po_id} must have exactly one line for sku {sku_id} "
            f"at dc {dc_id} (found {len(matching)})",
        )
    target_line = matching[0]
    if is_frozen(state, dc_id, sku_id):
        raise DomainError(
            "INVALID_STATE",
            f"stock for sku {sku_id} at dc {dc_id} is frozen "
            f"pending reconciliation",
        )

    sku = require_sku(state, sku_id)
    quantity_each = convert_supplier_quantity(
        state, sku, quantity, unit, spo["supplier_id"]
    )

    # Supplier over-receipt guard.
    total_received = spo["received_each"] + quantity_each
    if total_received > spo["ordered_each"]:
        raise DomainError(
            "OVER_RECEIPT",
            f"cross-dock receipt of {quantity_each} exceeds ordered "
            f"{spo['ordered_each']} for supplier po {spo_id} "
            f"(already received {spo['received_each']})",
        )

    # Cannot cross-dock more than the target PO still has backordered.
    target_line_each = target_line["quantity_each"]
    if quantity_each > target_line_each:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"cross-dock quantity {quantity_each} exceeds backordered line "
            f"quantity {target_line_each} of po {target_po_id}",
        )

    store_id = po["store_id"]
    require_store(state, store_id)
    supplier_id = spo["supplier_id"]
    unit_price = unit_price_for(state, target_po_id, po)
    cost = quantity_each * unit_price
    credit.ensure_headroom(state, store_id, supplier_id, cost)

    # --- Commit atomically -------------------------------------------------
    inbound_dock = dc_inbound_dock_bucket(dc_id)
    staging = dc_outbound_staging_bucket(dc_id)
    state.ledger.apply(
        state.ledger.unique_movement_id(f"CROSSDOCK:{grn_id}:EXTERNAL_TO_DOCK"),
        EXTERNAL_VENDOR,
        inbound_dock,
        sku_id,
        quantity_each,
    )
    state.ledger.apply(
        state.ledger.unique_movement_id(f"CROSSDOCK:{grn_id}:DOCK_TO_STAGING"),
        inbound_dock,
        staging,
        sku_id,
        quantity_each,
    )
    state.grn_ids.add(grn_id)

    spo["received_each"] = total_received
    spo["status"] = (
        SPO_RECEIVED
        if total_received == spo["ordered_each"]
        else SPO_PARTIALLY_RECEIVED
    )
    credit.charge(state, store_id, supplier_id, cost)

    if quantity_each == target_line_each:
        # Full cross-dock: the target PO itself becomes STAGED.
        po["status"] = PO_STATUS_STAGED
        po["staged_po_id"] = target_po_id
        po["remaining_backorder_each"] = 0
        staged_po_id = target_po_id
        remaining = 0
    else:
        # Partial cross-dock: spawn a staged child, shrink the backorder.
        remaining = target_line_each - quantity_each
        seq, child_id = _next_child_id(state, target_po_id)
        state.cross_dock_child_seq[target_po_id] = seq
        state.pos[child_id] = {
            "po_id": child_id,
            "store_id": po["store_id"],
            "dc_id": dc_id,
            "status": PO_STATUS_STAGED,
            "total_cost": quantity_each * unit_price,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        state.po_unit_prices[child_id] = unit_price

        target_line["quantity_each"] = remaining
        previous_cost = po["total_cost"]
        po["total_cost"] = remaining * unit_price if previous_cost > 0 else 0
        po["status"] = PO_STATUS_BACKORDERED
        po["staged_po_id"] = child_id
        po["remaining_backorder_each"] = remaining
        staged_po_id = child_id

    # Remember which bucket this staged PO charged so releases refund it.
    credit.add_po_charge(state, staged_po_id, supplier_id, cost)
    state.po_line_suppliers[staged_po_id] = {sku_id: supplier_id}
    outbox.append_event(
        state,
        outbox.EVENT_PO_STAGED,
        staged_po_id,
        store_id=store_id,
        dc_id=dc_id,
        sku_id=sku_id,
        quantity_each=quantity_each,
        amount=cost,
    )

    return {
        "grn_id": grn_id,
        "spo_id": spo_id,
        "dc_id": dc_id,
        "sku_id": sku_id,
        "target_po_id": target_po_id,
        "staged_po_id": staged_po_id,
        "staged_each": quantity_each,
        "remaining_backorder_each": remaining,
        "spo_status": spo["status"],
    }


def op_get_cross_dock_atp(state, request):
    """Read-only cross-dock availability snapshot for ``(dc_id, sku_id)``."""
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    as_of_date = resolve_as_of_date(state, request)

    require_dc(state, dc_id)
    require_sku(state, sku_id)

    available_each = non_expired_available_each(state, dc_id, sku_id, as_of_date)
    staged_each = state.ledger.balance(
        dc_outbound_staging_bucket(dc_id), sku_id
    )
    inbound_dock_each = state.ledger.balance(
        dc_inbound_dock_bucket(dc_id), sku_id
    )
    net_atp_each = (
        available_each
        + inbound_po_each(state, dc_id, sku_id)
        + in_transit_in_each(state, dc_id, sku_id)
        - backordered_each(state, dc_id, sku_id)
    )

    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "as_of_date": as_of_date,
        "available_each": available_each,
        "staged_each": staged_each,
        "inbound_dock_each": inbound_dock_each,
        "net_atp_each": net_atp_each,
    }
