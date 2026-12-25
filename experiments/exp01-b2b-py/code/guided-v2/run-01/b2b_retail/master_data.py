"""Per-instance registry that owns every registered master data entity."""

from __future__ import annotations

from typing import Any, Callable, Union

from .errors import DomainError
from .models import Dc, Sku, Store, Supplier

Entity = Union[Supplier, Dc, Store, Sku]

ENTITY_TYPES: tuple[str, ...] = ("supplier", "dc", "store", "sku")


class MasterDataCatalog:
    """Stores master data and enforces uniqueness plus referential integrity."""

    def __init__(self) -> None:
        self._suppliers: dict[str, Supplier] = {}
        self._dcs: dict[str, Dc] = {}
        self._stores: dict[str, Store] = {}
        self._skus: dict[str, Sku] = {}
        self._entity_getters: dict[str, Callable[[str], Entity]] = {
            "supplier": self.get_supplier,
            "dc": self.get_dc,
            "store": self.get_store,
            "sku": self.get_sku,
        }

    # -- registration ---------------------------------------------------

    def add_supplier(self, supplier: Supplier) -> Supplier:
        self._add(self._suppliers, supplier.supplier_id, supplier, "supplier")
        return supplier

    def add_dc(self, dc: Dc) -> Dc:
        self._add(self._dcs, dc.dc_id, dc, "dc")
        return dc

    def add_store(self, store: Store) -> Store:
        self._add(self._stores, store.store_id, store, "store")
        return store

    def add_sku(self, sku: Sku) -> Sku:
        self._add(self._skus, sku.sku_id, sku, "sku")
        return sku

    # -- lookups --------------------------------------------------------

    def get_supplier(self, supplier_id: str) -> Supplier:
        return self._get(self._suppliers, supplier_id, "supplier")

    def get_dc(self, dc_id: str) -> Dc:
        return self._get(self._dcs, dc_id, "dc")

    def get_store(self, store_id: str) -> Store:
        return self._get(self._stores, store_id, "store")

    def get_sku(self, sku_id: str) -> Sku:
        return self._get(self._skus, sku_id, "sku")

    def dcs_in_region(self, region: str) -> tuple[Dc, ...]:
        """Return every registered DC of ``region``, in registration order."""
        return tuple(dc for dc in self._dcs.values() if dc.region == region)

    @property
    def dc_count(self) -> int:
        """Return how many DCs are registered (O(1))."""
        return len(self._dcs)

    @property
    def store_count(self) -> int:
        """Return how many stores are registered (O(1))."""
        return len(self._stores)

    @property
    def sku_count(self) -> int:
        """Return how many SKUs are registered (O(1))."""
        return len(self._skus)

    def all_dcs(self) -> tuple[Dc, ...]:
        """Return every registered DC, in registration order."""
        return tuple(self._dcs.values())

    def all_stores(self) -> tuple[Store, ...]:
        """Return every registered store, in registration order."""
        return tuple(self._stores.values())

    def all_skus(self) -> tuple[Sku, ...]:
        """Return every registered SKU, in registration order."""
        return tuple(self._skus.values())

    def fetch_entity(self, entity_type: str, entity_id: str) -> Entity:
        """Return the entity of ``entity_type`` identified by ``entity_id``."""
        getter = self._entity_getters.get(entity_type)
        if getter is None:
            raise DomainError(
                "VALIDATION",
                f"'entity_type' must be one of {list(ENTITY_TYPES)}.",
            )
        return getter(entity_id)

    # -- internals ------------------------------------------------------

    @staticmethod
    def _add(
        registry: dict[str, Any], key: str, entity: Entity, label: str
    ) -> None:
        if key in registry:
            raise DomainError(
                "CONFLICT", f"{label} '{key}' is already registered."
            )
        registry[key] = entity

    @staticmethod
    def _get(registry: dict[str, Any], key: str, label: str) -> Any:
        entity = registry.get(key)
        if entity is None:
            raise DomainError("NOT_FOUND", f"Unknown {label}: '{key}'.")
        return entity
