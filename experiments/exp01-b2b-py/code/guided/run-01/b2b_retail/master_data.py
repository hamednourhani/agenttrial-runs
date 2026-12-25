"""Master data records and the in-memory registry that owns them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.errors import duplicate_id, not_found

ENTITY_TYPES: tuple[str, ...] = ("supplier", "dc", "store", "sku")


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str

    def to_dict(self) -> dict[str, Any]:
        return {"supplier_id": self.supplier_id, "name": self.name}


@dataclass(frozen=True)
class Dc:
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


EntityRecord = Supplier | Dc | Store | Sku


@dataclass(frozen=True)
class EntityCounts:
    """How many entities of each counted type the registry holds."""

    stores: int
    dcs: int
    skus: int


class MasterData:
    """Owns every registered entity; one instance per system."""

    def __init__(self) -> None:
        self._suppliers: dict[str, Supplier] = {}
        self._dcs: dict[str, Dc] = {}
        self._stores: dict[str, Store] = {}
        self._skus: dict[str, Sku] = {}
        self._buckets: dict[str, dict[str, EntityRecord]] = {
            "supplier": self._suppliers,
            "dc": self._dcs,
            "store": self._stores,
            "sku": self._skus,
        }

    # -- registration ------------------------------------------------------
    def add_supplier(self, supplier: Supplier) -> Supplier:
        _insert(self._suppliers, supplier.supplier_id, supplier, "supplier")
        return supplier

    def add_dc(self, dc: Dc) -> Dc:
        _insert(self._dcs, dc.dc_id, dc, "dc")
        return dc

    def add_store(self, store: Store) -> Store:
        _insert(self._stores, store.store_id, store, "store")
        return store

    def add_sku(self, sku: Sku) -> Sku:
        _insert(self._skus, sku.sku_id, sku, "sku")
        return sku

    # -- lookups -----------------------------------------------------------
    def supplier_exists(self, supplier_id: str) -> bool:
        return supplier_id in self._suppliers

    def require_supplier(self, supplier_id: str) -> Supplier:
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise not_found("supplier", supplier_id)
        return supplier

    def require_sku(self, sku_id: str) -> Sku:
        sku = self._skus.get(sku_id)
        if sku is None:
            raise not_found("sku", sku_id)
        return sku

    def require_dc(self, dc_id: str) -> Dc:
        dc = self._dcs.get(dc_id)
        if dc is None:
            raise not_found("dc", dc_id)
        return dc

    def require_store(self, store_id: str) -> Store:
        store = self._stores.get(store_id)
        if store is None:
            raise not_found("store", store_id)
        return store

    def dcs_in_region(self, region: str) -> tuple[Dc, ...]:
        """Return every DC registered to `region`, in registration order."""
        return tuple(dc for dc in self._dcs.values() if dc.region == region)

    def entity_counts(self) -> EntityCounts:
        """Report how many stores, DCs and SKUs are registered, in O(1)."""
        return EntityCounts(
            stores=len(self._stores),
            dcs=len(self._dcs),
            skus=len(self._skus),
        )

    def all_dcs(self) -> tuple[Dc, ...]:
        """Return every registered DC, in registration order."""
        return tuple(self._dcs.values())

    def all_stores(self) -> tuple[Store, ...]:
        """Return every registered store, in registration order."""
        return tuple(self._stores.values())

    def all_skus(self) -> tuple[Sku, ...]:
        """Return every registered SKU, in registration order."""
        return tuple(self._skus.values())

    def require_entity(self, entity_type: str, entity_id: str) -> EntityRecord:
        record = self._buckets[entity_type].get(entity_id)
        if record is None:
            raise not_found(entity_type, entity_id)
        return record


def _insert(
    bucket: dict[str, EntityRecord],
    entity_id: str,
    record: EntityRecord,
    entity_type: str,
) -> None:
    if entity_id in bucket:
        raise duplicate_id(entity_type, entity_id)
    bucket[entity_id] = record
