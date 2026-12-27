"""Vendor-specific case/pallet pack sizes and pack-aware UOM conversion.

A SKU always carries a default pack configuration (its registered supplier's
``units_per_case`` / ``cases_per_pallet``).  Additional suppliers may be linked
to the same SKU through an explicit vendor pack registration, each with its own
pack sizes.  All conversions resolve exactly one pack configuration:

* ``supplier_id`` omitted / ``None`` -> the SKU's default pack.
* ``supplier_id`` equal to the SKU's default supplier -> the SKU's default pack.
* ``supplier_id`` with a registered vendor pack -> that vendor's pack.
* anything else -> rejected (no state or ledger changes).
"""

from .errors import ApiError, DUPLICATE_ID, NOT_FOUND, UNSUPPORTED_UNIT
from .validation import (
    check_non_empty_str,
    optional_non_empty_str,
    require_non_empty_str,
    require_strict_int,
    require_unit,
)


def pack_units_to_each(pack, quantity, unit):
    """Convert an integral ``quantity`` in ``unit`` to EACH using ``pack``."""
    if unit == "EACH":
        return quantity
    if unit == "CASE":
        return quantity * pack["units_per_case"]
    if unit == "PALLET":
        return quantity * pack["cases_per_pallet"] * pack["units_per_case"]
    raise ApiError(UNSUPPORTED_UNIT, "unsupported unit: {}".format(unit))


def default_pack(sku):
    return {
        "units_per_case": sku["units_per_case"],
        "cases_per_pallet": sku["cases_per_pallet"],
    }


class PackRegistry:
    """Vendor pack configurations keyed by ``(sku_id, supplier_id)``."""

    def __init__(self, master):
        self._master = master
        self._packs = {}

    # ----------------------------------------------------------- operations
    def register_vendor_pack(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        units_per_case = require_strict_int(request, "units_per_case", minimum=1)
        cases_per_pallet = require_strict_int(request, "cases_per_pallet", minimum=1)

        sku = self._master.require_sku(sku_id)
        self._master.require_supplier(supplier_id)
        if supplier_id == sku["supplier_id"] or (sku_id, supplier_id) in self._packs:
            raise ApiError(
                DUPLICATE_ID,
                "pack configuration already exists for sku {} supplier {}".format(
                    sku_id, supplier_id
                ),
            )

        pack = {
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._packs[(sku_id, supplier_id)] = pack
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }

    # -------------------------------------------------------------- lookups
    def is_linked(self, sku, supplier_id):
        """True iff ``supplier_id`` may supply ``sku`` (default or vendor pack)."""
        if supplier_id == sku["supplier_id"]:
            return True
        return (sku["sku_id"], supplier_id) in self._packs

    def require_linked(self, sku, supplier_id):
        check_non_empty_str(supplier_id, "supplier_id")
        if not self.is_linked(sku, supplier_id):
            raise ApiError(
                NOT_FOUND,
                "supplier {} is not linked to sku {}".format(supplier_id, sku["sku_id"]),
            )
        return supplier_id

    def pack_for(self, sku, supplier_id=None):
        """Resolve the pack configuration for ``supplier_id`` on ``sku``."""
        if supplier_id is None:
            return default_pack(sku)
        check_non_empty_str(supplier_id, "supplier_id")
        if supplier_id == sku["supplier_id"]:
            return default_pack(sku)
        pack = self._packs.get((sku["sku_id"], supplier_id))
        if pack is None:
            raise ApiError(
                NOT_FOUND,
                "supplier {} is not linked to sku {}".format(supplier_id, sku["sku_id"]),
            )
        return dict(pack)

    def quantity_each(self, sku, quantity, unit, supplier_id=None):
        """Convert ``quantity`` of ``unit`` to EACH with the resolved pack."""
        pack = self.pack_for(sku, supplier_id)
        return pack_units_to_each(pack, quantity, unit)

    # ---------------------------------------------------- request-level UOM
    def convert_uom(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        unit = require_unit(request, "unit")
        quantity = require_strict_int(request, "quantity", minimum=1)
        supplier_id = optional_non_empty_str(request, "supplier_id")
        sku = self._master.require_sku(sku_id)
        quantity_each = self.quantity_each(sku, quantity, unit, supplier_id)
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}


__all__ = [
    "PackRegistry",
    "pack_units_to_each",
    "default_pack",
]
