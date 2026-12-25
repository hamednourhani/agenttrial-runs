"""Read-only cross-echelon Available-to-Promise (ATP) synthesis.

``get_atp`` answers "how much of one SKU can this DC still promise?" without
touching a single piece of state. The figure is assembled from the owning
modules, each of which remains the single source for its own rules: the ledger
for on-hand availability and reservations, ``SupplierPoBook`` for inbound
supplier orders, ``DcTransferBook`` for in-transit inter-DC transfers,
``PurchaseOrderBook`` for backorders, and ``LotBook`` for expiry exposure.

``get_cross_dock_atp`` reports the same read-only picture for cross-docking,
additionally exposing the inbound dock and outbound staging buckets. Staged
stock is reported separately and never enters ``net_atp_each``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .business_clock import BusinessClock
from .dc_transfers import DcTransferBook
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotBook
from .master_data import MasterDataCatalog
from .purchase_orders import PurchaseOrderBook
from .supplier_receiving import SupplierPoBook, outstanding_each
from .validation import optional_iso_date, require_non_empty_str


@dataclass(frozen=True)
class AtpQuery:
    """Validated ``get_atp`` request fields."""

    dc_id: str
    sku_id: str
    as_of_date: str | None


@dataclass(frozen=True)
class AtpLot:
    """The ATP-visible slice of one lot."""

    lot_id: str
    expiry_date: str
    available_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
        }


@dataclass(frozen=True)
class AtpComponents:
    """The cross-echelon inputs of the net ATP rule, all denominated in EACH."""

    available_each: int
    inbound_po_each: int
    in_transit_in_each: int
    backordered_each: int

    @property
    def net_atp_each(self) -> int:
        """Return the single net-ATP formula used by every ATP query."""
        return (
            self.available_each
            + self.inbound_po_each
            + self.in_transit_in_each
            - self.backordered_each
        )


@dataclass(frozen=True)
class AtpSnapshot:
    """An immutable ATP view of one ``(dc_id, sku_id)`` pair, all units in EACH."""

    dc_id: str
    sku_id: str
    available_each: int
    reserved_each: int
    inbound_po_each: int
    in_transit_in_each: int
    backordered_each: int
    net_atp_each: int
    lots: tuple[AtpLot, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "inbound_po_each": self.inbound_po_each,
            "in_transit_in_each": self.in_transit_in_each,
            "backordered_each": self.backordered_each,
            "net_atp_each": self.net_atp_each,
            "lots": [lot.as_dict() for lot in self.lots],
        }


@dataclass(frozen=True)
class CrossDockAtpQuery:
    """Validated ``get_cross_dock_atp`` request fields.

    ``as_of_date`` is ``None`` when the request omitted it, meaning the current
    business clock date is used.
    """

    dc_id: str
    sku_id: str
    as_of_date: str | None


@dataclass(frozen=True)
class CrossDockAtpSnapshot:
    """A read-only cross-dock ATP view of one ``(dc_id, sku_id)`` pair."""

    dc_id: str
    sku_id: str
    as_of_date: str
    available_each: int
    staged_each: int
    inbound_dock_each: int
    net_atp_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "available_each": self.available_each,
            "staged_each": self.staged_each,
            "inbound_dock_each": self.inbound_dock_each,
            "net_atp_each": self.net_atp_each,
        }


def parse_atp_query(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> AtpQuery:
    """Validate a ``get_atp`` request against the registered master data."""
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    as_of_date = optional_iso_date(request, "as_of_date")
    catalog.get_dc(dc_id)
    sku = catalog.get_sku(sku_id)
    return AtpQuery(dc_id=dc_id, sku_id=sku.sku_id, as_of_date=as_of_date)


def parse_cross_dock_atp_query(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> CrossDockAtpQuery:
    """Validate a ``get_cross_dock_atp`` request against the registered master data."""
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    as_of_date = optional_iso_date(request, "as_of_date")
    catalog.get_dc(dc_id)
    sku = catalog.get_sku(sku_id)
    return CrossDockAtpQuery(
        dc_id=dc_id, sku_id=sku.sku_id, as_of_date=as_of_date
    )


class AtpService:
    """Synthesizes ATP figures for one ``(dc_id, sku_id)`` pair, read-only."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        supplier_orders: SupplierPoBook,
        purchase_orders: PurchaseOrderBook,
        transfers: DcTransferBook,
        lots: LotBook,
        clock: BusinessClock,
    ) -> None:
        self._ledger = ledger
        self._supplier_orders = supplier_orders
        self._purchase_orders = purchase_orders
        self._transfers = transfers
        self._lots = lots
        self._clock = clock

    def query(self, query: AtpQuery) -> AtpSnapshot:
        """Return the ATP snapshot of ``query``, with zero side effects.

        An omitted ``as_of_date`` defaults to the business clock date; while the
        clock is unset the legacy behaviour (no expiry filter) is preserved.
        """
        as_of_date = self._clock.date_or_clock(query.as_of_date)
        available_lots = self._lots.lots_at(
            query.dc_id, query.sku_id, as_of_date=as_of_date
        )
        components = self._components(query.dc_id, query.sku_id, as_of_date)
        reserved_each = self._ledger.balance(
            dc_reserved_bucket(query.dc_id), query.sku_id
        )
        return AtpSnapshot(
            dc_id=query.dc_id,
            sku_id=query.sku_id,
            available_each=components.available_each,
            reserved_each=reserved_each,
            inbound_po_each=components.inbound_po_each,
            in_transit_in_each=components.in_transit_in_each,
            backordered_each=components.backordered_each,
            net_atp_each=components.net_atp_each,
            lots=tuple(
                AtpLot(
                    lot_id=lot.lot_id,
                    expiry_date=lot.expiry_date,
                    available_each=lot.available_each,
                )
                for lot in available_lots
            ),
        )

    def query_cross_dock(
        self, query: CrossDockAtpQuery
    ) -> CrossDockAtpSnapshot:
        """Return the cross-dock ATP snapshot of ``query``, with zero side effects.

        An omitted ``as_of_date`` defaults to the business clock date.
        """
        as_of_date = self._clock.as_of_date(query.as_of_date)
        components = self._components(query.dc_id, query.sku_id, as_of_date)
        return CrossDockAtpSnapshot(
            dc_id=query.dc_id,
            sku_id=query.sku_id,
            as_of_date=as_of_date,
            available_each=components.available_each,
            staged_each=self._ledger.balance(
                dc_outbound_staging_bucket(query.dc_id), query.sku_id
            ),
            inbound_dock_each=self._ledger.balance(
                dc_inbound_dock_bucket(query.dc_id), query.sku_id
            ),
            net_atp_each=components.net_atp_each,
        )

    def _components(
        self, dc_id: str, sku_id: str, as_of_date: str | None
    ) -> AtpComponents:
        """Assemble every input of the net ATP formula from its owning module."""
        return AtpComponents(
            available_each=self._available_each(dc_id, sku_id, as_of_date),
            inbound_po_each=sum(
                outstanding_each(order)
                for order in self._supplier_orders.inbound_orders_at(
                    dc_id, sku_id
                )
            ),
            in_transit_in_each=sum(
                transfer.quantity_each
                for transfer in self._transfers.in_transit_to(dc_id, sku_id)
            ),
            backordered_each=self._purchase_orders.backordered_each_at(
                dc_id, sku_id
            ),
        )

    def _available_each(
        self, dc_id: str, sku_id: str, as_of_date: str | None
    ) -> int:
        """Return on-hand availability, net of stock expiring by ``as_of_date``."""
        available_bucket = dc_available_bucket(dc_id)
        materialized = self._ledger.balance(available_bucket, sku_id)
        if as_of_date is None:
            return materialized
        expired_each = sum(
            lot.available_each
            for lot in self._lots.expired_at(dc_id, sku_id, as_of_date)
        )
        return materialized - expired_each
