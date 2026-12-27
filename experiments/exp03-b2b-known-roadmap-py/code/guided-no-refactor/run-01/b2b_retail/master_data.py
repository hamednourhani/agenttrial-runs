"""Master data: suppliers, DCs, stores, SKUs, and strict UOM conversion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contract import DomainError
from .validation import (
    optional_non_empty_text,
    require_enum,
    require_list,
    require_non_empty_text,
    require_positive_int,
    require_strict_int,
)

TIERS: tuple[str, ...] = ("FLAGSHIP", "STANDARD", "OUTLET")
UNITS: tuple[str, ...] = ("EACH", "CASE", "PALLET")
ENTITY_TYPES: tuple[str, ...] = ("supplier", "dc", "store", "sku")

DUPLICATE_ENTITY = "DUPLICATE_ENTITY"
NOT_FOUND = "NOT_FOUND"
INVALID_ARGUMENT = "INVALID_ARGUMENT"
SKU_SUPPLIER_MISMATCH = "SKU_SUPPLIER_MISMATCH"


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "name": self.name,
            "tier": self.tier,
            "credit_limit": self.credit_limit,
        }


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


@dataclass(frozen=True)
class VendorPack:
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


class MasterData:
    """Per-system registry of master data plus SKU/vendor pack resolution."""

    def __init__(self) -> None:
        self._suppliers: dict[str, Supplier] = {}
        self._dcs: dict[str, DistributionCenter] = {}
        self._stores: dict[str, Store] = {}
        self._skus: dict[str, Sku] = {}
        self._vendor_packs: dict[tuple[str, str], VendorPack] = {}
        self._store_dc_affinity: dict[str, tuple[str, ...]] = {}

    # --- registrations -------------------------------------------------

    def register_supplier(self, request: dict[str, Any]) -> dict[str, Any]:
        supplier_id = require_non_empty_text(request, "supplier_id")
        name = require_non_empty_text(request, "name")
        if supplier_id in self._suppliers:
            raise DomainError(DUPLICATE_ENTITY, f"Supplier '{supplier_id}' already exists.")
        supplier = Supplier(supplier_id=supplier_id, name=name)
        self._suppliers[supplier_id] = supplier
        return supplier.to_dict()

    def register_dc(self, request: dict[str, Any]) -> dict[str, Any]:
        dc_id = require_non_empty_text(request, "dc_id")
        name = require_non_empty_text(request, "name")
        region = require_non_empty_text(request, "region")
        if dc_id in self._dcs:
            raise DomainError(DUPLICATE_ENTITY, f"DC '{dc_id}' already exists.")
        dc = DistributionCenter(dc_id=dc_id, name=name, region=region)
        self._dcs[dc_id] = dc
        return dc.to_dict()

    def register_store(self, request: dict[str, Any]) -> dict[str, Any]:
        store_id = require_non_empty_text(request, "store_id")
        name = require_non_empty_text(request, "name")
        tier = require_enum(request, "tier", TIERS)
        credit_limit = require_strict_int(request, "credit_limit", min_value=0)
        if store_id in self._stores:
            raise DomainError(DUPLICATE_ENTITY, f"Store '{store_id}' already exists.")
        store = Store(store_id=store_id, name=name, tier=tier, credit_limit=credit_limit)
        self._stores[store_id] = store
        return store.to_dict()

    def register_sku(self, request: dict[str, Any]) -> dict[str, Any]:
        sku_id = require_non_empty_text(request, "sku_id")
        name = require_non_empty_text(request, "name")
        supplier_id = require_non_empty_text(request, "supplier_id")
        units_per_case = require_strict_int(request, "units_per_case", min_value=1)
        cases_per_pallet = require_strict_int(request, "cases_per_pallet", min_value=1)
        if sku_id in self._skus:
            raise DomainError(DUPLICATE_ENTITY, f"SKU '{sku_id}' already exists.")
        self.require_supplier(supplier_id)
        sku = Sku(
            sku_id=sku_id,
            name=name,
            supplier_id=supplier_id,
            units_per_case=units_per_case,
            cases_per_pallet=cases_per_pallet,
        )
        self._skus[sku_id] = sku
        return sku.to_dict()

    def register_vendor_pack(self, request: dict[str, Any]) -> dict[str, Any]:
        sku_id = require_non_empty_text(request, "sku_id")
        supplier_id = require_non_empty_text(request, "supplier_id")
        sku = self.require_sku(sku_id)
        self.require_supplier(supplier_id)
        units_per_case = require_strict_int(request, "units_per_case", min_value=1)
        cases_per_pallet = require_strict_int(request, "cases_per_pallet", min_value=1)
        if supplier_id == sku.supplier_id or (sku_id, supplier_id) in self._vendor_packs:
            raise DomainError(
                DUPLICATE_ENTITY,
                f"Pack configuration already exists for SKU '{sku_id}' and supplier '{supplier_id}'.",
            )
        pack = VendorPack(
            sku_id=sku_id,
            supplier_id=supplier_id,
            units_per_case=units_per_case,
            cases_per_pallet=cases_per_pallet,
        )
        self._vendor_packs[(sku_id, supplier_id)] = pack
        return pack.to_dict()

    def set_store_dc_affinity(self, request: dict[str, Any]) -> dict[str, Any]:
        store_id = require_non_empty_text(request, "store_id")
        self.require_store(store_id)
        raw_priority = require_list(request, "dc_priority")
        if not raw_priority:
            raise DomainError(INVALID_ARGUMENT, "'dc_priority' must be a non-empty list.")
        priority: list[str] = []
        for index, value in enumerate(raw_priority):
            if not isinstance(value, str) or not value.strip():
                raise DomainError(
                    INVALID_ARGUMENT, f"'dc_priority[{index}]' must be a non-empty string."
                )
            if value in priority:
                raise DomainError(
                    INVALID_ARGUMENT, f"'dc_priority' contains duplicate DC '{value}'."
                )
            self.require_dc(value)
            priority.append(value)
        self._store_dc_affinity[store_id] = tuple(priority)
        return {"store_id": store_id, "dc_priority": list(priority)}

    # --- lookups -------------------------------------------------------

    def require_supplier(self, supplier_id: str) -> Supplier:
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise DomainError(NOT_FOUND, f"Unknown supplier: '{supplier_id}'.")
        return supplier

    def require_dc(self, dc_id: str) -> DistributionCenter:
        dc = self._dcs.get(dc_id)
        if dc is None:
            raise DomainError(NOT_FOUND, f"Unknown DC: '{dc_id}'.")
        return dc

    def require_store(self, store_id: str) -> Store:
        store = self._stores.get(store_id)
        if store is None:
            raise DomainError(NOT_FOUND, f"Unknown store: '{store_id}'.")
        return store

    def require_sku(self, sku_id: str) -> Sku:
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError(NOT_FOUND, f"Unknown SKU: '{sku_id}'.")
        return sku

    def dc_priority(self, store_id: str) -> tuple[str, ...] | None:
        """Return the configured DC priority list for a store, or None when unset."""
        self.require_store(store_id)
        return self._store_dc_affinity.get(store_id)

    def get_entity(self, request: dict[str, Any]) -> dict[str, Any]:
        entity_type = require_enum(request, "entity_type", ENTITY_TYPES)
        entity_id = require_non_empty_text(request, "id")
        if entity_type == "supplier":
            return self.require_supplier(entity_id).to_dict()
        if entity_type == "dc":
            return self.require_dc(entity_id).to_dict()
        if entity_type == "store":
            return self.require_store(entity_id).to_dict()
        return self.require_sku(entity_id).to_dict()

    # --- UOM conversion (single source of truth) ------------------------

    def pack_sizes(self, sku_id: str, supplier_id: str | None = None) -> tuple[int, int]:
        """Resolve `(units_per_case, cases_per_pallet)` for a SKU under an optional supplier."""
        sku = self.require_sku(sku_id)
        if supplier_id is None or supplier_id == sku.supplier_id:
            return sku.units_per_case, sku.cases_per_pallet
        pack = self._vendor_packs.get((sku_id, supplier_id))
        if pack is None:
            raise DomainError(
                SKU_SUPPLIER_MISMATCH,
                f"Supplier '{supplier_id}' is not linked to SKU '{sku_id}'.",
            )
        return pack.units_per_case, pack.cases_per_pallet

    def require_supplier_for_sku(self, sku_id: str, supplier_id: str) -> None:
        """Reject a supplier that is neither the SKU's default nor a registered vendor pack."""
        self.pack_sizes(sku_id, supplier_id)

    def to_each(
        self,
        sku_id: str,
        quantity: int,
        unit: str,
        supplier_id: str | None = None,
    ) -> int:
        """Convert a validated quantity in `unit` to integral EACH for `sku_id`."""
        units_per_case, cases_per_pallet = self.pack_sizes(sku_id, supplier_id)
        if unit == "EACH":
            return quantity
        if unit == "CASE":
            return quantity * units_per_case
        if unit == "PALLET":
            return quantity * cases_per_pallet * units_per_case
        raise DomainError("INVALID_ARGUMENT", f"'unit' must be one of {', '.join(UNITS)}.")

    def convert_uom(self, request: dict[str, Any]) -> dict[str, Any]:
        sku_id = require_non_empty_text(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        supplier_id = optional_non_empty_text(request, "supplier_id")
        quantity_each = self.to_each(sku_id, quantity, unit, supplier_id)
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    # --- store credit ---------------------------------------------------

    def default_credit_limit(self, store_id: str) -> int:
        """The store-wide default credit limit that every supplier bucket inherits."""
        return self.require_store(store_id).credit_limit
