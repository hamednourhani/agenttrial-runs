"""Cross-echelon Available-to-Promise (ATP) query.

Read-only synthesis of every availability signal for a ``(dc_id, sku_id)``
pair: materialized ledger balances, open supplier POs, inbound inter-DC
transfers, backordered store POs and lot-level expiry.  The query never
mutates state.
"""

from .constants import (
    IN_TRANSIT,
    OPEN_SUPPLIER_PO_STATUSES,
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .clock import resolve_as_of_date
from .validation import require_non_empty_str


class AtpQuery:
    """Consistent availability read model (one instance per system)."""

    def __init__(
        self, master, ledger, inbound, transfers, replenishment, lot_registry, clock
    ):
        self._master = master
        self._ledger = ledger
        self._inbound = inbound
        self._transfers = transfers
        self._replenishment = replenishment
        self._lots = lot_registry
        self._clock = clock

    # -------------------------------------------------------------- helpers
    def _inbound_po_each(self, dc_id, sku_id):
        total = 0
        for spo in self._inbound.all_supplier_pos():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in OPEN_SUPPLIER_PO_STATUSES:
                continue
            total += spo["ordered_each"] - spo["received_each"]
        return total

    def _in_transit_in_each(self, dc_id, sku_id):
        total = 0
        for transfer in self._transfers.all_transfers():
            if (
                transfer["to_dc_id"] == dc_id
                and transfer["sku_id"] == sku_id
                and transfer["status"] == IN_TRANSIT
            ):
                total += transfer["quantity_each"]
        return total

    def _backordered_each(self, dc_id, sku_id):
        total = 0
        for po in self._replenishment.all_pos():
            if po.get("dc_id") != dc_id or po.get("status") != "BACKORDERED":
                continue
            for line in po.get("lines", []):
                if line.get("sku_id") == sku_id:
                    total += line.get("quantity_each", 0)
        return total

    # ----------------------------------------------------------- operations
    def _non_expired_available_each(self, dc_id, sku_id, as_of_date):
        """AVAILABLE balance net of lots expiring on/before ``as_of_date``."""
        available_each = self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        if as_of_date is not None:
            expired_available = sum(
                lot["available_each"]
                for lot in self._lots.lots_for(dc_id, sku_id)
                if lot["expiry_date"] <= as_of_date
            )
            available_each -= expired_available
        return available_each

    def get_atp(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self._clock, required=False)

        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        reserved_bucket = dc_reserved_bucket(dc_id)
        reserved_each = self._ledger.balance(reserved_bucket, sku_id)
        lots_at_pair = self._lots.lots_for(dc_id, sku_id)
        available_each = self._non_expired_available_each(dc_id, sku_id, as_of_date)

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
            for lot in lots_at_pair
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
        """Cross-dock aware ATP: staged / dock stock reported separately."""
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self._clock)

        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        available_each = self._non_expired_available_each(dc_id, sku_id, as_of_date)
        staged_each = self._ledger.balance(
            dc_outbound_staging_bucket(dc_id), sku_id
        )
        inbound_dock_each = self._ledger.balance(
            dc_inbound_dock_bucket(dc_id), sku_id
        )
        inbound_po_each = self._inbound_po_each(dc_id, sku_id)
        in_transit_in_each = self._in_transit_in_each(dc_id, sku_id)
        backordered_each = self._backordered_each(dc_id, sku_id)
        # Staged stock is deliberately excluded from net ATP.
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
