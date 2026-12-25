"""Vendor-specific pack sizes and the single pack-resolution rule.

A SKU has one default pack configuration (its registered ``supplier_id`` plus
``units_per_case``/``cases_per_pallet``). Additional suppliers may supply the
same SKU with their own pack configuration, registered through
``register_vendor_pack`` and stored in the per-instance ``VendorPackBook``.
Resolving which pack to convert with is written once, in
``VendorPackBook.resolve``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import DomainError
from .master_data import MasterDataCatalog
from .models import Sku
from .validation import (
    optional_non_empty_str,
    require_int,
    require_non_empty_str,
)

#: The key identifying one pack configuration: a SKU and one of its suppliers.
PackKey = tuple[str, str]


@dataclass(frozen=True)
class VendorPack:
    """One supplier's pack configuration for a SKU."""

    sku_id: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "units_per_case": self.units_per_case,
            "cases_per_pallet": self.cases_per_pallet,
        }


@dataclass(frozen=True)
class VendorPackDraft:
    """Validated ``register_vendor_pack`` request fields (registration aside)."""

    sku_id: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int


def default_pack(sku: Sku) -> VendorPack:
    """Return the SKU's default pack configuration (its registered supplier)."""
    return VendorPack(
        sku_id=sku.sku_id,
        supplier_id=sku.supplier_id,
        units_per_case=sku.units_per_case,
        cases_per_pallet=sku.cases_per_pallet,
    )


def parse_vendor_pack(request: dict[str, Any]) -> VendorPackDraft:
    """Validate the field shapes of a ``register_vendor_pack`` request."""
    return VendorPackDraft(
        sku_id=require_non_empty_str(request, "sku_id"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
        units_per_case=require_int(request, "units_per_case", minimum=1),
        cases_per_pallet=require_int(request, "cases_per_pallet", minimum=1),
    )


def request_supplier_id(request: dict[str, Any]) -> str | None:
    """Return the optional ``supplier_id`` override of a request.

    Absent or ``None`` means "use the SKU's default pack configuration"; any
    other value must be a non-empty string.
    """
    return optional_non_empty_str(request, "supplier_id")


class VendorPackBook:
    """Per-instance registry of vendor packs, keyed by ``(sku_id, supplier_id)``."""

    def __init__(self) -> None:
        self._packs: dict[PackKey, VendorPack] = {}

    def register(
        self, draft: VendorPackDraft, catalog: MasterDataCatalog
    ) -> VendorPack:
        """Register one vendor pack after checking registrations and duplicates.

        A SKU's default supplier already owns its default pack configuration,
        so registering a pack for that supplier is a duplicate too.
        """
        sku = catalog.get_sku(draft.sku_id)
        catalog.get_supplier(draft.supplier_id)
        key = (sku.sku_id, draft.supplier_id)
        if draft.supplier_id == sku.supplier_id or key in self._packs:
            raise DomainError(
                "CONFLICT",
                f"A pack configuration already exists for sku '{sku.sku_id}' "
                f"and supplier '{draft.supplier_id}'.",
            )
        pack = VendorPack(
            sku_id=sku.sku_id,
            supplier_id=draft.supplier_id,
            units_per_case=draft.units_per_case,
            cases_per_pallet=draft.cases_per_pallet,
        )
        self._packs[key] = pack
        return pack

    def packs_for_sku(self, sku_id: str) -> tuple[VendorPack, ...]:
        """Return every registered vendor pack of ``sku_id`` (its non-default suppliers)."""
        return tuple(
            pack for pack in self._packs.values() if pack.sku_id == sku_id
        )

    def resolve(self, sku: Sku, supplier_id: str | None) -> VendorPack:
        """Return the pack configuration to convert ``sku`` with.

        ``supplier_id`` of ``None`` (or the SKU's default supplier) selects the
        SKU's default pack configuration; any other supplier must have a
        registered vendor pack for this SKU.
        """
        if supplier_id is None or supplier_id == sku.supplier_id:
            return default_pack(sku)
        pack = self._packs.get((sku.sku_id, supplier_id))
        if pack is None:
            raise DomainError(
                "VALIDATION",
                f"Supplier '{supplier_id}' is not a registered supplier for "
                f"sku '{sku.sku_id}'.",
            )
        return pack
