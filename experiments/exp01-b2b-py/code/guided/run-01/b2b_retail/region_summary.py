"""Read-only regional aggregate: one SKU's stock and transit at a region's DCs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from b2b_retail.ledger import StockLedger, dc_available_bucket, dc_reserved_bucket
from b2b_retail.master_data import MasterData
from b2b_retail.region_transfers import RegionTransferBook


@dataclass(frozen=True)
class RegionSummary:
    """One SKU's totals across every DC in one region, in EACH units."""

    region: str
    sku_id: str
    dc_available_each: int
    dc_reserved_each: int
    in_transit_outbound_each: int
    in_transit_inbound_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "sku_id": self.sku_id,
            "dc_available_each": self.dc_available_each,
            "dc_reserved_each": self.dc_reserved_each,
            "in_transit_outbound_each": self.in_transit_outbound_each,
            "in_transit_inbound_each": self.in_transit_inbound_each,
        }


class RegionSummaryService:
    """Aggregates one region's DC stock and region transfers; mutates nothing.

    It reads the very ledger and transfer book the owning services write to, so
    the summary can never drift from the state it reports.
    """

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        region_transfers: RegionTransferBook,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._region_transfers = region_transfers

    def get(self, region: str, sku_id: str) -> RegionSummary:
        """Total `sku_id` across the region's DCs and its in-transit shipments."""
        sku = self._master_data.require_sku(sku_id)
        dc_ids = [dc.dc_id for dc in self._master_data.dcs_in_region(region)]
        return RegionSummary(
            region=region,
            sku_id=sku.sku_id,
            dc_available_each=self._bucket_total(
                dc_available_bucket, dc_ids, sku.sku_id
            ),
            dc_reserved_each=self._bucket_total(
                dc_reserved_bucket, dc_ids, sku.sku_id
            ),
            in_transit_outbound_each=sum(
                transfer.quantity_each
                for transfer in self._region_transfers.in_transit_out_of(
                    region, sku.sku_id
                )
            ),
            in_transit_inbound_each=sum(
                transfer.quantity_each
                for transfer in self._region_transfers.in_transit_into(
                    region, sku.sku_id
                )
            ),
        )

    def _bucket_total(
        self,
        bucket_of: Callable[[str], str],
        dc_ids: list[str],
        sku_id: str,
    ) -> int:
        """Sum one bucket family over every DC of the region."""
        return sum(
            self._ledger.balance(bucket_of(dc_id), sku_id) for dc_id in dc_ids
        )
