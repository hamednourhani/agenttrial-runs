"""Inter-DC stock rebalancing transfers through an explicit in-transit bucket."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .contract import DomainError
from .ledger import IN_TRANSIT_INTER_DC, StockLedger, dc_available_bucket
from .master_data import UNITS, MasterData
from .reconciliation import FreezeRegistry
from .validation import require_enum, require_non_empty_text, require_positive_int

STATUS_IN_TRANSIT = "IN_TRANSIT"
STATUS_COMPLETED = "COMPLETED"

DUPLICATE_ENTITY = "DUPLICATE_ENTITY"
NOT_FOUND = "NOT_FOUND"
INVALID_STATE = "INVALID_STATE"
INVALID_ARGUMENT = "INVALID_ARGUMENT"


@dataclass(frozen=True)
class DcTransfer:
    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    sku_id: str
    quantity_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "from_dc_id": self.from_dc_id,
            "to_dc_id": self.to_dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "status": self.status,
        }


class InterDcTransferService:
    """Owns inter-DC transfer records and the ledger movements behind them."""

    def __init__(self, master: MasterData, ledger: StockLedger, freezes: FreezeRegistry) -> None:
        self._master = master
        self._ledger = ledger
        self._freezes = freezes
        self._transfers: dict[str, DcTransfer] = {}

    def initiate_dc_transfer(self, request: dict[str, Any]) -> dict[str, Any]:
        transfer_id = require_non_empty_text(request, "transfer_id")
        if transfer_id in self._transfers:
            raise DomainError(DUPLICATE_ENTITY, f"Transfer '{transfer_id}' already exists.")

        from_dc_id = require_non_empty_text(request, "from_dc_id")
        self._master.require_dc(from_dc_id)
        to_dc_id = require_non_empty_text(request, "to_dc_id")
        self._master.require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise DomainError(
                INVALID_ARGUMENT, "'from_dc_id' and 'to_dc_id' must be distinct DCs."
            )

        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        quantity_each = self._master.to_each(sku_id, quantity, unit)

        self._freezes.require_unfrozen(from_dc_id, (sku_id,))
        self._freezes.require_unfrozen(to_dc_id, (sku_id,))

        source_bucket = dc_available_bucket(from_dc_id)
        self._ledger.require_available(source_bucket, sku_id, quantity_each)
        self._ledger.post(
            f"TRANSFER:{transfer_id}:INITIATE",
            source_bucket,
            IN_TRANSIT_INTER_DC,
            sku_id,
            quantity_each,
        )
        transfer = DcTransfer(
            transfer_id=transfer_id,
            from_dc_id=from_dc_id,
            to_dc_id=to_dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            status=STATUS_IN_TRANSIT,
        )
        self._transfers[transfer_id] = transfer
        return transfer.to_dict()

    def complete_dc_transfer(self, request: dict[str, Any]) -> dict[str, Any]:
        transfer_id = require_non_empty_text(request, "transfer_id")
        transfer = self._require_transfer(transfer_id)
        if transfer.status != STATUS_IN_TRANSIT:
            raise DomainError(
                INVALID_STATE,
                f"Transfer '{transfer_id}' is in status '{transfer.status}', expected "
                f"'{STATUS_IN_TRANSIT}'.",
            )
        self._freezes.require_unfrozen(transfer.to_dc_id, (transfer.sku_id,))
        self._ledger.post(
            f"TRANSFER:{transfer_id}:COMPLETE",
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(transfer.to_dc_id),
            transfer.sku_id,
            transfer.quantity_each,
        )
        completed = replace(transfer, status=STATUS_COMPLETED)
        self._transfers[transfer_id] = completed
        return completed.to_dict()

    def get_transfer(self, request: dict[str, Any]) -> dict[str, Any]:
        transfer_id = require_non_empty_text(request, "transfer_id")
        return self._require_transfer(transfer_id).to_dict()

    def in_transit_in_each(self, dc_id: str, sku_id: str) -> int:
        """EACH inbound to `dc_id` on transfers still in transit."""
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.to_dc_id == dc_id
            and transfer.sku_id == sku_id
            and transfer.status == STATUS_IN_TRANSIT
        )

    def _require_transfer(self, transfer_id: str) -> DcTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(NOT_FOUND, f"Unknown transfer: '{transfer_id}'.")
        return transfer
