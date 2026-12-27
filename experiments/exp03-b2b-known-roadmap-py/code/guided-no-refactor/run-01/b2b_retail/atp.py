"""Cross-echelon Available-to-Promise (ATP) query: read-only availability synthesis."""

from __future__ import annotations

from typing import Any

from .clock import BusinessClock
from .inbound import InboundService
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import Lot, LotBook
from .master_data import MasterData
from .purchase_orders import PurchaseOrderBook
from .transfers import InterDcTransferService
from .validation import optional_iso_date, require_non_empty_text


class AtpService:
    """Synthesizes ATP from ledger balances, POs, transfers, backorders, and lots."""

    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        lots: LotBook,
        inbound: InboundService,
        transfers: InterDcTransferService,
        orders: PurchaseOrderBook,
        clock: BusinessClock,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._lots = lots
        self._inbound = inbound
        self._transfers = transfers
        self._orders = orders
        self._clock = clock

    def get_atp(self, request: dict[str, Any]) -> dict[str, Any]:
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        as_of_date = self._clock.resolve_as_of(optional_iso_date(request, "as_of_date"))

        lots_at_location = self._lots.lots_at(dc_id, sku_id)
        available_each = self._available_each(dc_id, sku_id, lots_at_location, as_of_date)
        reserved_each = self._ledger.balance(dc_reserved_bucket(dc_id), sku_id)
        inbound_po_each = self._inbound.inbound_remaining_each(dc_id, sku_id)
        in_transit_in_each = self._transfers.in_transit_in_each(dc_id, sku_id)
        backordered_each = self._orders.backordered_each(dc_id, sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": self._net_atp_each(dc_id, sku_id, available_each),
            "lots": [
                {
                    "lot_id": lot.lot_id,
                    "expiry_date": lot.expiry_date,
                    "available_each": lot.available_each,
                }
                for lot in self._eligible_lots(lots_at_location, as_of_date)
            ],
        }

    def get_cross_dock_atp(self, request: dict[str, Any]) -> dict[str, Any]:
        """Availability view for cross-docking: dock/staged stock plus net ATP."""
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        as_of_date = self._clock.require_as_of(optional_iso_date(request, "as_of_date"))

        lots_at_location = self._lots.lots_at(dc_id, sku_id)
        available_each = self._available_each(dc_id, sku_id, lots_at_location, as_of_date)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": available_each,
            "staged_each": self._ledger.balance(
                dc_outbound_staging_bucket(dc_id), sku_id
            ),
            "inbound_dock_each": self._ledger.balance(
                dc_inbound_dock_bucket(dc_id), sku_id
            ),
            "net_atp_each": self._net_atp_each(dc_id, sku_id, available_each),
        }

    # --- shared availability math ----------------------------------------

    def _available_each(
        self, dc_id: str, sku_id: str, lots_at_location: tuple[Lot, ...], as_of_date: str | None
    ) -> int:
        """Ledger `AVAILABLE` balance less lot stock expired as of `as_of_date`."""
        available_each = self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        if as_of_date is not None:
            available_each -= sum(
                lot.available_each
                for lot in lots_at_location
                if lot.is_expired_on(as_of_date)
            )
        return available_each

    def _net_atp_each(self, dc_id: str, sku_id: str, available_each: int) -> int:
        """Single ATP formula: available + inbound PO + in-transit in - backordered."""
        return (
            available_each
            + self._inbound.inbound_remaining_each(dc_id, sku_id)
            + self._transfers.in_transit_in_each(dc_id, sku_id)
            - self._orders.backordered_each(dc_id, sku_id)
        )

    def _eligible_lots(
        self, lots_at_location: tuple[Lot, ...], as_of_date: str | None
    ) -> list[Lot]:
        """Lots with stock on hand, excluding expired ones when an as-of date is given."""
        return [
            lot
            for lot in lots_at_location
            if lot.available_each > 0
            and (as_of_date is None or not lot.is_expired_on(as_of_date))
        ]
