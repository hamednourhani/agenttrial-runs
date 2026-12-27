"""Cross-echelon Available-to-Promise query (Part 8).

Read-only synthesis of ledger balances, supplier POs, inter-DC transfers,
backordered store POs and lot tracking for one ``(dc_id, sku_id)`` pair.
"""

from .clock import resolve_as_of_date
from .constants import (
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import is_expired
from .validation import require_str_field


class AtpService:
    """Answers availability questions without mutating any system state."""

    def __init__(
        self, master_data, ledger, lots, replenishment, receiving, transfers, clock
    ):
        self._master = master_data
        self._ledger = ledger
        self._lots = lots
        self._replenishment = replenishment
        self._receiving = receiving
        self._transfers = transfers
        self._clock = clock

    def get_atp(self, request):
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self._clock, required=False)
        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        available_each = self._available_each(dc_id, sku_id, as_of_date)
        inbound_po_each = self._receiving.inbound_outstanding_each(dc_id, sku_id)
        in_transit_in_each = self._transfers.in_transit_in_each(dc_id, sku_id)
        backordered_each = self._replenishment.backordered_each(dc_id, sku_id)

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": available_each,
            "reserved_each": self._ledger.get_balance(
                dc_reserved_bucket(dc_id), sku_id
            ),
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": _net_atp_each(
                available_each,
                inbound_po_each,
                in_transit_in_each,
                backordered_each,
            ),
            "lots": [
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "available_each": lot["available_each"],
                }
                for lot in self._lots.live_lots(dc_id, sku_id, as_of_date)
            ],
        }

    def get_cross_dock_atp(self, request):
        """Report stock staged and on the dock alongside normal net ATP."""
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self._clock)
        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        available_each = self._available_each(dc_id, sku_id, as_of_date)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": available_each,
            "staged_each": self._ledger.get_balance(
                dc_outbound_staging_bucket(dc_id), sku_id
            ),
            "inbound_dock_each": self._ledger.get_balance(
                dc_inbound_dock_bucket(dc_id), sku_id
            ),
            "net_atp_each": _net_atp_each(
                available_each,
                self._receiving.inbound_outstanding_each(dc_id, sku_id),
                self._transfers.in_transit_in_each(dc_id, sku_id),
                self._replenishment.backordered_each(dc_id, sku_id),
            ),
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _available_each(self, dc_id, sku_id, as_of_date):
        """Available balance net of lot stock expiring on or before the date."""
        available_each = self._ledger.get_balance(
            dc_available_bucket(dc_id), sku_id
        )
        if as_of_date is None:
            return available_each
        return available_each - self._expired_lot_each(dc_id, sku_id, as_of_date)

    def _expired_lot_each(self, dc_id, sku_id, as_of_date):
        """Remaining lot stock that has already expired on ``as_of_date``."""
        return sum(
            lot["available_each"]
            for lot in self._lots.lots_for(dc_id, sku_id)
            if is_expired(lot, as_of_date)
        )


def _net_atp_each(available_each, inbound_po_each, in_transit_in_each, backordered_each):
    """Single source of truth for the cross-echelon net ATP formula."""
    return available_each + inbound_po_each + in_transit_in_each - backordered_each
