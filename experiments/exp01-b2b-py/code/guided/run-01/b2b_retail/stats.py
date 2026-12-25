"""System-wide scale readouts: the entity and log counts a system holds.

Every figure is a length the book that owns the records already keeps, so a
stats read never walks the records it counts and stays O(1) however large the
ledger, PO book, outbox or master data grows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.ledger import StockLedger
from b2b_retail.master_data import MasterData
from b2b_retail.outbox import EventOutbox
from b2b_retail.replenishment import PurchaseOrderBook


@dataclass(frozen=True)
class SystemStats:
    """How many entities and log records one system currently holds."""

    stores_count: int
    dcs_count: int
    skus_count: int
    pos_count: int
    movements_count: int
    outbox_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "stores_count": self.stores_count,
            "dcs_count": self.dcs_count,
            "skus_count": self.skus_count,
            "pos_count": self.pos_count,
            "movements_count": self.movements_count,
            "outbox_count": self.outbox_count,
        }


class SystemStatsService:
    """Reports entity and log counts from the very books that own them."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        orders: PurchaseOrderBook,
        ledger: StockLedger,
        outbox: EventOutbox,
    ) -> None:
        self._master_data = master_data
        self._orders = orders
        self._ledger = ledger
        self._outbox = outbox

    def get(self) -> SystemStats:
        """Report the current store/DC/SKU, PO, movement and outbox counts."""
        entities = self._master_data.entity_counts()
        return SystemStats(
            stores_count=entities.stores,
            dcs_count=entities.dcs,
            skus_count=entities.skus,
            pos_count=self._orders.count(),
            movements_count=self._ledger.movement_count(),
            outbox_count=self._outbox.count(),
        )
