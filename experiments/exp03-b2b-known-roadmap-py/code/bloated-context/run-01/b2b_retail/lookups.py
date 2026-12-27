"""Shared master-data lookups and position guards used by every operation.

Centralises identifier validation plus existence checks so operations do not
repeat the same retrieval logic, and owns the single reconciliation freeze
guard used by every operation that moves stock at a DC position.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str

ID_FIELDS = {
    "supplier": "supplier_id",
    "dc": "dc_id",
    "store": "store_id",
    "sku": "sku_id",
}


def require_entity(
    state: SystemState,
    request: dict[str, Any],
    entity_type: str,
) -> dict[str, Any]:
    """Validate the entity identifier in a request and load the entity.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request containing the entity identifier.
        entity_type (str): One of supplier, dc, store, sku.

    Returns:
        dict[str, Any]: Copy of the stored entity.

    Raises:
        DomainError: If the identifier is invalid or the entity is unknown.
    """
    field = ID_FIELDS[entity_type]
    entity_id = require_non_empty_str(request.get(field), field)
    entity = state.get_entity(entity_type, entity_id)
    if entity is None:
        raise DomainError("NOT_FOUND", f"Unknown {entity_type}: {entity_id}")
    return entity


def require_po(state: SystemState, po_id: str) -> dict[str, Any]:
    """Load a stored replenishment purchase order.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier to load.

    Returns:
        dict[str, Any]: Copy of the stored purchase order dictionary.

    Raises:
        DomainError: If the purchase order does not exist.
    """
    po = state.get_po(po_id)
    if po is None:
        raise DomainError("NOT_FOUND", f"Unknown po: {po_id}")
    return po


def require_supplier_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Load the supplier purchase order referenced by a request.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the ``spo_id``.

    Returns:
        dict[str, Any]: Copy of the stored supplier PO dictionary.

    Raises:
        DomainError: If the identifier is invalid or unknown.
    """
    spo_id = require_non_empty_str(request.get("spo_id"), "spo_id")
    spo = state.get_supplier_po(spo_id)
    if spo is None:
        raise DomainError("NOT_FOUND", f"Unknown supplier po: {spo_id}")
    return spo


def require_unfrozen_position(state: SystemState, dc_id: str, sku_id: str) -> None:
    """Reject any stock operation touching a frozen DC and SKU position.

    Args:
        state (SystemState): Owning system state.
        dc_id (str): Distribution center identifier.
        sku_id (str): SKU identifier.

    Returns:
        None.

    Raises:
        DomainError: If the reconciliation freeze covers the position.
    """
    if state.is_frozen(dc_id, sku_id):
        raise DomainError("FROZEN_STOCK", f"Reconciliation freeze blocks stock at {dc_id}.")

