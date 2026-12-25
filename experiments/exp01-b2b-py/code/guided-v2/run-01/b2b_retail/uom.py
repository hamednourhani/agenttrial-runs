"""Authoritative Unit-of-Measure conversion rules.

Conversions are driven by a pack-size carrier (any object exposing
``units_per_case`` and ``cases_per_pallet``): a ``Sku`` carries its default
pack configuration, and ``vendor_packs.VendorPack`` one supplier's override.
"""

from __future__ import annotations

from typing import Protocol

from .errors import DomainError

UOM_UNITS: tuple[str, ...] = ("EACH", "CASE", "PALLET")
BASE_UNIT = "EACH"


class PackSizes(Protocol):
    """The pack sizes a UOM conversion needs: case size and cases per pallet."""

    units_per_case: int
    cases_per_pallet: int


def each_per_unit(pack: PackSizes, unit: str) -> int:
    """Return how many EACH units one ``unit`` of ``pack`` contains."""
    if unit == "EACH":
        return 1
    if unit == "CASE":
        return pack.units_per_case
    if unit == "PALLET":
        return pack.cases_per_pallet * pack.units_per_case
    raise DomainError(
        "VALIDATION", f"'unit' must be one of {list(UOM_UNITS)}."
    )


def convert_to_each(pack: PackSizes, quantity: int, unit: str) -> int:
    """Convert ``quantity`` of ``unit`` into the equivalent number of EACH units."""
    return quantity * each_per_unit(pack, unit)
