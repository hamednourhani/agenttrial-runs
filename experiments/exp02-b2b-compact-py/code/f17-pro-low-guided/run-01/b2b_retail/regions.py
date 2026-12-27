"""Regional eligibility rules shared by store routing, reservations, and allocation.

`RegionPolicy` is the single source of truth for whether a store may be served by
a given distribution center: a store with no assigned region stays unrestricted
(backward compatible), while a store with a region may only touch DCs of that same
region unless the caller passes `allow_cross_region: true`.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .contract import (
    ERROR_INVALID_STATE,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .master_data import DistributionCenter, MasterData
from .validation import optional_bool, require_text


def allow_cross_region(request: Mapping[str, Any]) -> bool:
    """Read the optional strict-bool `allow_cross_region` flag (absent ⇒ `False`)."""
    return optional_bool(request, "allow_cross_region", default=False)


def require_same_region_dcs(
    from_dc: DistributionCenter, to_dc: DistributionCenter
) -> None:
    """Same-region guard for inter-DC rebalancing transfers."""
    if from_dc.region != to_dc.region:
        raise DomainError(
            ERROR_INVALID_STATE,
            f"Distribution centers '{from_dc.dc_id}' ('{from_dc.region}') and "
            f"'{to_dc.dc_id}' ('{to_dc.region}') are in different regions; use an "
            f"inter-region transfer instead.",
        )


class RegionPolicy:
    """Single owner of store-to-DC regional eligibility."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data

    def assign_store_region(self, *, store_id: str, region: str) -> dict[str, Any]:
        """Assign a region to a registered store (replacing any earlier one)."""
        store = self._master.set_store_region(store_id, region)
        return {"store_id": store.store_id, "region": store.region}

    def store_region(self, store_id: str) -> str | None:
        """The store's assigned region, or `None` when it remains unrestricted."""
        return self._master.require_store(store_id).region

    def require_dc_permitted(
        self, *, store_id: str, dc_id: str, allow_cross_region: bool
    ) -> None:
        """Reject serving `store_id` from a DC outside its region unless allowed."""
        region = self.store_region(store_id)
        if region is None or allow_cross_region:
            return
        dc = self._master.require_dc(dc_id)
        if dc.region != region:
            raise DomainError(
                ERROR_VALIDATION,
                f"Store '{store_id}' is in region '{region}' but distribution "
                f"center '{dc.dc_id}' is in region '{dc.region}'.",
            )

    def require_stores_permitted(
        self, *, store_ids: Sequence[str], dc_id: str, allow_cross_region: bool
    ) -> None:
        """Reject the whole request if any store sits outside the DC's region."""
        for store_id in store_ids:
            self.require_dc_permitted(
                store_id=store_id,
                dc_id=dc_id,
                allow_cross_region=allow_cross_region,
            )

    def restrict_dc_ids(
        self, *, store_id: str, dc_ids: Sequence[str], allow_cross_region: bool
    ) -> tuple[str, ...]:
        """Routing candidates: only same-region DCs, unless cross-region is allowed."""
        region = self.store_region(store_id)
        if region is None or allow_cross_region:
            return tuple(dc_ids)
        return tuple(
            dc_id
            for dc_id in dc_ids
            if self._master.require_dc(dc_id).region == region
        )


# --- operation handlers ---------------------------------------------------


def _set_store_region(policy: RegionPolicy, request: Request) -> dict[str, Any]:
    return policy.assign_store_region(
        store_id=require_text(request.get("store_id"), "store_id"),
        region=require_text(request.get("region"), "region"),
    )


def handlers(policy: RegionPolicy) -> dict[str, Handler]:
    return {"set_store_region": lambda request: _set_store_region(policy, request)}
