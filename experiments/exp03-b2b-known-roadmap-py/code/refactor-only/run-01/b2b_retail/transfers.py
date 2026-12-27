"""Inter-DC stock transfers routed through an explicit in-transit bucket."""

import copy

from .constants import (
    IN_TRANSIT_INTER_DC,
    TRANSFER_STATUS_COMPLETED,
    TRANSFER_STATUS_IN_TRANSIT,
    dc_available_bucket,
)
from .ledger import require_bucket_stock
from .master_data import convert_to_each
from .reconciliation import require_unfrozen
from .validation import (
    DomainError,
    require_field,
    require_int_field,
    require_lookup,
    require_str_field,
    require_unique,
)


class TransferService:
    """Rebalances stock between two distinct DCs while it is in transit."""

    def __init__(self, master_data, ledger, freezes):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._transfers = {}

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------
    def initiate_dc_transfer(self, request):
        transfer_id = require_str_field(request, "transfer_id")
        from_dc_id = require_str_field(request, "from_dc_id")
        to_dc_id = require_str_field(request, "to_dc_id")
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")

        require_unique(self._transfers, transfer_id, "transfer", "DUPLICATE_TRANSFER")
        self._master.require_dc(from_dc_id)
        self._master.require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise DomainError(
                "INVALID_TRANSFER",
                "from_dc_id and to_dc_id must be distinct dc ids",
            )
        sku = self._master.require_sku(sku_id)
        quantity_each = convert_to_each(sku, quantity, unit)

        require_unfrozen(self._freezes, from_dc_id, sku_id)
        require_unfrozen(self._freezes, to_dc_id, sku_id)

        source_bucket = dc_available_bucket(from_dc_id)
        require_bucket_stock(self._ledger, source_bucket, sku_id, quantity_each)

        self._ledger.record_internal(
            f"TRANSFER:{transfer_id}:INITIATE",
            source_bucket,
            IN_TRANSIT_INTER_DC,
            sku_id,
            quantity_each,
        )

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": TRANSFER_STATUS_IN_TRANSIT,
        }
        self._transfers[transfer_id] = transfer
        return copy.deepcopy(transfer)

    def complete_dc_transfer(self, request):
        transfer_id = require_str_field(request, "transfer_id")
        transfer = self._require_transfer(transfer_id)
        if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"transfer '{transfer_id}' in status '{transfer['status']}' "
                "cannot be completed",
            )
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        require_unfrozen(self._freezes, to_dc_id, sku_id)

        self._ledger.record_internal(
            f"TRANSFER:{transfer_id}:COMPLETE",
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(to_dc_id),
            sku_id,
            transfer["quantity_each"],
        )
        transfer["status"] = TRANSFER_STATUS_COMPLETED
        return copy.deepcopy(transfer)

    def get_transfer(self, request):
        transfer_id = require_str_field(request, "transfer_id")
        return copy.deepcopy(self._require_transfer(transfer_id))

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def in_transit_in_each(self, to_dc_id, sku_id):
        """Each currently in transit towards ``(to_dc_id, sku_id)``."""
        return sum(
            transfer["quantity_each"]
            for transfer in self._transfers.values()
            if transfer["status"] == TRANSFER_STATUS_IN_TRANSIT
            and transfer["to_dc_id"] == to_dc_id
            and transfer["sku_id"] == sku_id
        )

    def _require_transfer(self, transfer_id):
        return require_lookup(self._transfers, transfer_id, "transfer")
