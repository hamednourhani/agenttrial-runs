"""Unit-of-measure conversion rules.

The single authoritative conversion from a requested unit into integral EACH.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.validation import VALID_UNITS, require_choice, require_int


def to_each(sku: dict[str, Any], quantity: Any, unit: Any) -> int:
    """Convert a validated quantity in a given unit into integral EACH.

    Args:
        sku (dict[str, Any]): Registered SKU holding packing factors.
        quantity (Any): Raw quantity; must be a strict int greater than zero.
        unit (Any): Raw unit name; must be EACH, CASE, or PALLET.

    Returns:
        int: Quantity expressed in EACH.

    Raises:
        DomainError: If the quantity or unit fails validation.
    """
    valid_unit = require_choice(unit, "unit", VALID_UNITS)
    valid_quantity = require_int(quantity, "quantity", 1)
    if valid_unit == "EACH":
        return valid_quantity
    if valid_unit == "CASE":
        return valid_quantity * sku["units_per_case"]
    return valid_quantity * sku["cases_per_pallet"] * sku["units_per_case"]
