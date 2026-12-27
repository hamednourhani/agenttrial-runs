"""Shared reservation release semantics: stock, FEFO lots, and store credit.

Every operation that unwinds an un-dispatched reservation (PO cancellation, PO
expiry driven by the business clock, fair-share allocation release/expiry)
funnels through these helpers so ledger movements, lot counters, and credit
refunds stay identical and always applied atomically.
"""

from . import credit
from .errors import DomainError
from .validation import (
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)

# --- Store PO lifecycle statuses (shared vocabulary) ------------------------
PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"

# Statuses that still hold a releasable reservation / backorder.
RELEASABLE_STATUSES = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_BACKORDERED,
)

# Statuses of a split root that owns child POs.
ROOT_STATUSES = (PO_STATUS_SPLIT, PO_STATUS_PARTIALLY_CANCELLED)

# --- Allocation lifecycle statuses ------------------------------------------
ALLOCATION_ACTIVE = "ACTIVE"
ALLOCATION_RELEASED = "RELEASED"
ALLOCATION_EXPIRED = "EXPIRED"


# --- Split-root helpers -----------------------------------------------------
def find_parent_root(state, po_id):
    """The PO that lists *po_id* in its ``children``, or ``None``."""
    for record in state.pos.values():
        children = record.get("children")
        if children and po_id in children:
            return record
    return None


def child_statuses(state, root):
    """Current statuses of every extant child of a split root."""
    statuses = []
    for child_id in root.get("children") or ():
        child = state.pos.get(child_id)
        if child is not None:
            statuses.append(child["status"])
    return statuses


def sync_root_after_cancel(state, po_id):
    """Recompute a split root after one of its children was cancelled."""
    root = find_parent_root(state, po_id)
    if root is None or root["status"] not in ROOT_STATUSES:
        return root
    statuses = child_statuses(state, root)
    if statuses and all(status == PO_STATUS_CANCELLED for status in statuses):
        root["status"] = PO_STATUS_CANCELLED
    else:
        root["status"] = PO_STATUS_PARTIALLY_CANCELLED
    return root


def sync_root_after_expiry(state, po_id):
    """Recompute a split root after one of its children expired on the clock."""
    root = find_parent_root(state, po_id)
    if root is None or root["status"] not in ROOT_STATUSES:
        return root
    statuses = child_statuses(state, root)
    if statuses and all(status == PO_STATUS_EXPIRED for status in statuses):
        root["status"] = PO_STATUS_EXPIRED
    elif statuses and all(status == PO_STATUS_CANCELLED for status in statuses):
        root["status"] = PO_STATUS_CANCELLED
    else:
        root["status"] = PO_STATUS_PARTIALLY_CANCELLED
    return root


# --- Credit -----------------------------------------------------------------
def refund_store_credit(state, store_id, supplier_id, amount):
    """Give back up to *amount* of one ``(store, supplier)`` credit bucket."""
    return credit.refund(state, store_id, supplier_id, amount)


def refund_po_credit(state, po):
    """Refund the exact ``(store, supplier)`` bucket(s) a PO charged."""
    return credit.refund_po_credit(state, po)


# --- Stock / lot restoration ------------------------------------------------
# Lot-tracking extras carried by FEFO POs; dropped once the lots are restored.
_LOT_TRACKING_FIELDS = ("sku_id", "quantity_each", "lot_allocations")


def _restore_lot_allocations(state, po, tag):
    """Return FEFO lot reservations (``reserved -> available``) plus ledger."""
    dc_id = po["dc_id"]
    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)
    sku_id = po.get("sku_id") or po["lines"][0]["sku_id"]
    released = 0
    for allocation in po["lot_allocations"]:
        quantity_each = allocation["quantity_each"]
        if quantity_each <= 0:
            continue
        lot = state.lots.get(allocation["lot_id"])
        if lot is not None:
            lot["reserved_each"] -= quantity_each
            lot["available_each"] += quantity_each
        movement_id = state.ledger.unique_movement_id(
            f"{tag}:{po['po_id']}:LOT:{allocation['lot_id']}"
        )
        state.ledger.apply(
            movement_id, reserved_bucket, available_bucket, sku_id, quantity_each
        )
        released += quantity_each
    # The lots are back in AVAILABLE, so the PO is a plain, un-allocated record.
    for field in _LOT_TRACKING_FIELDS:
        po.pop(field, None)
    return released


def _release_line_stock(state, po, tag):
    """Move a PO's reserved/staged stock back into its DC AVAILABLE bucket."""
    dc_id = po["dc_id"]
    available_bucket = dc_available_bucket(dc_id)
    if po.get("lot_allocations"):
        return _restore_lot_allocations(state, po, tag)
    source_bucket = (
        dc_outbound_staging_bucket(dc_id)
        if po["status"] == PO_STATUS_STAGED
        else dc_reserved_bucket(dc_id)
    )
    released = 0
    for index, line in enumerate(po["lines"]):
        quantity_each = line["quantity_each"]
        if quantity_each <= 0:
            continue
        movement_id = state.ledger.unique_movement_id(
            f"{tag}:{po['po_id']}:LINE:{index + 1}"
        )
        state.ledger.apply(
            movement_id, source_bucket, available_bucket, line["sku_id"], quantity_each
        )
        released += quantity_each
    return released


def release_po(state, po, tag):
    """Release one PO's reservation.

    ``RESERVED`` moves ``DC:<dc>:RESERVED`` -> ``DC:<dc>:AVAILABLE`` (restoring
    FEFO lot allocations) and refunds the exact ``(store, supplier)``
    bucket(s) it charged; ``STAGED`` moves
    ``DC:<dc>:OUTBOUND_STAGING`` -> ``DC:<dc>:AVAILABLE`` and refunds those
    same buckets; ``BACKORDERED`` moves nothing and refunds nothing.

    Returns ``(released_each, refunded_credit)``; the caller owns the status
    transition.
    """
    status = po["status"]
    if status == PO_STATUS_BACKORDERED:
        return 0, 0
    if status not in (PO_STATUS_RESERVED, PO_STATUS_STAGED):
        raise DomainError(
            "INVALID_STATE",
            f"po {po['po_id']} cannot release its reservation from status {status}",
        )
    released = _release_line_stock(state, po, tag)
    refunded = refund_po_credit(state, po)
    return released, refunded


# --- Fair-share allocations -------------------------------------------------
def release_allocation(state, allocation, tag):
    """Return every store's granted ``Each`` from RESERVED to AVAILABLE."""
    dc_id = allocation["dc_id"]
    sku_id = allocation["sku_id"]
    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)
    released = 0
    for item in allocation["allocations"]:
        quantity_each = item["allocated_each"]
        if quantity_each <= 0:
            continue
        movement_id = state.ledger.unique_movement_id(
            f"{tag}:{allocation['allocation_id']}:{item['store_id']}"
        )
        state.ledger.apply(
            movement_id, reserved_bucket, available_bucket, sku_id, quantity_each
        )
        released += quantity_each
    return released
