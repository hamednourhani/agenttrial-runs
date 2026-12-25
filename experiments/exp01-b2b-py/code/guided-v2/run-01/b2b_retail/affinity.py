"""Store-to-DC affinity: ordered DC priority lists used for PO routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import DomainError
from .master_data import MasterDataCatalog
from .validation import require_non_empty_str, require_non_empty_text


@dataclass(frozen=True)
class StoreDcAffinity:
    """One store's ordered DC preference list; the first eligible DC wins."""

    store_id: str
    dc_priority: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "dc_priority": list(self.dc_priority),
        }


class StoreDcAffinityBook:
    """Per-instance registry mapping each store to its DC priority list."""

    def __init__(self) -> None:
        self._priorities: dict[str, tuple[str, ...]] = {}

    def set(self, affinity: StoreDcAffinity) -> StoreDcAffinity:
        """Store ``affinity``, replacing any prior priority list of that store."""
        self._priorities[affinity.store_id] = affinity.dc_priority
        return affinity

    def priority_for(self, store_id: str) -> tuple[str, ...]:
        """Return the DC priority list of ``store_id``; fail when none is configured."""
        priority = self._priorities.get(store_id)
        if priority is None:
            raise DomainError(
                "INVALID_STATE",
                f"Store '{store_id}' has no DC affinity configured.",
            )
        return priority


def parse_store_dc_affinity(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> StoreDcAffinity:
    """Validate a ``set_store_dc_affinity`` request against the catalog."""
    store_id = require_non_empty_str(request, "store_id")
    catalog.get_store(store_id)
    return StoreDcAffinity(
        store_id=store_id,
        dc_priority=_parse_dc_priority(catalog, request),
    )


def _parse_dc_priority(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> tuple[str, ...]:
    """Validate ``dc_priority``: a non-empty list of unique, registered DC ids."""
    raw_priority = request.get("dc_priority")
    if type(raw_priority) is not list or not raw_priority:
        raise DomainError(
            "VALIDATION", "'dc_priority' must be a non-empty list."
        )
    priority: list[str] = []
    seen: set[str] = set()
    for index, raw_entry in enumerate(raw_priority):
        label = f"dc_priority[{index}]"
        dc_id = require_non_empty_text(raw_entry, label)
        if dc_id in seen:
            raise DomainError(
                "VALIDATION",
                f"'dc_priority' must not repeat dc '{dc_id}'.",
            )
        seen.add(dc_id)
        catalog.get_dc(dc_id)
        priority.append(dc_id)
    return tuple(priority)
