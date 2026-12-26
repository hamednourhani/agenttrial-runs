from __future__ import annotations

import copy
from typing import Any, Sequence

from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .master_data import MasterData
from .validation import require_list, require_text


class AffinityRegistry:
    """Store-to-DC routing priority lists used when a replenishment PO omits `dc_id`."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._priorities: dict[str, tuple[str, ...]] = {}

    def set_priority(self, *, store_id: str, dc_priority: Sequence[Any]) -> dict[str, Any]:
        self._master.require_store(store_id)
        resolved = self._validate_priority(dc_priority)
        self._priorities[store_id] = resolved
        return {"store_id": store_id, "dc_priority": list(resolved)}

    def priority_for(self, store_id: str) -> tuple[str, ...] | None:
        """Return the configured affinity list for `store_id`, or `None` if unset."""
        return self._priorities.get(store_id)

    def _validate_priority(self, dc_priority: Sequence[Any]) -> tuple[str, ...]:
        if not dc_priority:
            raise DomainError(ERROR_VALIDATION, "'dc_priority' must not be empty.")
        resolved: list[str] = []
        seen: set[str] = set()
        for index, raw_dc_id in enumerate(dc_priority):
            dc = self._master.require_dc(require_text(raw_dc_id, f"dc_priority[{index}]"))
            if dc.dc_id in seen:
                raise DomainError(
                    ERROR_VALIDATION,
                    f"'dc_priority' must not repeat DC '{dc.dc_id}'.",
                )
            seen.add(dc.dc_id)
            resolved.append(dc.dc_id)
        return tuple(resolved)

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every store's DC priority list."""
        return copy.deepcopy({"priorities": self._priorities})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the priority lists with a fresh deep copy of `snapshot`."""
        self._priorities = copy.deepcopy(snapshot["priorities"])


# --- operation handlers ---------------------------------------------------


def _set_store_dc_affinity(registry: AffinityRegistry, request: Request) -> dict[str, Any]:
    return registry.set_priority(
        store_id=require_text(request.get("store_id"), "store_id"),
        dc_priority=require_list(request.get("dc_priority"), "dc_priority"),
    )


def handlers(registry: AffinityRegistry) -> dict[str, Handler]:
    return {"set_store_dc_affinity": lambda request: _set_store_dc_affinity(registry, request)}
