from __future__ import annotations

from typing import Any

from .validation import require_choice

EACH = "EACH"
CASE = "CASE"
PALLET = "PALLET"
UNITS: tuple[str, ...] = (EACH, CASE, PALLET)


def require_unit(value: Any, field: str = "unit") -> str:
    """Accept only one of the supported UOM codes."""
    return require_choice(value, field, UNITS)


def to_each(*, quantity: int, unit: str, units_per_case: int, cases_per_pallet: int) -> int:
    """Convert a strictly integral quantity in `unit` into whole EACH units."""
    resolved = require_unit(unit)
    quantity_each = quantity
    if resolved == CASE:
        quantity_each = quantity * units_per_case
    elif resolved == PALLET:
        quantity_each = quantity * cases_per_pallet * units_per_case
    return quantity_each
