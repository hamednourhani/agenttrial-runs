"""Cross-echelon available-to-promise (ATP) read-only query."""

from .ledger import (
    dc_available,
    dc_inbound_dock,
    dc_outbound_staging,
    dc_reserved,
)
from .orders import BACKORDERED
from .receiving import ACKNOWLEDGED, CREATED, PARTIALLY_RECEIVED
from .transfers import TRANSFER_IN_TRANSIT
from .validation import require_str, resolve_as_of_date

_INBOUND_STATUSES = (CREATED, ACKNOWLEDGED, PARTIALLY_RECEIVED)


class AtpService:
    """Synthesizes availability across ledger, lots, POs and transfers.

    Every lookup is read-only: the query never mutates balances, lots, POs,
    transfers or credit state.
    """

    def __init__(self, master, ledger, orders, receiving, transfers, lots,
                 clock=None):
        self.master = master
        self.ledger = ledger
        self.orders = orders
        self.receiving = receiving
        self.transfers = transfers
        self.lots = lots
        self.clock = clock

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _inbound_po_each(self, dc_id, sku_id):
        total = 0
        for spo in self.receiving.supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in _INBOUND_STATUSES:
                continue
            total += spo["ordered_each"] - spo["received_each"]
        return total

    def _in_transit_in_each(self, dc_id, sku_id):
        total = 0
        for transfer in self.transfers.transfers.values():
            if transfer["to_dc_id"] != dc_id or transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != TRANSFER_IN_TRANSIT:
                continue
            total += transfer["quantity_each"]
        return total

    def _backordered_each(self, dc_id, sku_id):
        total = 0
        for po in self.orders.pos.values():
            if po["dc_id"] != dc_id or po["status"] != BACKORDERED:
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id:
                    total += line["quantity_each"]
        return total

    # ------------------------------------------------------------------
    # operation
    # ------------------------------------------------------------------
    def get_atp(self, request):
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        self.master.get_dc(dc_id)
        self.master.get_sku(sku_id)

        # Explicit as_of_date always wins; otherwise fall back to the business
        # clock date, and to the legacy "no expiry filter" when unset.
        as_of_date = resolve_as_of_date(
            request, self.clock, required=False
        )

        dc_lots = self.lots.lots_for(dc_id, sku_id)

        available_each = self.ledger.balance(dc_available(dc_id), sku_id)
        if as_of_date is not None:
            expired_available = sum(
                lot["available_each"]
                for lot in dc_lots
                if lot["expiry_date"] <= as_of_date
            )
            available_each -= expired_available

        reserved_each = self.ledger.balance(dc_reserved(dc_id), sku_id)
        inbound_po_each = self._inbound_po_each(dc_id, sku_id)
        in_transit_in_each = self._in_transit_in_each(dc_id, sku_id)
        backordered_each = self._backordered_each(dc_id, sku_id)

        net_atp_each = (
            available_each + inbound_po_each + in_transit_in_each - backordered_each
        )

        lot_rows = [
            {
                "lot_id": lot["lot_id"],
                "expiry_date": lot["expiry_date"],
                "available_each": lot["available_each"],
            }
            for lot in dc_lots
            if lot["available_each"] > 0
            and (as_of_date is None or lot["expiry_date"] > as_of_date)
        ]
        lot_rows.sort(key=lambda row: (row["expiry_date"], row["lot_id"]))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": net_atp_each,
            "lots": lot_rows,
        }

    def get_cross_dock_atp(self, request):
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        self.master.get_dc(dc_id)
        self.master.get_sku(sku_id)
        as_of_date = resolve_as_of_date(request, self.clock)

        dc_lots = self.lots.lots_for(dc_id, sku_id)

        available_each = self.ledger.balance(dc_available(dc_id), sku_id)
        expired_available = sum(
            lot["available_each"]
            for lot in dc_lots
            if lot["expiry_date"] <= as_of_date
        )
        available_each -= expired_available

        staged_each = self.ledger.balance(dc_outbound_staging(dc_id), sku_id)
        inbound_dock_each = self.ledger.balance(dc_inbound_dock(dc_id), sku_id)

        inbound_po_each = self._inbound_po_each(dc_id, sku_id)
        in_transit_in_each = self._in_transit_in_each(dc_id, sku_id)
        backordered_each = self._backordered_each(dc_id, sku_id)
        net_atp_each = (
            available_each + inbound_po_each + in_transit_in_each - backordered_each
        )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": available_each,
            "staged_each": staged_each,
            "inbound_dock_each": inbound_dock_each,
            "net_atp_each": net_atp_each,
        }
