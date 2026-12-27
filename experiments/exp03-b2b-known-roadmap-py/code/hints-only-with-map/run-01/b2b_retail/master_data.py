"""Master data registration, lookup, and UOM conversion operations."""

from .errors import DomainError
from .uom import convert_supplier_quantity
from .validation import (
    ENTITY_DC,
    ENTITY_SKU,
    ENTITY_STORE,
    ENTITY_SUPPLIER,
    UNIT_EACH,
    VALID_ENTITY_TYPES,
    VALID_TIERS,
    get_enum_str,
    get_non_negative_int,
    get_nonempty_str,
    get_optional_nonempty_str,
    get_positive_int,
    get_unit,
)


class MasterData:
    """In-memory registry of suppliers, DCs, stores, and SKUs."""

    def __init__(self):
        self.suppliers = {}
        self.dcs = {}
        self.stores = {}
        self.skus = {}
        # Vendor-specific pack configurations: (sku_id, supplier_id) -> record
        self.vendor_packs = {}


# --- Internal helpers -------------------------------------------------------
def store_public_view(store):
    """Public view of a store record (credit usage lives in ``credit``)."""
    return {
        "store_id": store["store_id"],
        "name": store["name"],
        "tier": store["tier"],
        "credit_limit": store["credit_limit"],
    }


def require_supplier(state, supplier_id):
    supplier = state.master.suppliers.get(supplier_id)
    if supplier is None:
        raise DomainError("NOT_FOUND", f"supplier not found: {supplier_id}")
    return supplier


def require_dc(state, dc_id):
    dc = state.master.dcs.get(dc_id)
    if dc is None:
        raise DomainError("NOT_FOUND", f"dc not found: {dc_id}")
    return dc


def require_store(state, store_id):
    store = state.master.stores.get(store_id)
    if store is None:
        raise DomainError("NOT_FOUND", f"store not found: {store_id}")
    return store


def require_sku(state, sku_id):
    sku = state.master.skus.get(sku_id)
    if sku is None:
        raise DomainError("NOT_FOUND", f"sku not found: {sku_id}")
    return sku


# --- Operations -------------------------------------------------------------
def op_register_supplier(state, request):
    supplier_id = get_nonempty_str(request, "supplier_id")
    name = get_nonempty_str(request, "name")
    if supplier_id in state.master.suppliers:
        raise DomainError("DUPLICATE_ID", f"supplier already registered: {supplier_id}")
    record = {"supplier_id": supplier_id, "name": name}
    state.master.suppliers[supplier_id] = record
    return dict(record)


def op_register_dc(state, request):
    dc_id = get_nonempty_str(request, "dc_id")
    name = get_nonempty_str(request, "name")
    region = get_nonempty_str(request, "region")
    if dc_id in state.master.dcs:
        raise DomainError("DUPLICATE_ID", f"dc already registered: {dc_id}")
    record = {"dc_id": dc_id, "name": name, "region": region}
    state.master.dcs[dc_id] = record
    return dict(record)


def op_register_store(state, request):
    store_id = get_nonempty_str(request, "store_id")
    name = get_nonempty_str(request, "name")
    tier = get_enum_str(request, "tier", VALID_TIERS)
    credit_limit = get_non_negative_int(request, "credit_limit")
    if store_id in state.master.stores:
        raise DomainError("DUPLICATE_ID", f"store already registered: {store_id}")
    record = {
        "store_id": store_id,
        "name": name,
        "tier": tier,
        "credit_limit": credit_limit,
    }
    state.master.stores[store_id] = record
    return store_public_view(record)


def op_register_sku(state, request):
    sku_id = get_nonempty_str(request, "sku_id")
    name = get_nonempty_str(request, "name")
    supplier_id = get_nonempty_str(request, "supplier_id")
    units_per_case = get_positive_int(request, "units_per_case")
    cases_per_pallet = get_positive_int(request, "cases_per_pallet")
    if sku_id in state.master.skus:
        raise DomainError("DUPLICATE_ID", f"sku already registered: {sku_id}")
    require_supplier(state, supplier_id)
    record = {
        "sku_id": sku_id,
        "name": name,
        "supplier_id": supplier_id,
        "units_per_case": units_per_case,
        "cases_per_pallet": cases_per_pallet,
    }
    state.master.skus[sku_id] = record
    return dict(record)


def op_convert_uom(state, request):
    sku_id = get_nonempty_str(request, "sku_id")
    unit = get_unit(request)
    quantity = get_positive_int(request, "quantity")
    supplier_id = get_optional_nonempty_str(request, "supplier_id")
    sku = require_sku(state, sku_id)
    quantity_each = convert_supplier_quantity(state, sku, quantity, unit, supplier_id)
    return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": UNIT_EACH}


def op_get_entity(state, request):
    entity_type = get_enum_str(request, "entity_type", VALID_ENTITY_TYPES)
    entity_id = get_nonempty_str(request, "id")
    if entity_type == ENTITY_SUPPLIER:
        return dict(require_supplier(state, entity_id))
    if entity_type == ENTITY_DC:
        return dict(require_dc(state, entity_id))
    if entity_type == ENTITY_STORE:
        return store_public_view(require_store(state, entity_id))
    if entity_type == ENTITY_SKU:
        return dict(require_sku(state, entity_id))
    raise DomainError("INVALID_ARGUMENT", f"unsupported entity_type: {entity_type}")
