"""Unit-of-measure conversion driven by one SKU's packing configuration."""

from __future__ import annotations

from dataclasses import dataclass

from b2b_retail.errors import invalid_request
from b2b_retail.master_data import Sku

UOM_UNITS: tuple[str, ...] = ("EACH", "CASE", "PALLET")


@dataclass(frozen=True)
class PackConfig:
    """How many EACH one CASE and one PALLET of a SKU hold for one supplier."""

    units_per_case: int
    cases_per_pallet: int


def sku_pack(sku: Sku) -> PackConfig:
    """Return the SKU's default (single-supplier) packing configuration."""
    return PackConfig(
        units_per_case=sku.units_per_case,
        cases_per_pallet=sku.cases_per_pallet,
    )


def units_per_measure(pack: PackConfig, unit: str) -> int:
    """Return how many EACH units one `unit` of this pack configuration holds."""
    if unit == "EACH":
        return 1
    if unit == "CASE":
        return pack.units_per_case
    if unit == "PALLET":
        return pack.cases_per_pallet * pack.units_per_case
    raise invalid_request(f"unit must be one of: {', '.join(UOM_UNITS)}.")


def convert_to_each(pack: PackConfig, quantity: int, unit: str) -> int:
    """Convert an integral quantity expressed in `unit` into EACH units."""
    return quantity * units_per_measure(pack, unit)
