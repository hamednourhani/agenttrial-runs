"""Inter-DC stock rebalancing transfers using a dedicated transit bucket."""

from .errors import DomainError
from .ledger import dc_available
from .validation import require_positive_int, require_str, require_unit

IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
TRANSFER_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_COMPLETED = "COMPLETED"


def _copy_transfer(transfer):
    return {
        "transfer_id": transfer["transfer_id"],
        "from_dc_id": transfer["from_dc_id"],
        "to_dc_id": transfer["to_dc_id"],
        "sku_id": transfer["sku_id"],
        "quantity_each": transfer["quantity_each"],
        "status": transfer["status"],
    }


class TransferService:
    """Moves stock between two distinct regional DCs through IN_TRANSIT_INTER_DC."""

    def __init__(self, master, ledger, reconciliation):
        self.master = master
        self.ledger = ledger
        self.reconciliation = reconciliation
        self.transfers = {}

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _get_transfer_record(self, transfer_id):
        transfer = self.transfers.get(transfer_id)
        if transfer is None:
            raise DomainError("NOT_FOUND", f"unknown transfer_id: {transfer_id}")
        return transfer

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def initiate_dc_transfer(self, request):
        transfer_id = require_str(request, "transfer_id")
        from_dc_id = require_str(request, "from_dc_id")
        to_dc_id = require_str(request, "to_dc_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)

        if transfer_id in self.transfers:
            raise DomainError(
                "DUPLICATE", f"transfer_id already exists: {transfer_id}"
            )
        self.master.get_dc(from_dc_id)
        self.master.get_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise DomainError(
                "VALIDATION_ERROR",
                "from_dc_id and to_dc_id must be distinct",
            )
        sku = self.master.get_sku(sku_id)
        quantity_each = self.master.to_each(sku, quantity, unit)

        if self.reconciliation.is_frozen(from_dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN",
                f"sku {sku_id} is frozen at {from_dc_id}",
            )
        if self.reconciliation.is_frozen(to_dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN",
                f"sku {sku_id} is frozen at {to_dc_id}",
            )

        source_bucket = dc_available(from_dc_id)
        if self.ledger.balance(source_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {source_bucket} for {sku_id}",
            )

        movement_id = self.ledger.next_movement_id(f"TRANSFER:{transfer_id}")
        self.ledger.apply(
            movement_id,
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
            "status": TRANSFER_IN_TRANSIT,
        }
        self.transfers[transfer_id] = transfer
        return _copy_transfer(transfer)

    def complete_dc_transfer(self, request):
        transfer_id = require_str(request, "transfer_id")
        transfer = self._get_transfer_record(transfer_id)
        if transfer["status"] != TRANSFER_IN_TRANSIT:
            raise DomainError(
                "INVALID_STATE",
                f"transfer {transfer_id} cannot be completed from status "
                f"{transfer['status']}",
            )

        sku_id = transfer["sku_id"]
        to_dc_id = transfer["to_dc_id"]
        quantity_each = transfer["quantity_each"]

        if self.reconciliation.is_frozen(to_dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN",
                f"sku {sku_id} is frozen at {to_dc_id}",
            )

        if self.ledger.balance(IN_TRANSIT_INTER_DC, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {IN_TRANSIT_INTER_DC} for {sku_id}",
            )

        movement_id = self.ledger.next_movement_id(f"TRANSFER:{transfer_id}")
        self.ledger.apply(
            movement_id,
            IN_TRANSIT_INTER_DC,
            dc_available(to_dc_id),
            sku_id,
            quantity_each,
        )
        transfer["status"] = TRANSFER_COMPLETED
        return _copy_transfer(transfer)

    def get_transfer(self, request):
        transfer_id = require_str(request, "transfer_id")
        return _copy_transfer(self._get_transfer_record(transfer_id))
