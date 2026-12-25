"""Regional partitioning: store region assignment, routing rules, region summary.

A DC carries its ``region`` from registration; a store may optionally be
assigned one through ``set_store_region``. A store *without* an assigned region
stays unrestricted, which keeps every earlier routing rule intact. An assigned
store may only be served by DCs of its own region unless a request explicitly
passes ``allow_cross_region: true``.

This module is the single owner of that rule: ``assert_dc_in_store_region``
guards every explicitly named DC (``submit_po``, ``reserve_fefo_po``),
``candidate_dcs_for_store`` narrows a store's DC priority list, and
``assert_stores_in_dc_region`` guards a DC-centric multi-store request
(``allocate_fair_share``). ``RegionSummaryService`` aggregates one region's
stock position for one SKU across every DC it owns.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from .errors import DomainError
from .ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterDataCatalog
from .region_transfers import RegionTransferBook
from .validation import bool_field, require_non_empty_str


@dataclass(frozen=True)
class StoreRegion:
    """One store's assigned region."""

    store_id: str
    region: str

    def as_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "region": self.region}


class StoreRegionBook:
    """Per-instance registry assigning each store to a region (optional)."""

    def __init__(self) -> None:
        self._regions: dict[str, str] = {}

    def set(self, assignment: StoreRegion) -> StoreRegion:
        """Assign ``assignment.region`` to its store, replacing any prior region."""
        self._regions[assignment.store_id] = assignment.region
        return assignment

    def region_for(self, store_id: str) -> str | None:
        """Return the region assigned to ``store_id``, or ``None`` when unrestricted."""
        return self._regions.get(store_id)


def parse_allow_cross_region(request: dict[str, Any]) -> bool:
    """Return the request's ``allow_cross_region`` flag (strict bool, default False)."""
    return bool_field(request, "allow_cross_region", default=False)


def parse_store_region(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> StoreRegion:
    """Validate a ``set_store_region`` request against the catalog."""
    store_id = require_non_empty_str(request, "store_id")
    region = require_non_empty_str(request, "region")
    catalog.get_store(store_id)
    return StoreRegion(store_id=store_id, region=region)


def assert_dc_in_store_region(
    catalog: MasterDataCatalog,
    regions: StoreRegionBook,
    *,
    store_id: str,
    dc_id: str,
    allow_cross_region: bool,
) -> None:
    """Reject ``dc_id`` when it lies outside the region assigned to ``store_id``."""
    region = regions.region_for(store_id)
    if region is None or allow_cross_region:
        return
    dc = catalog.get_dc(dc_id)
    if dc.region != region:
        raise DomainError(
            "INVALID_STATE",
            f"DC '{dc.dc_id}' is in region '{dc.region}', not in the region "
            f"'{region}' assigned to store '{store_id}'.",
        )


def candidate_dcs_for_store(
    catalog: MasterDataCatalog,
    regions: StoreRegionBook,
    *,
    store_id: str,
    dc_ids: Sequence[str],
    allow_cross_region: bool,
) -> tuple[str, ...]:
    """Return the DCs of ``dc_ids`` an assigned store may be served by.

    Every candidate survives when the store has no assigned region or the
    request allows cross-region routing; otherwise only the DCs of the store's
    region remain. A region that leaves no candidate is rejected rather than
    silently routed elsewhere.
    """
    region = regions.region_for(store_id)
    if region is None or allow_cross_region:
        return tuple(dc_ids)
    permitted = tuple(
        dc_id for dc_id in dc_ids if catalog.get_dc(dc_id).region == region
    )
    if not permitted:
        raise DomainError(
            "INVALID_STATE",
            f"No candidate DC is in region '{region}', the region assigned "
            f"to store '{store_id}'.",
        )
    return permitted


def assert_stores_in_dc_region(
    catalog: MasterDataCatalog,
    regions: StoreRegionBook,
    *,
    dc_id: str,
    store_ids: Sequence[str],
    allow_cross_region: bool,
) -> None:
    """Reject any store whose assigned region differs from ``dc_id``'s region."""
    if allow_cross_region:
        return
    region = catalog.get_dc(dc_id).region
    for store_id in store_ids:
        assigned = regions.region_for(store_id)
        if assigned is not None and assigned != region:
            raise DomainError(
                "INVALID_STATE",
                f"Store '{store_id}' is assigned to region '{assigned}', not "
                f"to the region '{region}' of DC '{dc_id}'.",
            )


@dataclass(frozen=True)
class RegionSummaryQuery:
    """Validated ``get_region_summary`` scope: one region and one SKU."""

    region: str
    sku_id: str


@dataclass(frozen=True)
class RegionSummary:
    """The EACH stock position of one region for one SKU."""

    region: str
    sku_id: str
    dc_available_each: int
    dc_reserved_each: int
    in_transit_outbound_each: int
    in_transit_inbound_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "sku_id": self.sku_id,
            "dc_available_each": self.dc_available_each,
            "dc_reserved_each": self.dc_reserved_each,
            "in_transit_outbound_each": self.in_transit_outbound_each,
            "in_transit_inbound_each": self.in_transit_inbound_each,
        }


def parse_region_summary_query(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> RegionSummaryQuery:
    """Validate a ``get_region_summary`` request against the catalog."""
    region = require_non_empty_str(request, "region")
    sku = catalog.get_sku(require_non_empty_str(request, "sku_id"))
    return RegionSummaryQuery(region=region, sku_id=sku.sku_id)


class RegionSummaryService:
    """Synthesizes one region's stock position for one SKU; strictly read-only."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        transfers: RegionTransferBook,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._transfers = transfers

    def summary(self, query: RegionSummaryQuery) -> RegionSummary:
        """Sum every DC of the region plus its in-transit region transfers."""
        dc_ids = tuple(
            dc.dc_id for dc in self._catalog.dcs_in_region(query.region)
        )
        return RegionSummary(
            region=query.region,
            sku_id=query.sku_id,
            dc_available_each=sum(
                self._ledger.balance(dc_available_bucket(dc_id), query.sku_id)
                for dc_id in dc_ids
            ),
            dc_reserved_each=sum(
                self._ledger.balance(dc_reserved_bucket(dc_id), query.sku_id)
                for dc_id in dc_ids
            ),
            in_transit_outbound_each=self._transfers.in_transit_outbound_each(
                dc_ids, query.sku_id
            ),
            in_transit_inbound_each=self._transfers.in_transit_inbound_each(
                dc_ids, query.sku_id
            ),
        )
