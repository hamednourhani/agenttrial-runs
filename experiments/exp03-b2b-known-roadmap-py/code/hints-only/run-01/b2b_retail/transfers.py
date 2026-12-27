"""Inter-DC stock rebalancing transfers.

Stock moves out of the source DC's AVAILABLE bucket into the shared
``IN_TRANSIT_INTER_DC`` bucket on initiation, and from there into the
destination DC's AVAILABLE bucket on completion.
"""

from copy import deepcopy

from .constants import IN_TRANSIT_INTER_DC, dc_available_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    NOT_FOUND,
    VALIDATION_ERROR,
)
from .master_data import units_to_each
from .validation import require_non_empty_str, require_strict_int, require_unit


class TransferEngine:
    """Inter-DC transfer registry and lifecycle (one instance per system)."""

    def __init__(self, master, ledger, freeze_registry):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry
        self._transfers = {}

    # -------------------------------------------------------------- helpers
    def require_transfer(self, transfer_id):
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise ApiError(NOT_FOUND, "unknown transfer: {}".format(transfer_id))
        return transfer

    def transfer_exists(self, transfer_id):
        return transfer_id in self._transfers

    def all_transfers(self):
        """Read-only view of every registered inter-DC transfer."""
        return list(self._transfers.values())

    # ----------------------------------------------------------- operations
    def initiate_dc_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        from_dc_id = require_non_empty_str(request, "from_dc_id")
        to_dc_id = require_non_empty_str(request, "to_dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")

        self._master.require_dc(from_dc_id)
        self._master.require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise ApiError(
                VALIDATION_ERROR,
                "from_dc_id and to_dc_id must be distinct (got {})".format(from_dc_id),
            )
        sku = self._master.require_sku(sku_id)
        if self.transfer_exists(transfer_id):
            raise ApiError(DUPLICATE_ID, "transfer already exists: {}".format(transfer_id))

        if self._freeze.is_frozen(from_dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(from_dc_id, sku_id),
            )
        if self._freeze.is_frozen(to_dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(to_dc_id, sku_id),
            )

        quantity_each = units_to_each(sku, quantity, unit)
        source_bucket = dc_available_bucket(from_dc_id)
        available = self._ledger.balance(source_bucket, sku_id)
        if available < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient available stock for sku {} in dc {} (have {}, need {})".format(
                    sku_id, from_dc_id, available, quantity_each
                ),
            )

        self._ledger.record(
            "XFER-INIT:{}".format(transfer_id),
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
            "status": "IN_TRANSIT",
        }
        self._transfers[transfer_id] = transfer
        return deepcopy(transfer)

    def complete_dc_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        transfer = self.require_transfer(transfer_id)
        if transfer["status"] != "IN_TRANSIT":
            raise ApiError(
                INVALID_STATE,
                "transfer {} cannot be completed in status {}".format(
                    transfer_id, transfer["status"]
                ),
            )
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if self._freeze.is_frozen(to_dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(to_dc_id, sku_id),
            )

        self._ledger.record(
            "XFER-COMPLETE:{}".format(transfer_id),
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(to_dc_id),
            sku_id,
            transfer["quantity_each"],
        )
        transfer["status"] = "COMPLETED"
        return deepcopy(transfer)

    def get_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        return deepcopy(self.require_transfer(transfer_id))
