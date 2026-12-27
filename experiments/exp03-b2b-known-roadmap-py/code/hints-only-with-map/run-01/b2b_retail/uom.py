"""Strict integral Unit-of-Measure conversion helpers and pack resolution.

Pack sizes come either from the SKU's default (registered) supplier pack or
from a vendor-specific pack registered for ``(sku_id, supplier_id)``.
"""

from .errors import DomainError
from .validation import UNIT_CASE, UNIT_EACH, UNIT_PALLET, VALID_UNITS


def convert_to_each(units_per_case, cases_per_pallet, quantity, unit):
    """Convert *quantity* expressed in *unit* into whole ``Each`` units."""
    if unit == UNIT_EACH:
        return quantity
    if unit == UNIT_CASE:
        return quantity * units_per_case
    if unit == UNIT_PALLET:
        return quantity * cases_per_pallet * units_per_case
    raise DomainError("INVALID_UNIT", f"unsupported unit: {unit!r} (expected one of {list(VALID_UNITS)})")


def convert_sku_quantity(sku, quantity, unit):
    """Convert a quantity for a registered SKU record into ``Each`` (default pack)."""
    return convert_to_each(
        sku["units_per_case"], sku["cases_per_pallet"], quantity, unit
    )


def is_valid_supplier_for_sku(state, sku, supplier_id):
    """True when *supplier_id* may supply *sku* (default supplier or vendor pack)."""
    if supplier_id == sku["supplier_id"]:
        return True
    return (sku["sku_id"], supplier_id) in state.master.vendor_packs


def pack_for_supplier(state, sku, supplier_id):
    """Return ``(units_per_case, cases_per_pallet)`` for a supplier of *sku*.

    ``None`` selects the SKU's default pack; any other value must be either the
    SKU's default registered supplier or a registered vendor pack.
    """
    if supplier_id is None or supplier_id == sku["supplier_id"]:
        return sku["units_per_case"], sku["cases_per_pallet"]
    pack = state.master.vendor_packs.get((sku["sku_id"], supplier_id))
    if pack is None:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"supplier {supplier_id} is not a valid supplier for sku {sku['sku_id']}",
        )
    return pack["units_per_case"], pack["cases_per_pallet"]


def convert_supplier_quantity(state, sku, quantity, unit, supplier_id=None):
    """Convert *quantity* into ``Each`` using a supplier's pack configuration."""
    units_per_case, cases_per_pallet = pack_for_supplier(state, sku, supplier_id)
    return convert_to_each(units_per_case, cases_per_pallet, quantity, unit)
