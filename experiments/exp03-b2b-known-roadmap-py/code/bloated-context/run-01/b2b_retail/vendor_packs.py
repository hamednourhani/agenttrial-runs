"""Vendor-specific pack sizes and pack resolution policy.

A SKU carries one default pack (``units_per_case``/``cases_per_pallet`` on the
SKU entity) plus optional vendor packs registered per ``(sku_id, supplier_id)``.
Every quantity conversion resolves its pack through this module, so supplier
overrides behave identically across all operations.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.uom import to_each
from b2b_retail.validation import require_non_empty_str


def default_pack(sku: dict[str, Any]) -> dict[str, int]:
    """Read the default packing factors registered on a SKU.

    Args:
        sku (dict[str, Any]): Registered SKU entity.

    Returns:
        dict[str, int]: Packing factors of the SKU default supplier.

    Raises:
        None.
    """
    return {
        "units_per_case": sku["units_per_case"],
        "cases_per_pallet": sku["cases_per_pallet"],
    }


def optional_supplier_id(request: dict[str, Any]) -> str | None:
    """Read the optional ``supplier_id`` override of a request.

    Args:
        request (dict[str, Any]): Raw request that may carry ``supplier_id``.

    Returns:
        str | None: Non-empty supplier identifier, or ``None`` when omitted or
        explicitly ``None``.

    Raises:
        DomainError: If the field is present and not a non-empty string.
    """
    raw_supplier_id = request.get("supplier_id")
    if raw_supplier_id is None:
        return None
    return require_non_empty_str(raw_supplier_id, "supplier_id")


def is_linked_supplier(
    state: SystemState,
    sku: dict[str, Any],
    supplier_id: str,
) -> bool:
    """Report whether a supplier may supply a SKU.

    Args:
        state (SystemState): Owning system state.
        sku (dict[str, Any]): Registered SKU entity.
        supplier_id (str): Supplier identifier to test.

    Returns:
        bool: ``True`` for the SKU default supplier or a registered vendor pack.

    Raises:
        None.
    """
    if supplier_id == sku["supplier_id"]:
        return True
    return state.get_vendor_pack(sku["sku_id"], supplier_id) is not None


def require_linked_supplier(
    state: SystemState,
    sku: dict[str, Any],
    supplier_id: str,
) -> str:
    """Reject a supplier that is neither the default nor a registered vendor.

    Args:
        state (SystemState): Owning system state.
        sku (dict[str, Any]): Registered SKU entity.
        supplier_id (str): Supplier identifier to validate.

    Returns:
        str: The validated supplier identifier.

    Raises:
        DomainError: If the supplier is not linked to the SKU.
    """
    if not is_linked_supplier(state, sku, supplier_id):
        raise DomainError(
            "SUPPLIER_MISMATCH",
            f"SKU {sku['sku_id']} is not supplied by {supplier_id}.",
        )
    return supplier_id


def resolve_pack(
    state: SystemState,
    sku: dict[str, Any],
    supplier_id: str | None,
) -> dict[str, Any]:
    """Resolve the packing factors used for a SKU and supplier choice.

    Args:
        state (SystemState): Owning system state.
        sku (dict[str, Any]): Registered SKU entity.
        supplier_id (str | None): Supplier override, or ``None`` for default.

    Returns:
        dict[str, Any]: Packing configuration holding ``units_per_case`` and
        ``cases_per_pallet``.

    Raises:
        DomainError: If the supplier has no registered vendor pack for the SKU.
    """
    if supplier_id is None or supplier_id == sku["supplier_id"]:
        return default_pack(sku)
    pack = state.get_vendor_pack(sku["sku_id"], supplier_id)
    if pack is None:
        raise DomainError(
            "VENDOR_PACK_NOT_FOUND",
            f"No pack configuration for SKU {sku['sku_id']} and supplier {supplier_id}.",
        )
    return pack


def convert_quantity(
    state: SystemState,
    sku: dict[str, Any],
    supplier_id: str | None,
    request: dict[str, Any],
) -> int:
    """Convert ``quantity``/``unit`` of a request into integral EACH.

    Args:
        state (SystemState): Owning system state.
        sku (dict[str, Any]): Registered SKU entity.
        supplier_id (str | None): Supplier override, or ``None`` for default.
        request (dict[str, Any]): Request carrying ``quantity`` and ``unit``.

    Returns:
        int: Quantity expressed in EACH using the resolved pack configuration.

    Raises:
        DomainError: If the supplier pack is unknown or the quantity/unit fails
        validation.
    """
    pack = resolve_pack(state, sku, supplier_id)
    return to_each(pack, request.get("quantity"), request.get("unit"))
