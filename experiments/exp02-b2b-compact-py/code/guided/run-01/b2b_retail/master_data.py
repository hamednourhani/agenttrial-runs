from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .contract import (
    ERROR_CONFLICT,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .money import BASE_CURRENCY
from .uom import EACH, require_unit, to_each
from .validation import (
    optional_text,
    require_choice,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

# Single source of truth for store tiers and their fair-share priority weights.
_TIER_WEIGHT_RULES: tuple[tuple[str, int], ...] = (
    ("FLAGSHIP", 3),
    ("STANDARD", 2),
    ("OUTLET", 1),
)
STORE_TIERS: tuple[str, ...] = tuple(tier for tier, _ in _TIER_WEIGHT_RULES)
TIER_WEIGHTS: Mapping[str, int] = MappingProxyType(dict(_TIER_WEIGHT_RULES))
ENTITY_TYPES: tuple[str, ...] = ("supplier", "dc", "store", "sku")


def tier_weight(tier: str) -> int:
    """Priority weight of a store tier; rejects unknown tiers."""
    weight = TIER_WEIGHTS.get(tier)
    if weight is None:
        raise DomainError(ERROR_VALIDATION, f"Unknown store tier: '{tier}'.")
    return weight


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str

    def to_dict(self) -> dict[str, Any]:
        return {"supplier_id": self.supplier_id, "name": self.name}


@dataclass(frozen=True)
class DistributionCenter:
    dc_id: str
    name: str
    region: str

    def to_dict(self) -> dict[str, Any]:
        return {"dc_id": self.dc_id, "name": self.name, "region": self.region}


@dataclass(frozen=True)
class Store:
    store_id: str
    name: str
    tier: str
    credit_limit: int
    # Optional regional assignment; `None` keeps the store unrestricted.
    # Not part of `to_dict`, which stays the registered-store schema.
    region: str | None = None
    # The currency this store orders in; every store defaults to the base one.
    # Not part of `to_dict`, which stays the registered-store schema.
    currency: str = BASE_CURRENCY

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "name": self.name,
            "tier": self.tier,
            "credit_limit": self.credit_limit,
        }


@dataclass(frozen=True)
class PackConfig:
    """The pack sizes a given supplier uses for a SKU (default or vendor-specific)."""

    sku_id: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "units_per_case": self.units_per_case,
            "cases_per_pallet": self.cases_per_pallet,
        }

    def to_each(self, quantity: int, unit: str) -> int:
        """Authoritative UOM conversion under this pack configuration."""
        return to_each(
            quantity=quantity,
            unit=unit,
            units_per_case=self.units_per_case,
            cases_per_pallet=self.cases_per_pallet,
        )


@dataclass(frozen=True)
class Sku:
    sku_id: str
    name: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "name": self.name,
            "supplier_id": self.supplier_id,
            "units_per_case": self.units_per_case,
            "cases_per_pallet": self.cases_per_pallet,
        }

    def default_pack(self) -> PackConfig:
        """The pack configuration registered with the SKU itself."""
        return PackConfig(
            sku_id=self.sku_id,
            supplier_id=self.supplier_id,
            units_per_case=self.units_per_case,
            cases_per_pallet=self.cases_per_pallet,
        )

    def to_each(self, quantity: int, unit: str) -> int:
        """UOM conversion using the SKU's default pack configuration."""
        return self.default_pack().to_each(quantity, unit)


class MasterData:
    """Registry of suppliers, distribution centers, stores, and SKUs."""

    def __init__(self) -> None:
        self._suppliers: dict[str, Supplier] = {}
        self._dcs: dict[str, DistributionCenter] = {}
        self._stores: dict[str, Store] = {}
        self._skus: dict[str, Sku] = {}
        self._vendor_packs: dict[tuple[str, str], PackConfig] = {}

    # --- registration -----------------------------------------------------

    def register_supplier(self, *, supplier_id: str, name: str) -> Supplier:
        _reject_duplicate(self._suppliers, supplier_id, "Supplier")
        supplier = Supplier(supplier_id=supplier_id, name=name)
        self._suppliers[supplier_id] = supplier
        return supplier

    def register_dc(self, *, dc_id: str, name: str, region: str) -> DistributionCenter:
        _reject_duplicate(self._dcs, dc_id, "Distribution center")
        dc = DistributionCenter(dc_id=dc_id, name=name, region=region)
        self._dcs[dc_id] = dc
        return dc

    def register_store(self, *, store_id: str, name: str, tier: str, credit_limit: int) -> Store:
        _reject_duplicate(self._stores, store_id, "Store")
        store = Store(store_id=store_id, name=name, tier=tier, credit_limit=credit_limit)
        self._stores[store_id] = store
        return store

    def register_sku(
        self,
        *,
        sku_id: str,
        name: str,
        supplier_id: str,
        units_per_case: int,
        cases_per_pallet: int,
    ) -> Sku:
        _reject_duplicate(self._skus, sku_id, "SKU")
        self.require_supplier(supplier_id)
        sku = Sku(
            sku_id=sku_id,
            name=name,
            supplier_id=supplier_id,
            units_per_case=units_per_case,
            cases_per_pallet=cases_per_pallet,
        )
        self._skus[sku_id] = sku
        return sku

    def register_vendor_pack(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        units_per_case: int,
        cases_per_pallet: int,
    ) -> PackConfig:
        """Register a vendor-specific pack size for one (SKU, supplier) pair."""
        sku = self.require_sku(sku_id)
        self.require_supplier(supplier_id)
        key = (sku.sku_id, supplier_id)
        if supplier_id == sku.supplier_id or key in self._vendor_packs:
            raise DomainError(
                ERROR_CONFLICT,
                f"A pack configuration already exists for SKU '{sku.sku_id}' "
                f"and supplier '{supplier_id}'.",
            )
        pack = PackConfig(
            sku_id=sku.sku_id,
            supplier_id=supplier_id,
            units_per_case=units_per_case,
            cases_per_pallet=cases_per_pallet,
        )
        self._vendor_packs[key] = pack
        return pack

    # --- lookups ----------------------------------------------------------

    @property
    def store_count(self) -> int:
        """Number of registered stores (`O(1)`)."""
        return len(self._stores)

    @property
    def dc_count(self) -> int:
        """Number of registered distribution centers (`O(1)`)."""
        return len(self._dcs)

    @property
    def sku_count(self) -> int:
        """Number of registered SKUs (`O(1)`)."""
        return len(self._skus)

    def stores(self) -> tuple[Store, ...]:
        """Every registered store, ordered by `store_id`."""
        return tuple(sorted(self._stores.values(), key=lambda store: store.store_id))

    def dcs(self) -> tuple[DistributionCenter, ...]:
        """Every registered distribution center, ordered by `dc_id`."""
        return tuple(sorted(self._dcs.values(), key=lambda dc: dc.dc_id))

    def skus(self) -> tuple[Sku, ...]:
        """Every registered SKU, ordered by `sku_id`."""
        return tuple(sorted(self._skus.values(), key=lambda sku: sku.sku_id))


    def require_supplier(self, supplier_id: str) -> Supplier:
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise DomainError(ERROR_NOT_FOUND, f"Supplier '{supplier_id}' is not registered.")
        return supplier

    def require_dc(self, dc_id: str) -> DistributionCenter:
        dc = self._dcs.get(dc_id)
        if dc is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"Distribution center '{dc_id}' is not registered.",
            )
        return dc

    def require_store(self, store_id: str) -> Store:
        store = self._stores.get(store_id)
        if store is None:
            raise DomainError(ERROR_NOT_FOUND, f"Store '{store_id}' is not registered.")
        return store

    def require_sku(self, sku_id: str) -> Sku:
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError(ERROR_NOT_FOUND, f"SKU '{sku_id}' is not registered.")
        return sku

    # --- regions ----------------------------------------------------------

    def set_store_region(self, store_id: str, region: str) -> Store:
        """Assign (or re-assign) the operating region of a registered store."""
        store = self.require_store(store_id)
        updated = replace(store, region=region)
        self._stores[store_id] = updated
        return updated

    # --- currencies -------------------------------------------------------

    def set_store_currency(self, store_id: str, currency: str) -> Store:
        """Set (or re-set) the ordering currency of a registered store."""
        store = self.require_store(store_id)
        updated = replace(store, currency=currency)
        self._stores[store_id] = updated
        return updated

    def dcs_in_region(self, region: str) -> tuple[DistributionCenter, ...]:
        """Every registered DC whose `region` is exactly `region`, in register order."""
        return tuple(dc for dc in self._dcs.values() if dc.region == region)

    def get_entity(self, entity_type: str, entity_id: str) -> dict[str, Any]:
        lookups: dict[str, Callable[[str], Any]] = {
            "supplier": self.require_supplier,
            "dc": self.require_dc,
            "store": self.require_store,
            "sku": self.require_sku,
        }
        lookup = lookups.get(entity_type)
        if lookup is None:
            raise DomainError(ERROR_VALIDATION, f"Unknown entity_type: '{entity_type}'.")
        return lookup(entity_id).to_dict()

    # --- pack resolution & UOM -------------------------------------------

    def resolve_pack(self, sku_id: str, supplier_id: str | None = None) -> PackConfig:
        """Resolve the pack configuration for a SKU, optionally for one supplier.

        `supplier_id` may be omitted (the SKU's default pack), equal to the SKU's
        default supplier, or a supplier with a registered vendor pack for the SKU.
        """
        sku = self.require_sku(sku_id)
        if supplier_id is None or supplier_id == sku.supplier_id:
            return sku.default_pack()
        pack = self._vendor_packs.get((sku.sku_id, supplier_id))
        if pack is None:
            raise DomainError(
                ERROR_VALIDATION,
                f"Supplier '{supplier_id}' is not a valid supplier for SKU '{sku.sku_id}'.",
            )
        return pack

    def vendor_pack_supplier_ids(self, sku_id: str) -> tuple[str, ...]:
        """Suppliers holding a registered vendor pack for `sku_id`, ascending.

        The SKU's own default supplier is never among them: its pack is the SKU's
        default pack, which `resolve_pack` already serves.
        """
        return tuple(
            sorted(
                supplier_id
                for (owner_sku_id, supplier_id) in self._vendor_packs
                if owner_sku_id == sku_id
            )
        )

    def line_supplier_id(self, sku_id: str, supplier_id: str | None = None) -> str:
        """Single line-supplier rule: the explicit supplier, else the SKU's default.

        Every line of an order carries a resolved supplier id so that its cost is
        charged to (and refunded from) exactly one `(store, supplier)` bucket.
        """
        sku = self.require_sku(sku_id)
        if supplier_id is None:
            return sku.supplier_id
        self.require_supplier(supplier_id)
        return supplier_id

    def to_each(
        self,
        sku_id: str,
        quantity: int,
        unit: str,
        *,
        supplier_id: str | None = None,
    ) -> int:
        """Convert `quantity` in `unit` to EACH under the resolved pack configuration."""
        return self.resolve_pack(sku_id, supplier_id).to_each(quantity, unit)

    def convert_uom(
        self,
        *,
        sku_id: str,
        quantity: int,
        unit: str,
        supplier_id: str | None = None,
    ) -> dict[str, Any]:
        pack = self.resolve_pack(sku_id, supplier_id)
        return {
            "sku_id": pack.sku_id,
            "quantity_each": pack.to_each(quantity, unit),
            "unit": EACH,
        }

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every registered entity and vendor pack."""
        return copy.deepcopy(
            {
                "suppliers": self._suppliers,
                "dcs": self._dcs,
                "stores": self._stores,
                "skus": self._skus,
                "vendor_packs": self._vendor_packs,
            }
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace every entity registry with a fresh deep copy of `snapshot`."""
        state = copy.deepcopy(snapshot)
        self._suppliers = state["suppliers"]
        self._dcs = state["dcs"]
        self._stores = state["stores"]
        self._skus = state["skus"]
        self._vendor_packs = state["vendor_packs"]


def _reject_duplicate(registry: dict[str, Any], key: str, label: str) -> None:
    if key in registry:
        raise DomainError(
            ERROR_CONFLICT, f"{label} '{key}' is already registered."
        )


# --- operation handlers ---------------------------------------------------


def _register_supplier(service: MasterData, request: Request) -> dict[str, Any]:
    return service.register_supplier(
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        name=require_text(request.get("name"), "name"),
    ).to_dict()


def _register_dc(service: MasterData, request: Request) -> dict[str, Any]:
    return service.register_dc(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        name=require_text(request.get("name"), "name"),
        region=require_text(request.get("region"), "region"),
    ).to_dict()


def _register_store(service: MasterData, request: Request) -> dict[str, Any]:
    return service.register_store(
        store_id=require_text(request.get("store_id"), "store_id"),
        name=require_text(request.get("name"), "name"),
        tier=require_choice(request.get("tier"), "tier", STORE_TIERS),
        credit_limit=require_non_negative_int(request.get("credit_limit"), "credit_limit"),
    ).to_dict()


def _register_sku(service: MasterData, request: Request) -> dict[str, Any]:
    return service.register_sku(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        name=require_text(request.get("name"), "name"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        units_per_case=require_positive_int(request.get("units_per_case"), "units_per_case"),
        cases_per_pallet=require_positive_int(request.get("cases_per_pallet"), "cases_per_pallet"),
    ).to_dict()


def _register_vendor_pack(service: MasterData, request: Request) -> dict[str, Any]:
    return service.register_vendor_pack(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        units_per_case=require_positive_int(request.get("units_per_case"), "units_per_case"),
        cases_per_pallet=require_positive_int(request.get("cases_per_pallet"), "cases_per_pallet"),
    ).to_dict()


def _convert_uom(service: MasterData, request: Request) -> dict[str, Any]:
    return service.convert_uom(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
        supplier_id=optional_text(request, "supplier_id"),
    )


def _get_entity(service: MasterData, request: Request) -> dict[str, Any]:
    return service.get_entity(
        require_choice(request.get("entity_type"), "entity_type", ENTITY_TYPES),
        require_text(request.get("id"), "id"),
    )


def handlers(service: MasterData) -> dict[str, Handler]:
    return {
        "register_supplier": lambda request: _register_supplier(service, request),
        "register_dc": lambda request: _register_dc(service, request),
        "register_store": lambda request: _register_store(service, request),
        "register_sku": lambda request: _register_sku(service, request),
        "register_vendor_pack": lambda request: _register_vendor_pack(service, request),
        "convert_uom": lambda request: _convert_uom(service, request),
        "get_entity": lambda request: _get_entity(service, request),
    }
