from __future__ import annotations

from typing import Any

from .clock import BusinessClock, resolve_as_of_date
from .contract import Handler, Request
from .dates import optional_iso_date
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotRegistry
from .master_data import MasterData
from .receiving import ReceivingService
from .replenishment import ReplenishmentService
from .transfers import TransferService
from .validation import require_text


class AtpService:
    """Read-only cross-echelon available-to-promise synthesis for one DC SKU."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        lots: LotRegistry,
        receiving: ReceivingService,
        replenishment: ReplenishmentService,
        transfers: TransferService,
        clock: BusinessClock,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._lots = lots
        self._receiving = receiving
        self._replenishment = replenishment
        self._transfers = transfers
        self._clock = clock

    def get_atp(
        self, *, dc_id: str, sku_id: str, as_of_date: str | None = None
    ) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        # An explicit date wins; otherwise the clock filters expiries when set and
        # the legacy unfiltered view applies while the clock is unset.
        resolved_as_of = as_of_date if as_of_date is not None else self._clock.now

        available_each = self._ledger.balance(dc_available_bucket(dc_id), sku.sku_id)
        if resolved_as_of is not None:
            available_each -= self._lots.expired_available_each(
                dc_id, sku.sku_id, resolved_as_of
            )

        reserved_each = self._ledger.balance(dc_reserved_bucket(dc_id), sku.sku_id)
        inbound_po_each = self._receiving.inbound_each(dc_id, sku.sku_id)
        in_transit_in_each = self._transfers.in_transit_in_each(dc_id, sku.sku_id)
        backordered_each = self._replenishment.backordered_each(dc_id, sku.sku_id)
        net_atp_each = available_each + inbound_po_each + in_transit_in_each - backordered_each
        return {
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": net_atp_each,
            "lots": [
                lot.summary()
                for lot in self._lots.available_lots(dc_id, sku.sku_id, resolved_as_of)
            ],
        }

    def get_cross_dock_atp(
        self, *, dc_id: str, sku_id: str, as_of_date: str | None = None
    ) -> dict[str, Any]:
        """Cross-dock view of ATP: non-expired available, staging, dock, and net ATP.

        `net_atp_each` reuses `get_atp`'s formula verbatim, so cross-docked stock
        sitting in `OUTBOUND_STAGING` is reported but never counted as ATP.
        """
        resolved_as_of = resolve_as_of_date(as_of_date, self._clock, "as_of_date")
        atp = self.get_atp(dc_id=dc_id, sku_id=sku_id, as_of_date=resolved_as_of)
        resolved_sku = atp["sku_id"]
        return {
            "dc_id": dc_id,
            "sku_id": resolved_sku,
            "as_of_date": resolved_as_of,
            "available_each": atp["available_each"],
            "staged_each": self._ledger.balance(
                dc_outbound_staging_bucket(dc_id), resolved_sku
            ),
            "inbound_dock_each": self._ledger.balance(
                dc_inbound_dock_bucket(dc_id), resolved_sku
            ),
            "net_atp_each": atp["net_atp_each"],
        }


# --- operation handlers ---------------------------------------------------


def _get_atp(service: AtpService, request: Request) -> dict[str, Any]:
    return service.get_atp(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _get_cross_dock_atp(service: AtpService, request: Request) -> dict[str, Any]:
    return service.get_cross_dock_atp(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def handlers(service: AtpService) -> dict[str, Handler]:
    return {
        "get_atp": lambda request: _get_atp(service, request),
        "get_cross_dock_atp": lambda request: _get_cross_dock_atp(service, request),
    }
