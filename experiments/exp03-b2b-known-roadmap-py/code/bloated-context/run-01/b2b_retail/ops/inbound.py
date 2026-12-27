"""Inbound supplier purchase orders and DC dock receiving operations.

Supplier POs follow the EDI 855 acknowledgment flow; receiving posts goods
received notes that credit DC available stock from the external vendor. The
receivable statuses and the over-receipt rule live in ``supplier_po`` so
``ops/cross_dock`` applies the exact same supplier PO rules.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.ledger import EXTERNAL_VENDOR, Transfer, dc_available_bucket
from b2b_retail.lookups import require_entity, require_supplier_po
from b2b_retail.ordering import (
    require_minimum_order,
    require_whole_supplier_cases,
)
from b2b_retail.outbox import EventDraft, SPO_RECEIVED
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.supplier_po import (
    ACKNOWLEDGED_STATUS,
    CREATED_STATUS,
    plan_receipt,
    require_receivable,
)
from b2b_retail.uom import to_each
from b2b_retail.validation import require_non_empty_str
from b2b_retail.vendor_packs import require_linked_supplier, resolve_pack


def create_supplier_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Create a supplier purchase order for one SKU and DC.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with supplier, DC, SKU, and quantity.

    Returns:
        dict[str, Any]: The stored supplier PO dictionary.

    Raises:
        DomainError: If identifiers are unknown, mismatched, or invalid.
    """
    spo_id = require_non_empty_str(request.get("spo_id"), "spo_id")
    if state.get_supplier_po(spo_id) is not None:
        raise DomainError("DUPLICATE_ID", f"supplier po already exists: {spo_id}")
    supplier = require_entity(state, request, "supplier")
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    supplier_id = require_linked_supplier(state, sku, supplier["supplier_id"])
    pack = resolve_pack(state, sku, supplier_id)
    ordered_each = to_each(pack, request.get("quantity"), request.get("unit"))
    require_minimum_order(state, sku["sku_id"], supplier_id, ordered_each)
    require_whole_supplier_cases(ordered_each, pack["units_per_case"])
    spo = {
        "spo_id": spo_id,
        "supplier_id": supplier["supplier_id"],
        "dc_id": dc["dc_id"],
        "sku_id": sku["sku_id"],
        "ordered_each": ordered_each,
        "received_each": 0,
        "status": CREATED_STATUS,
    }
    state.save_supplier_po(spo)
    return spo


def acknowledge_supplier_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Acknowledge a created supplier PO, moving it to ACKNOWLEDGED.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the spo_id.

    Returns:
        dict[str, Any]: The updated supplier PO dictionary.

    Raises:
        DomainError: If the PO is unknown or not in CREATED status.
    """
    spo = require_supplier_po(state, request)
    if spo["status"] != CREATED_STATUS:
        raise DomainError(
            "INVALID_STATUS",
            f"Supplier po {spo['spo_id']} cannot be acknowledged from {spo['status']}.",
        )
    updated = {**spo, "status": ACKNOWLEDGED_STATUS}
    state.update_supplier_po(spo["spo_id"], {"status": updated["status"]})
    return updated


def receive_supplier_goods(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Receive inbound goods against an acknowledged supplier PO.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with grn_id, spo_id, quantity, unit.

    Returns:
        dict[str, Any]: Receipt summary including cumulative received quantity.

    Raises:
        DomainError: If the GRN is duplicated, status invalid, or over-receipt.
    """
    grn_id = require_non_empty_str(request.get("grn_id"), "grn_id")
    if state.grn_exists(grn_id):
        raise DomainError("DUPLICATE_ID", f"grn already exists: {grn_id}")
    spo = require_supplier_po(state, request)
    require_receivable(spo)
    sku = require_entity(state, {"sku_id": spo["sku_id"]}, "sku")
    pack = resolve_pack(state, sku, spo["supplier_id"])
    quantity_each = to_each(pack, request.get("quantity"), request.get("unit"))
    receipt = plan_receipt(spo, quantity_each)
    total_received = receipt.total_received_each
    status = receipt.status
    _post_receipt(state, grn_id, spo, quantity_each)
    state.update_supplier_po(spo["spo_id"], {"received_each": total_received, "status": status})
    state.save_grn(
        grn_id,
        {"grn_id": grn_id, "spo_id": spo["spo_id"], "quantity_each": quantity_each, "status": status},
    )
    _record_event(state, spo, quantity_each)
    return {
        "grn_id": grn_id,
        "spo_id": spo["spo_id"],
        "dc_id": spo["dc_id"],
        "sku_id": spo["sku_id"],
        "received_each": quantity_each,
        "total_received_each": total_received,
        "status": status,
    }


def _record_event(state: SystemState, spo: dict[str, Any], quantity_each: int) -> None:
    """Append the SPO_RECEIVED outbox event of a supplier receipt.

    A supplier purchase order belongs to no store, so the event carries no
    ``store_id`` and no monetary amount.

    Args:
        state (SystemState): Owning system state.
        spo (dict[str, Any]): Supplier PO the goods were received against.
        quantity_each (int): Integral received quantity in EACH.

    Returns:
        None.

    Raises:
        None.
    """
    state.outbox.append(
        EventDraft(
            event_type=SPO_RECEIVED,
            entity_id=spo["spo_id"],
            store_id=None,
            dc_id=spo["dc_id"],
            sku_id=spo["sku_id"],
            quantity_each=quantity_each,
            amount=0,
        )
    )


def _post_receipt(
    state: SystemState,
    grn_id: str,
    spo: dict[str, Any],
    quantity_each: int,
) -> None:
    """Credit DC available stock for a validated receipt.

    Args:
        state (SystemState): Owning system state.
        grn_id (str): Goods-received note identifier used for the movement.
        spo (dict[str, Any]): Supplier PO being received.
        quantity_each (int): Integral received quantity in EACH.

    Returns:
        None.

    Raises:
        None.
    """
    state.ledger.post_transfer(
        Transfer(
            base_id=f"GRN:{grn_id}",
            from_bucket=EXTERNAL_VENDOR,
            to_bucket=dc_available_bucket(spo["dc_id"]),
            sku_id=spo["sku_id"],
            quantity_each=quantity_each,
        )
    )
