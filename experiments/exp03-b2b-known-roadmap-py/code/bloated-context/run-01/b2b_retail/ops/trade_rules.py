"""Vendor pack registration and per-SKU order-rule configuration operations.

Handles ``register_vendor_pack`` and ``set_sku_order_rules``. Both operations
validate the whole request before the first mutation, so a rejection leaves
existing pack and order-rule settings untouched.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.lookups import require_entity
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_int, require_non_empty_str
from b2b_retail.vendor_packs import is_linked_supplier, require_linked_supplier


def register_vendor_pack(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Register a vendor-specific case and pallet pack size for a SKU.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with sku_id, supplier_id,
            units_per_case, and cases_per_pallet.

    Returns:
        dict[str, Any]: The stored vendor pack dictionary.

    Raises:
        DomainError: If an identifier is unknown, a factor is not an int > 0,
            or the SKU and supplier pair already has a pack configuration.
    """
    sku = require_entity(state, request, "sku")
    supplier = require_entity(state, request, "supplier")
    units_per_case = require_int(request.get("units_per_case"), "units_per_case", 1)
    cases_per_pallet = require_int(request.get("cases_per_pallet"), "cases_per_pallet", 1)
    supplier_id = supplier["supplier_id"]
    if is_linked_supplier(state, sku, supplier_id):
        raise DomainError(
            "DUPLICATE_ID",
            f"Pack configuration already exists for {sku['sku_id']} and {supplier_id}.",
        )
    pack = {
        "sku_id": sku["sku_id"],
        "supplier_id": supplier_id,
        "units_per_case": units_per_case,
        "cases_per_pallet": cases_per_pallet,
    }
    state.save_vendor_pack(sku["sku_id"], supplier_id, pack)
    return dict(pack)


def set_sku_order_rules(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Configure a SKU order multiple and/or a supplier minimum order quantity.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with sku_id plus either
            order_multiple_each or the (supplier_id, moq_each) pair.

    Returns:
        dict[str, Any]: Current order multiple and supplier MOQ map of the SKU.

    Raises:
        DomainError: If the SKU is unknown, the combination of fields is
            incomplete, or any supplied value is invalid.
    """
    sku = require_entity(state, request, "sku")
    multiple = _optional_order_multiple(request)
    supplier_moq = _optional_supplier_moq(state, sku, request)
    if multiple is None and supplier_moq is None:
        raise DomainError(
            "VALIDATION_ERROR",
            "Provide order_multiple_each or both supplier_id and moq_each.",
        )
    if multiple is not None:
        state.set_order_multiple(sku["sku_id"], multiple)
    if supplier_moq is not None:
        state.set_supplier_moq(sku["sku_id"], supplier_moq[0], supplier_moq[1])
    return {
        "sku_id": sku["sku_id"],
        "order_multiple_each": state.get_order_multiple(sku["sku_id"]),
        "supplier_moqs": state.supplier_moqs(sku["sku_id"]),
    }


def _optional_order_multiple(request: dict[str, Any]) -> int | None:
    """Read the optional ``order_multiple_each`` field of a request.

    Args:
        request (dict[str, Any]): Raw set_sku_order_rules request.

    Returns:
        int | None: Validated multiple, or ``None`` when the field is absent.

    Raises:
        DomainError: If the field is present and not a strict int >= 1.
    """
    if "order_multiple_each" not in request:
        return None
    return require_int(request.get("order_multiple_each"), "order_multiple_each", 1)


def _optional_supplier_moq(
    state: SystemState,
    sku: dict[str, Any],
    request: dict[str, Any],
) -> tuple[str, int] | None:
    """Read the optional ``(supplier_id, moq_each)`` pair of a request.

    Args:
        state (SystemState): Owning system state.
        sku (dict[str, Any]): Registered SKU entity.
        request (dict[str, Any]): Raw set_sku_order_rules request.

    Returns:
        tuple[str, int] | None: Validated supplier and MOQ, or ``None`` when
        both fields are absent.

    Raises:
        DomainError: If only one field is present, the supplier is not linked
            to the SKU, or the MOQ is not a strict int >= 1.
    """
    has_supplier = "supplier_id" in request
    has_moq = "moq_each" in request
    if not has_supplier and not has_moq:
        return None
    if has_supplier != has_moq:
        raise DomainError(
            "VALIDATION_ERROR",
            "supplier_id and moq_each must be provided together.",
        )
    supplier_id = require_non_empty_str(request.get("supplier_id"), "supplier_id")
    require_linked_supplier(state, sku, supplier_id)
    moq = require_int(request.get("moq_each"), "moq_each", 1)
    return supplier_id, moq
