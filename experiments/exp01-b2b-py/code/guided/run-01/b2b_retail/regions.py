"""Regional partitioning: store region assignment and the one regional access rule.

Each DC is registered with a region. A store may optionally be assigned a region
through `set_store_region`; a store with no assigned region stays unrestricted,
so every behaviour that predates regional partitioning keeps working unchanged.
This module owns that assignment book and the two regional pairing rules every
operation shares: which DCs a regional store may trade with, and which DC pairs a
region transfer may join.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.errors import invalid_request, transfer_region_mismatch
from b2b_retail.master_data import Dc, MasterData


@dataclass(frozen=True)
class StoreRegion:
    """One store's regional assignment."""

    store_id: str
    region: str

    def to_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "region": self.region}


class StoreRegionBook:
    """Owns every store's assigned region; one instance per system."""

    def __init__(self) -> None:
        self._regions: dict[str, str] = {}

    def assign(self, store_id: str, region: str) -> StoreRegion:
        """Assign (or reassign) `store_id`'s region and return the assignment."""
        self._regions[store_id] = region
        return StoreRegion(store_id=store_id, region=region)

    def region_of(self, store_id: str) -> str | None:
        """Return the region assigned to `store_id`, or None when unrestricted."""
        return self._regions.get(store_id)


class RegionService:
    """Assigns stores to regions; the single owner of the store-region rule."""

    def __init__(self, master_data: MasterData, regions: StoreRegionBook) -> None:
        self._master_data = master_data
        self._regions = regions

    def set_store_region(self, store_id: str, region: str) -> StoreRegion:
        """Assign `region` to a registered store, replacing any earlier one."""
        store = self._master_data.require_store(store_id)
        return self._regions.assign(store.store_id, region)


def region_conflicts(store_region: str | None, dc_region: str) -> bool:
    """Report whether an assigned store region forbids trading with a DC region.

    An unassigned store (`None`) is unrestricted, which is what keeps stores
    registered before regional partitioning trading with every DC.
    """
    return store_region is not None and store_region != dc_region


def require_store_region_access(
    store_id: str,
    store_region: str | None,
    dc_region: str,
    *,
    allow_cross_region: bool,
) -> None:
    """Reject a store/DC pairing that spans regions without cross-region consent.

    This is the one place the regional restriction on store demand is enforced,
    so PO submission, FEFO reservation and fair-share allocation all admit and
    reject exactly the same pairings.
    """
    if allow_cross_region or not region_conflicts(store_region, dc_region):
        return
    raise invalid_request(
        f"Store '{store_id}' is assigned to region '{store_region}' and cannot "
        f"trade with a DC in region '{dc_region}' without allow_cross_region."
    )


def require_distinct_dc_regions(from_dc: Dc, to_dc: Dc) -> None:
    """Reject an inter-region transfer whose DCs already share one region."""
    if from_dc.region != to_dc.region:
        return
    raise transfer_region_mismatch(
        f"DC {from_dc.dc_id} and DC {to_dc.dc_id} are both in region "
        f"{from_dc.region}; an inter-region transfer needs two different regions."
    )


def require_shared_dc_region(from_dc: Dc, to_dc: Dc) -> None:
    """Reject a plain inter-DC transfer that crosses a regional boundary.

    Within one region stock still rebalances through `initiate_dc_transfer`;
    crossing regions has to go through the two-phase `initiate_region_transfer`
    / `complete_region_transfer` pair instead.
    """
    if from_dc.region == to_dc.region:
        return
    raise transfer_region_mismatch(
        f"DC {from_dc.dc_id} is in region {from_dc.region} but DC {to_dc.dc_id} "
        f"is in region {to_dc.region}; inter-DC transfers must stay within one "
        "region, use initiate_region_transfer to cross regions."
    )
