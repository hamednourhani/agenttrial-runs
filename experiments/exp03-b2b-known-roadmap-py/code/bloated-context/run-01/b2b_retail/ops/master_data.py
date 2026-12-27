"""Master-data registration, UOM conversion, and entity lookup operations.

Handles the ``register_*``, ``convert_uom``, and ``get_entity`` operations.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.lookups import require_entity
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import (
    VALID_TIERS,
    require_choice,
    require_int,
    require_non_empty_str,
)
from b2b_retail.vendor_packs import convert_quantity, optional_supplier_id

ENTITY_TYPES = ("supplier", "dc", "store", "sku")


def register_supplier(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Register a supplier in the master data.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying supplier_id and name.

    Returns:
        dict[str, Any]: The stored supplier dictionary.

    Raises:
        DomainError: If the input is invalid or the supplier already exists.
    """
    supplier_id = require_non_empty_str(request.get("supplier_id"), "supplier_id")
    name = require_non_empty_str(request.get("name"), "name")
    _reject_duplicate(state, "supplier", supplier_id)
    entity = {"supplier_id": supplier_id, "name": name}
    state.save_entity("supplier", supplier_id, entity)
    return entity


def register_dc(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Register a distribution center in the master data.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying dc_id, name, and region.

    Returns:
        dict[str, Any]: The stored distribution center dictionary.

    Raises:
        DomainError: If the input is invalid or the DC already exists.
    """
    dc_id = require_non_empty_str(request.get("dc_id"), "dc_id")
    name = require_non_empty_str(request.get("name"), "name")
    region = require_non_empty_str(request.get("region"), "region")
    _reject_duplicate(state, "dc", dc_id)
    entity = {"dc_id": dc_id, "name": name, "region": region}
    state.save_entity("dc", dc_id, entity)
    return entity


def register_store(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Register a retail store together with its credit limit.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with store_id, name, tier, credit_limit.

    Returns:
        dict[str, Any]: The stored store dictionary.

    Raises:
        DomainError: If the input is invalid or the store already exists.
    """
    store_id = require_non_empty_str(request.get("store_id"), "store_id")
    name = require_non_empty_str(request.get("name"), "name")
    tier = require_choice(request.get("tier"), "tier", VALID_TIERS)
    credit_limit = require_int(request.get("credit_limit"), "credit_limit", 0)
    _reject_duplicate(state, "store", store_id)
    entity = {
        "store_id": store_id,
        "name": name,
        "tier": tier,
        "credit_limit": credit_limit,
    }
    state.save_entity("store", store_id, entity)
    return entity


def register_sku(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Register a SKU owned by an already registered supplier.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with SKU identity and packing factors.

    Returns:
        dict[str, Any]: The stored SKU dictionary.

    Raises:
        DomainError: If the input is invalid, duplicated, or supplier unknown.
    """
    sku_id = require_non_empty_str(request.get("sku_id"), "sku_id")
    name = require_non_empty_str(request.get("name"), "name")
    supplier = require_entity(state, request, "supplier")
    units_per_case = require_int(request.get("units_per_case"), "units_per_case", 1)
    cases_per_pallet = require_int(request.get("cases_per_pallet"), "cases_per_pallet", 1)
    _reject_duplicate(state, "sku", sku_id)
    entity = {
        "sku_id": sku_id,
        "name": name,
        "supplier_id": supplier["supplier_id"],
        "units_per_case": units_per_case,
        "cases_per_pallet": cases_per_pallet,
    }
    state.save_entity("sku", sku_id, entity)
    return entity


def convert_uom(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Convert a strictly integral quantity into EACH for a SKU.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with sku_id, quantity, unit, and the
            optional vendor ``supplier_id`` pack override.

    Returns:
        dict[str, Any]: Conversion result expressed in EACH.

    Raises:
        DomainError: If the SKU or supplier pack is unknown or the
            quantity/unit is invalid.
    """
    sku = require_entity(state, request, "sku")
    quantity_each = convert_quantity(
        state,
        sku,
        optional_supplier_id(request),
        request,
    )
    return {"sku_id": sku["sku_id"], "quantity_each": quantity_each, "unit": "EACH"}


def get_entity(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Return the stored dictionary for one master-data entity.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with entity_type and id.

    Returns:
        dict[str, Any]: Copy of the stored entity dictionary.

    Raises:
        DomainError: If the entity type or identifier is invalid/unknown.
    """
    entity_type = require_choice(request.get("entity_type"), "entity_type", ENTITY_TYPES)
    entity_id = require_non_empty_str(request.get("id"), "id")
    entity = state.get_entity(entity_type, entity_id)
    if entity is None:
        raise DomainError("NOT_FOUND", f"Unknown {entity_type}: {entity_id}")
    return entity


def _reject_duplicate(state: SystemState, entity_type: str, entity_id: str) -> None:
    """Reject an identifier that is already registered for the type.

    Args:
        state (SystemState): Owning system state.
        entity_type (str): One of supplier, dc, store, sku.
        entity_id (str): Identifier to check.

    Returns:
        None.

    Raises:
        DomainError: If the entity already exists.
    """
    if state.get_entity(entity_type, entity_id) is not None:
        raise DomainError("DUPLICATE_ID", f"{entity_type} already exists: {entity_id}")
