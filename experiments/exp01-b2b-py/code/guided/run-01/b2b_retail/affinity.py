"""Store-to-DC affinity priority lists used for automatic DC selection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from b2b_retail.errors import dc_affinity_required, invalid_request
from b2b_retail.master_data import MasterData


@dataclass(frozen=True)
class StoreDcAffinity:
    """One store's ordered, immutable list of preferred distribution centres."""

    store_id: str
    dc_priority: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "dc_priority": list(self.dc_priority)}


class AffinityService:
    """Owns every store's DC priority list; one instance per system."""

    def __init__(self, master_data: MasterData) -> None:
        self._master_data = master_data
        self._priorities: dict[str, tuple[str, ...]] = {}

    def set(self, store_id: str, dc_priority: Sequence[str]) -> StoreDcAffinity:
        """Replace `store_id`'s priority list after validating every entry."""
        self._master_data.require_store(store_id)
        if not dc_priority:
            raise invalid_request("dc_priority must contain at least one dc_id.")
        if len(set(dc_priority)) != len(dc_priority):
            raise invalid_request("dc_priority must not repeat a dc_id.")
        for dc_id in dc_priority:
            self._master_data.require_dc(dc_id)
        priorities = tuple(dc_priority)
        self._priorities[store_id] = priorities
        return StoreDcAffinity(store_id=store_id, dc_priority=priorities)

    def require(self, store_id: str) -> StoreDcAffinity:
        """Return the priority list for `store_id`, or fail when none is configured."""
        priorities = self._priorities.get(store_id)
        if priorities is None:
            raise dc_affinity_required(store_id)
        return StoreDcAffinity(store_id=store_id, dc_priority=priorities)
