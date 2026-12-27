"""Store-to-DC affinity priority lists used for multi-DC routing."""

from .errors import DomainError
from .master_data import require_dc, require_store
from .validation import get_nonempty_str


def get_store_dc_priority(state, store_id):
    """Return the configured DC priority list for a store (or ``None``)."""
    return state.store_dc_affinity.get(store_id)


def _parse_priority(state, raw):
    if not isinstance(raw, list) or not raw:
        raise DomainError("INVALID_ARGUMENT", "dc_priority must be a non-empty list")
    priority = []
    seen = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, str):
            raise DomainError(
                "INVALID_ARGUMENT", f"dc_priority[{index}] must be a string"
            )
        dc_id = entry.strip()
        if not dc_id:
            raise DomainError(
                "INVALID_ARGUMENT", f"dc_priority[{index}] must be a non-empty string"
            )
        require_dc(state, dc_id)
        if dc_id in seen:
            raise DomainError(
                "INVALID_ARGUMENT", f"duplicate dc_id in dc_priority: {dc_id}"
            )
        seen.add(dc_id)
        priority.append(dc_id)
    return priority


def op_set_store_dc_affinity(state, request):
    store_id = get_nonempty_str(request, "store_id")
    require_store(state, store_id)
    priority = _parse_priority(state, request.get("dc_priority"))
    state.store_dc_affinity[store_id] = priority
    return {"store_id": store_id, "dc_priority": list(priority)}
