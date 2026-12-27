"""Store to distribution center affinity configuration.

Stores an ordered, duplicate-free priority list of registered DCs that
``submit_po`` uses whenever the request omits ``dc_id``.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.lookups import require_entity
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str


def set_store_dc_affinity(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Replace the DC priority list configured for one store.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with store_id and dc_priority.

    Returns:
        dict[str, Any]: Echo of the store identifier and its new priority list.

    Raises:
        DomainError: If the store is unknown or the priority list is invalid.
    """
    store = require_entity(state, request, "store")
    priority = _require_priority(state, request.get("dc_priority"))
    state.set_dc_affinity(store["store_id"], priority)
    return {"store_id": store["store_id"], "dc_priority": priority}


def _require_priority(state: SystemState, raw_priority: Any) -> list[str]:
    """Validate a priority list of unique, registered DC identifiers.

    Args:
        state (SystemState): Owning system state.
        raw_priority (Any): Raw ``dc_priority`` value from the request.

    Returns:
        list[str]: Validated priority list preserving request order.

    Raises:
        DomainError: If the list is empty, not a list, holds duplicates, or
            references an unregistered DC.
    """
    if not isinstance(raw_priority, list) or not raw_priority:
        raise DomainError("VALIDATION_ERROR", "dc_priority must be a non-empty list.")
    priority: list[str] = []
    for raw_dc_id in raw_priority:
        dc_id = require_non_empty_str(raw_dc_id, "dc_priority[]")
        if dc_id in priority:
            raise DomainError(
                "VALIDATION_ERROR",
                f"dc_priority must not repeat dc_id: {dc_id}",
            )
        if state.get_entity("dc", dc_id) is None:
            raise DomainError("NOT_FOUND", f"Unknown dc: {dc_id}")
        priority.append(dc_id)
    return priority
