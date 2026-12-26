"""System-wide counters and the page-sliced ledger export (read-only).

Both operations are `O(1)` or `O(page)`: counts come from the owning registries'
lengths and the export slices only the requested window of the append-only
ledger, so neither grows with the size of the ledger.
"""

from __future__ import annotations

from typing import Any

from .contract import Handler, Request
from .ledger import StockLedger
from .master_data import MasterData
from .outbox import EventOutbox
from .replenishment import ReplenishmentService
from .validation import (
    optional_text,
    require_positive_int,
    require_sequence_cursor,
)


class StatsService:
    """Entity/log counters plus deterministic paged reads of the ledger."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        replenishment: ReplenishmentService,
        ledger: StockLedger,
        outbox: EventOutbox,
    ) -> None:
        self._master = master_data
        self._replenishment = replenishment
        self._ledger = ledger
        self._outbox = outbox

    def system_stats(self) -> dict[str, int]:
        """Current entity and log counts, each read in `O(1)`."""
        return {
            "stores_count": self._master.store_count,
            "dcs_count": self._master.dc_count,
            "skus_count": self._master.sku_count,
            "pos_count": self._replenishment.order_count,
            "movements_count": self._ledger.movement_count,
            "outbox_count": self._outbox.count,
        }

    def export_ledger_paged(self, *, limit: int, cursor: str | None) -> dict[str, Any]:
        """One page of ledger movements in ascending 1-based sequence order.

        `cursor` is the string form of the last returned 1-based sequence index
        (`"0"` starts from the beginning), so the page is the slice of exactly
        `limit` movements that follows it.
        """
        start_index = 0 if cursor is None else require_sequence_cursor(cursor, "cursor")
        total_movements = self._ledger.movement_count
        page = self._ledger.page(start=start_index, limit=limit)
        return {
            "movements": [movement.to_dict() for movement in page],
            "next_cursor": _next_page_cursor(start_index, len(page), total_movements),
            "total_movements": total_movements,
        }


def _next_page_cursor(
    start_index: int, returned: int, total_movements: int
) -> str | None:
    """The last returned 1-based sequence index when more movements follow."""
    if returned == 0:
        return None
    last_seq = start_index + returned
    return str(last_seq) if last_seq < total_movements else None


# --- operation handlers ---------------------------------------------------


def _get_system_stats(service: StatsService, request: Request) -> dict[str, int]:
    return service.system_stats()


def _export_ledger_paged(service: StatsService, request: Request) -> dict[str, Any]:
    return service.export_ledger_paged(
        limit=require_positive_int(request.get("limit"), "limit"),
        cursor=optional_text(request, "cursor"),
    )


def handlers(service: StatsService) -> dict[str, Handler]:
    return {
        "get_system_stats": lambda request: _get_system_stats(service, request),
        "export_ledger_paged": lambda request: _export_ledger_paged(service, request),
    }
