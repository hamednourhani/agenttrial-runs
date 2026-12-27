"""Cross-echelon Available-to-Promise (ATP) availability query.

Read-only synthesis of DC availability from ledger balances, supplier POs,
inter-DC transfers, backordered store POs, and lot expiry tracking.
"""

from .clock import resolve_as_of_date
from .lots import is_expired, lots_for
from .master_data import require_dc, require_sku
from .receiving import (
    SPO_ACKNOWLEDGED,
    SPO_CREATED,
    SPO_PARTIALLY_RECEIVED,
)
from .replenishment import PO_STATUS_BACKORDERED
from .transfers import TRANSFER_STATUS_IN_TRANSIT
from .validation import (
    dc_available_bucket,
    dc_reserved_bucket,
    get_nonempty_str,
)

INBOUND_PO_STATUSES = (
    SPO_CREATED,
    SPO_ACKNOWLEDGED,
    SPO_PARTIALLY_RECEIVED,
)


# --- Component sums ---------------------------------------------------------
def non_expired_available_each(state, dc_id, sku_id, as_of_date):
    """Materialized ``AVAILABLE`` minus on-hand lots expired on *as_of_date*."""
    available_each = state.ledger.balance(dc_available_bucket(dc_id), sku_id)
    if as_of_date is None:
        return available_each
    for lot in lots_for(state, dc_id, sku_id):
        if lot["available_each"] > 0 and is_expired(lot, as_of_date):
            available_each -= lot["available_each"]
    return available_each


def inbound_po_each(state, dc_id, sku_id):
    """Outstanding (ordered - received) supplier PO quantity for the pair."""
    total = 0
    for spo in state.supplier_pos.values():
        if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
            continue
        if spo["status"] not in INBOUND_PO_STATUSES:
            continue
        total += spo["ordered_each"] - spo["received_each"]
    return total


def in_transit_in_each(state, dc_id, sku_id):
    """Inter-DC transfers currently in transit toward this DC."""
    total = 0
    for transfer in state.dc_transfers.values():
        if transfer["to_dc_id"] != dc_id or transfer["sku_id"] != sku_id:
            continue
        if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
            continue
        total += transfer["quantity_each"]
    return total


def backordered_each(state, dc_id, sku_id):
    """Backordered store-PO quantity (root or child POs) at this DC."""
    total = 0
    for po in state.pos.values():
        if po["dc_id"] != dc_id or po["status"] != PO_STATUS_BACKORDERED:
            continue
        for line in po["lines"]:
            if line["sku_id"] == sku_id:
                total += line["quantity_each"]
    return total


# --- Operation --------------------------------------------------------------
def op_get_atp(state, request):
    """Read-only ATP snapshot for one ``(dc_id, sku_id)`` pair."""
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    as_of_date = resolve_as_of_date(state, request, required=False)

    require_dc(state, dc_id)
    require_sku(state, sku_id)

    available_each = non_expired_available_each(state, dc_id, sku_id, as_of_date)
    reserved_each = state.ledger.balance(dc_reserved_bucket(dc_id), sku_id)

    lots = lots_for(state, dc_id, sku_id)
    lot_rows = [
        {
            "lot_id": lot["lot_id"],
            "expiry_date": lot["expiry_date"],
            "available_each": lot["available_each"],
        }
        for lot in lots
        if lot["available_each"] > 0
        and (as_of_date is None or not is_expired(lot, as_of_date))
    ]

    inbound_po_total = inbound_po_each(state, dc_id, sku_id)
    in_transit_in_total = in_transit_in_each(state, dc_id, sku_id)
    backordered_total = backordered_each(state, dc_id, sku_id)

    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "available_each": available_each,
        "reserved_each": reserved_each,
        "inbound_po_each": inbound_po_total,
        "in_transit_in_each": in_transit_in_total,
        "backordered_each": backordered_total,
        "net_atp_each": (
            available_each + inbound_po_total + in_transit_in_total - backordered_total
        ),
        "lots": lot_rows,
    }
