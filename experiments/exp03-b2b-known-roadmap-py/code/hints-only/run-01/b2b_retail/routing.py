"""Store-to-DC affinity routing tables.

Each store may declare an ordered list of preferred DCs.  Replenishment uses
this list to pick a DC automatically when ``dc_id`` is omitted from a PO.
"""

from .errors import ApiError, VALIDATION_ERROR
from .validation import check_non_empty_str, require_field, require_non_empty_str


class AffinityRouter:
    def __init__(self, master):
        self._master = master
        self._affinity = {}

    def set_store_dc_affinity(self, request):
        store_id = require_non_empty_str(request, "store_id")
        self._master.require_store(store_id)
        raw_priority = require_field(request, "dc_priority")
        if not isinstance(raw_priority, list):
            raise ApiError(VALIDATION_ERROR, "dc_priority must be a list")
        if not raw_priority:
            raise ApiError(VALIDATION_ERROR, "dc_priority must be a non-empty list")

        priority = []
        seen = set()
        for index, value in enumerate(raw_priority):
            dc_id = check_non_empty_str(value, "dc_priority[{}]".format(index))
            if dc_id in seen:
                raise ApiError(
                    VALIDATION_ERROR,
                    "duplicate dc_id in dc_priority: {}".format(dc_id),
                )
            self._master.require_dc(dc_id)
            seen.add(dc_id)
            priority.append(dc_id)

        self._affinity[store_id] = priority
        return {"store_id": store_id, "dc_priority": list(priority)}

    # -------------------------------------------------------------- lookups
    def priority_for(self, store_id):
        return list(self._affinity.get(store_id, []))

    def has_affinity(self, store_id):
        return store_id in self._affinity
