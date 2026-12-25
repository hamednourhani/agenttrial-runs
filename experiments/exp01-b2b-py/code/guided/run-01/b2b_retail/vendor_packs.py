"""Vendor-specific pack sizes: per-`(sku_id, supplier_id)` case/pallet overrides."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.errors import duplicate_id, supplier_mismatch
from b2b_retail.master_data import MasterData, Sku
from b2b_retail.uom import PackConfig, sku_pack


def _pack_key(sku_id: str, supplier_id: str) -> str:
    """Render the `(sku_id, supplier_id)` pair as one reportable identifier."""
    return f"{sku_id}/{supplier_id}"


@dataclass(frozen=True)
class VendorPackDraft:
    """A shape-validated `register_vendor_pack` request, before business rules."""

    sku_id: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int


@dataclass(frozen=True)
class VendorPack:
    """An immutable supplier-specific packing configuration for one SKU."""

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

    def to_pack_config(self) -> PackConfig:
        return PackConfig(
            units_per_case=self.units_per_case,
            cases_per_pallet=self.cases_per_pallet,
        )


class VendorPackService:
    """Owns registered vendor packs and the pack resolution contract.

    Resolution is the single source of truth for "which pack configuration does
    this conversion use": an omitted (or default) supplier converts with the
    SKU's own pack, any other supplier must have a registered vendor pack for
    that SKU and otherwise the pair is rejected before anything is changed.
    """

    def __init__(self, master_data: MasterData) -> None:
        self._master_data = master_data
        self._packs: dict[tuple[str, str], VendorPack] = {}

    def register(self, draft: VendorPackDraft) -> VendorPack:
        """Register one supplier-specific pack configuration for a registered SKU."""
        sku = self._master_data.require_sku(draft.sku_id)
        supplier = self._master_data.require_supplier(draft.supplier_id)
        key = (sku.sku_id, supplier.supplier_id)
        # The SKU's default supplier already has a pack configuration: its own.
        if supplier.supplier_id == sku.supplier_id or key in self._packs:
            raise duplicate_id("vendor_pack", _pack_key(*key))
        pack = VendorPack(
            sku_id=sku.sku_id,
            supplier_id=supplier.supplier_id,
            units_per_case=draft.units_per_case,
            cases_per_pallet=draft.cases_per_pallet,
        )
        self._packs[key] = pack
        return pack

    def resolve(self, sku: Sku, supplier_id: str | None) -> PackConfig:
        """Return the pack configuration to convert `sku` quantities with."""
        if supplier_id is None or supplier_id == sku.supplier_id:
            return sku_pack(sku)
        pack = self._packs.get((sku.sku_id, supplier_id))
        if pack is None:
            raise supplier_mismatch(sku.sku_id, supplier_id, sku.supplier_id)
        return pack.to_pack_config()

    def pack_suppliers(self, sku_id: str) -> tuple[str, ...]:
        """Return the suppliers holding a registered vendor pack for `sku_id`.

        These are exactly the suppliers linked to the SKU besides its primary
        one: the pairs `resolve` accepts a vendor pack configuration for.
        """
        return tuple(
            sorted(
                supplier_id
                for pack_sku_id, supplier_id in self._packs
                if pack_sku_id == sku_id
            )
        )
