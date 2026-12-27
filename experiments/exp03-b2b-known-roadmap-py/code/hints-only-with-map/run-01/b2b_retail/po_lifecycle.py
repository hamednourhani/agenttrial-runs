"""Pre-dispatch store PO cancellation and decrease-only PO amendment.

``cancel_po`` unwinds un-dispatched reservations with full release semantics
(stock, FEFO lots, store credit) and cascades through ``SPLIT`` /
``PARTIALLY_CANCELLED`` roots atomically. ``amend_po`` only shrinks a
``RESERVED`` non-FEFO leaf PO, releasing the difference.
"""

from . import credit, outbox, release
from .errors import DomainError
from .order_rules import order_multiple_for, require_multiple
from .replenishment import PO_STATUS_RESERVED as _RESERVED
from .replenishment import aggregate_lines
from .validation import (
    dc_available_bucket,
    dc_reserved_bucket,
    get_nonempty_str,
)

PO_STATUS_RESERVED = _RESERVED
PO_STATUS_STAGED = release.PO_STATUS_STAGED
PO_STATUS_BACKORDERED = release.PO_STATUS_BACKORDERED
PO_STATUS_SPLIT = release.PO_STATUS_SPLIT
PO_STATUS_PARTIALLY_CANCELLED = release.PO_STATUS_PARTIALLY_CANCELLED
PO_STATUS_CANCELLED = release.PO_STATUS_CANCELLED

# Statuses from which a PO may still be cancelled (nothing has left the DC).
CANCELLABLE_STATUSES = release.RELEASABLE_STATUSES + release.ROOT_STATUSES


# --- Cancellation -----------------------------------------------------------
def _require_cancellable(po):
    status = po["status"]
    if status == PO_STATUS_CANCELLED:
        raise DomainError("INVALID_STATE", f"po {po['po_id']} is already cancelled")
    if status not in CANCELLABLE_STATUSES:
        raise DomainError(
            "INVALID_STATE",
            f"po {po['po_id']} cannot be cancelled from status {status}",
        )


def _validate_cancel_tree(state, po, seen):
    """Prove every PO in the cancel set is cancellable (no mutation)."""
    po_id = po["po_id"]
    if po_id in seen:
        return
    seen.add(po_id)
    if po["status"] == PO_STATUS_CANCELLED:
        return
    if po["status"] not in CANCELLABLE_STATUSES:
        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot be cancelled from status {po['status']}",
        )
    if po["status"] in release.ROOT_STATUSES:
        for child_id in po.get("children") or ():
            child = state.pos.get(child_id)
            if child is not None:
                _validate_cancel_tree(state, child, seen)


def _apply_cancel_tree(state, po, seen, cancelled):
    """Cancel *po* (cascading through split roots); returns totals released.

    Every leaf PO actually cancelled is appended to *cancelled* as
    ``(po, released_each, refunded_credit)`` in cascade order.
    """
    po_id = po["po_id"]
    if po_id in seen:
        return 0, 0
    seen.add(po_id)
    if po["status"] == PO_STATUS_CANCELLED:
        return 0, 0
    if po["status"] in release.ROOT_STATUSES:
        released = 0
        refunded = 0
        for child_id in po.get("children") or ():
            child = state.pos.get(child_id)
            if child is None:
                continue
            child_released, child_refunded = _apply_cancel_tree(
                state, child, seen, cancelled
            )
            released += child_released
            refunded += child_refunded
        po["status"] = PO_STATUS_CANCELLED
        return released, refunded
    released, refunded = release.release_po(state, po, "CANCEL")
    po["status"] = PO_STATUS_CANCELLED
    cancelled.append((po, released, refunded))
    return released, refunded


def op_cancel_po(state, request):
    po_id = get_nonempty_str(request, "po_id")
    reason = get_nonempty_str(request, "reason")

    po = state.pos.get(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {po_id}")
    _require_cancellable(po)
    _validate_cancel_tree(state, po, set())

    cancelled = []
    released_each, refunded_credit = _apply_cancel_tree(state, po, set(), cancelled)
    state.po_cancel_reasons[po_id] = reason
    release.sync_root_after_cancel(state, po_id)
    for leaf, leaf_released, leaf_refunded in cancelled:
        outbox.emit_po_event(
            state,
            outbox.EVENT_PO_CANCELLED,
            leaf["po_id"],
            leaf,
            leaf_released,
            leaf_refunded,
        )

    return {
        "po_id": po_id,
        "status": PO_STATUS_CANCELLED,
        "released_each": released_each,
        "refunded_credit": refunded_credit,
    }


# --- Decrease-only amendment ------------------------------------------------
def op_amend_po(state, request):
    po_id = get_nonempty_str(request, "po_id")
    po = state.pos.get(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"po not found: {po_id}")
    if po.get("children"):
        raise DomainError(
            "INVALID_STATE", f"po {po_id} is a split root and cannot be amended"
        )
    if po["status"] != PO_STATUS_RESERVED:
        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} cannot be amended from status {po['status']}",
        )
    if po.get("lot_allocations"):
        raise DomainError(
            "INVALID_STATE",
            f"po {po_id} is FEFO lot-allocated and cannot be amended",
        )

    lines = aggregate_lines(state, request.get("lines"))
    existing = {line["sku_id"]: line["quantity_each"] for line in po["lines"]}
    order = [line["sku_id"] for line in po["lines"]]
    amended = {line["sku_id"]: line["quantity_each"] for line in lines}

    for sku_id, quantity_each in amended.items():
        if sku_id not in existing:
            raise DomainError(
                "INVALID_ARGUMENT",
                f"amendment cannot introduce new sku {sku_id} on po {po_id}",
            )
        if quantity_each > existing[sku_id]:
            raise DomainError(
                "INVALID_ARGUMENT",
                f"amendment cannot increase sku {sku_id}: "
                f"{existing[sku_id]} -> {quantity_each}",
            )

    resulting = []
    for sku_id in order:
        quantity_each = amended.get(sku_id, 0)
        if quantity_each > 0:
            require_multiple(
                order_multiple_for(state, sku_id),
                quantity_each,
                sku_id,
                "amended po line",
            )
        resulting.append((sku_id, quantity_each))

    new_total_each = sum(quantity_each for _, quantity_each in resulting)
    if new_total_each <= 0:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"amendment of po {po_id} cannot leave zero total quantity",
        )
    old_total_each = sum(existing.values())
    released_each = old_total_each - new_total_each
    if released_each <= 0:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"amendment of po {po_id} makes no net reduction",
        )

    # Commit atomically: release the deltas, refund credit, rewrite the PO.
    dc_id = po["dc_id"]
    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)
    for sku_id, quantity_each in resulting:
        delta = existing[sku_id] - quantity_each
        if delta <= 0:
            continue
        movement_id = state.ledger.unique_movement_id(f"AMEND:{po_id}:{sku_id}")
        state.ledger.apply(
            movement_id, reserved_bucket, available_bucket, sku_id, delta
        )

    unit_price = state.po_unit_prices.get(po_id, 0)
    # Refund each touched supplier bucket the exact delta it was charged.
    refunds = {}
    for sku_id, quantity_each in resulting:
        delta = existing[sku_id] - quantity_each
        if delta <= 0:
            continue
        supplier_id = credit.supplier_for_po_sku(state, po_id, sku_id)
        if supplier_id is None:
            continue
        refunds[supplier_id] = refunds.get(supplier_id, 0) + delta * unit_price

    refunded_credit = 0
    charges = state.po_credit_charges.get(po_id)
    for supplier_id, amount in refunds.items():
        refunded_credit += release.refund_store_credit(
            state, po["store_id"], supplier_id, amount
        )
        if charges is not None:
            charges[supplier_id] = max(0, charges.get(supplier_id, 0) - amount)
    po["lines"] = [
        {"sku_id": sku_id, "quantity_each": quantity_each}
        for sku_id, quantity_each in resulting
        if quantity_each > 0
    ]
    po["total_cost"] = new_total_each * unit_price
    outbox.emit_po_event(
        state, outbox.EVENT_PO_AMENDED, po_id, po, released_each, refunded_credit
    )

    return {
        "po_id": po_id,
        "status": po["status"],
        "released_each": released_each,
        "refunded_credit": refunded_credit,
        "total_cost": po["total_cost"],
        "lines": [dict(line) for line in po["lines"]],
    }
