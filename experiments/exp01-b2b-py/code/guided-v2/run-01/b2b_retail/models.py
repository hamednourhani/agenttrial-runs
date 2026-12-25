"""Immutable master data value objects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STORE_TIERS: tuple[str, ...] = ("FLAGSHIP", "STANDARD", "OUTLET")


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    name: str

    def as_dict(self) -> dict[str, Any]:
        return {"supplier_id": self.supplier_id, "name": self.name}


@dataclass(frozen=True)
class Dc:
    dc_id: str
    name: str
    region: str

    def as_dict(self) -> dict[str, Any]:
        return {"dc_id": self.dc_id, "name": self.name, "region": self.region}


@dataclass(frozen=True)
class Store:
    store_id: str
    name: str
    tier: str
    credit_limit: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "name": self.name,
            "tier": self.tier,
            "credit_limit": self.credit_limit,
        }


@dataclass(frozen=True)
class CauseRef:
    """The operation and primary entity that caused a ledger movement."""

    op: str
    id: str

    def as_dict(self) -> dict[str, str]:
        return {"op": self.op, "id": self.id}


@dataclass(frozen=True)
class Movement:
    """One immutable double-entry stock movement, always denominated in EACH.

    ``occurred_at`` is the business date the movement is booked at (``None``
    when neither the request nor the business clock dated it) and ``cause_ref``
    the operation and primary entity that produced it. Both are lineage
    bookkeeping: :meth:`as_dict` keeps the five-key ledger export schema, while
    :meth:`meta_dict` and :meth:`lineage_entry` expose the metadata.
    """

    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int
    occurred_at: str | None
    cause_ref: CauseRef

    def as_dict(self) -> dict[str, Any]:
        return {
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
        }

    def meta_dict(self) -> dict[str, Any]:
        """Return the export schema plus this movement's business time and cause."""
        return {
            **self.as_dict(),
            "occurred_at": self.occurred_at,
            "cause_ref": self.cause_ref.as_dict(),
        }

    def lineage_entry(self) -> dict[str, Any]:
        """Return this movement as one link of a cause chain."""
        return {
            "movement_id": self.movement_id,
            "op": self.cause_ref.op,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "quantity_each": self.quantity_each,
            "occurred_at": self.occurred_at,
        }


@dataclass(frozen=True)
class Sku:
    sku_id: str
    name: str
    supplier_id: str
    units_per_case: int
    cases_per_pallet: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "name": self.name,
            "supplier_id": self.supplier_id,
            "units_per_case": self.units_per_case,
            "cases_per_pallet": self.cases_per_pallet,
        }
