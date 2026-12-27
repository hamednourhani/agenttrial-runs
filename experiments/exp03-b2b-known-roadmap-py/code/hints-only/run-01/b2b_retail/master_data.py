"""Master data registry (suppliers, DCs, stores, SKUs) plus UOM conversion."""

from copy import deepcopy

from .constants import ENTITY_TYPES, TIERS, UNITS
from .errors import (
    ApiError,
    DUPLICATE_ID,
    NOT_FOUND,
    UNSUPPORTED_UNIT,
    VALIDATION_ERROR,
)
from .order_rules import OrderRuleRegistry
from .pack_sizes import PackRegistry, default_pack, pack_units_to_each
from .validation import (
    check_non_empty_str,
    require_enum_str,
    require_non_empty_str,
    require_strict_int,
)


def units_to_each(sku, quantity, unit):
    """Convert an integral quantity in ``unit`` to integral EACH for ``sku``.

    Uses the SKU's default (registered supplier) pack configuration.
    """
    return pack_units_to_each(default_pack(sku), quantity, unit)


class MasterData:
    """In-memory master data store. One instance per system instance."""

    def __init__(self):
        self._suppliers = {}
        self._dcs = {}
        self._stores = {}
        self._skus = {}
        # vendor-specific pack sizes + per-sku order rules (both master data)
        self.packs = PackRegistry(self)
        self.order_rules = OrderRuleRegistry(self, self.packs)

    # ------------------------------------------------------------------ ops
    def register_supplier(self, request):
        supplier_id = require_non_empty_str(request, "supplier_id")
        name = require_non_empty_str(request, "name")
        if supplier_id in self._suppliers:
            raise ApiError(DUPLICATE_ID, "supplier already registered: {}".format(supplier_id))
        entity = {"supplier_id": supplier_id, "name": name}
        self._suppliers[supplier_id] = entity
        return deepcopy(entity)

    def register_dc(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        name = require_non_empty_str(request, "name")
        region = require_non_empty_str(request, "region")
        if dc_id in self._dcs:
            raise ApiError(DUPLICATE_ID, "dc already registered: {}".format(dc_id))
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self._dcs[dc_id] = entity
        return deepcopy(entity)

    def register_store(self, request):
        store_id = require_non_empty_str(request, "store_id")
        name = require_non_empty_str(request, "name")
        tier = require_enum_str(request, "tier", TIERS)
        credit_limit = require_strict_int(request, "credit_limit", minimum=0)
        if store_id in self._stores:
            raise ApiError(DUPLICATE_ID, "store already registered: {}".format(store_id))
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self._stores[store_id] = entity
        return deepcopy(entity)

    def register_sku(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        name = require_non_empty_str(request, "name")
        supplier_id = require_non_empty_str(request, "supplier_id")
        units_per_case = require_strict_int(request, "units_per_case", minimum=1)
        cases_per_pallet = require_strict_int(request, "cases_per_pallet", minimum=1)
        if sku_id in self._skus:
            raise ApiError(DUPLICATE_ID, "sku already registered: {}".format(sku_id))
        self.require_supplier(supplier_id)
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._skus[sku_id] = entity
        return deepcopy(entity)

    def convert_uom(self, request):
        return self.packs.convert_uom(request)

    def get_entity(self, request):
        entity_type = require_enum_str(request, "entity_type", ENTITY_TYPES)
        entity_id = require_non_empty_str(request, "id")
        if entity_type == "supplier":
            return deepcopy(self.require_supplier(entity_id))
        if entity_type == "dc":
            return deepcopy(self.require_dc(entity_id))
        if entity_type == "store":
            return deepcopy(self.require_store(entity_id))
        return deepcopy(self.require_sku(entity_id))

    # -------------------------------------------------------------- lookups
    def require_supplier(self, supplier_id):
        check_non_empty_str(supplier_id, "supplier_id")
        entity = self._suppliers.get(supplier_id)
        if entity is None:
            raise ApiError(NOT_FOUND, "unknown supplier: {}".format(supplier_id))
        return entity

    def require_dc(self, dc_id):
        check_non_empty_str(dc_id, "dc_id")
        entity = self._dcs.get(dc_id)
        if entity is None:
            raise ApiError(NOT_FOUND, "unknown dc: {}".format(dc_id))
        return entity

    def require_store(self, store_id):
        check_non_empty_str(store_id, "store_id")
        entity = self._stores.get(store_id)
        if entity is None:
            raise ApiError(NOT_FOUND, "unknown store: {}".format(store_id))
        return entity

    def require_sku(self, sku_id):
        check_non_empty_str(sku_id, "sku_id")
        entity = self._skus.get(sku_id)
        if entity is None:
            raise ApiError(NOT_FOUND, "unknown sku: {}".format(sku_id))
        return entity

    # ---------------------------------------------- vendor packs & order rules
    def pack_for(self, sku, supplier_id=None):
        """Resolve ``(units_per_case, cases_per_pallet)`` for a supplier."""
        return self.packs.pack_for(sku, supplier_id)

    def quantity_each(self, sku, quantity, unit, supplier_id=None):
        """Convert a quantity to EACH using the resolved supplier pack."""
        return self.packs.quantity_each(sku, quantity, unit, supplier_id)

    def is_supplier_linked(self, sku, supplier_id):
        """True iff ``supplier_id`` may supply ``sku`` (default or vendor pack)."""
        return self.packs.is_linked(sku, supplier_id)

    def require_linked_supplier(self, sku, supplier_id):
        """Validate that ``supplier_id`` may supply ``sku``."""
        return self.packs.require_linked(sku, supplier_id)

    def order_multiple_each(self, sku_id):
        return self.order_rules.order_multiple_each(sku_id)

    def moq_each(self, sku_id, supplier_id):
        return self.order_rules.moq_each(sku_id, supplier_id)

    # ------------------------------------------------------ supplier of line
    def line_supplier_id(self, sku, supplier_id=None):
        """Resolve a line's supplier: explicit ``supplier_id`` else SKU default."""
        if supplier_id is not None:
            return supplier_id
        return sku["supplier_id"]


__all__ = ["MasterData", "units_to_each", "UNITS", "VALIDATION_ERROR"]
