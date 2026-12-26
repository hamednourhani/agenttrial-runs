from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any

from .contract import (
    ERROR_CONFLICT,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .ledger import (
    IN_TRANSIT_INTER_DC,
    MovementRequest,
    StockLedger,
    dc_available_bucket,
)
from .master_data import MasterData
from .reconciliation import FreezeRegistry
from .regions import require_same_region_dcs
from .uom import require_unit
from .validation import require_positive_int, require_text

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class DcTransfer:
    """One inter-DC stock rebalancing transfer."""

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


class TransferService:
    """Inter-DC rebalancing transfers routed through `IN_TRANSIT_INTER_DC`."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._transfers: dict[str, DcTransfer] = {}

    def initiate_transfer(
        self,
        *,
        transfer_id: str,
        from_dc_id: str,
        to_dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
    ) -> dict[str, Any]:
        if transfer_id in self._transfers:
            raise DomainError(
                ERROR_CONFLICT, f"Transfer '{transfer_id}' already exists."
            )
        from_dc = self._master.require_dc(from_dc_id)
        to_dc = self._master.require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise DomainError(
                ERROR_VALIDATION,
                f"Transfer must move stock between distinct DCs, got '{from_dc_id}' twice.",
            )
        require_same_region_dcs(from_dc, to_dc)
        sku = self._master.require_sku(sku_id)
        quantity_each = sku.to_each(quantity, unit)
        self._freezes.require_unfrozen(from_dc_id, (sku.sku_id,))
        self._freezes.require_unfrozen(to_dc_id, (sku.sku_id,))

        # record() checks source availability before touching any state, so a
        # rejected transfer leaves no ledger or transfer state behind.
        self._ledger.record(
            MovementRequest(
                movement_id=f"TRANSFER:{transfer_id}:OUT",
                from_bucket=dc_available_bucket(from_dc_id),
                to_bucket=IN_TRANSIT_INTER_DC,
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                cause_id=transfer_id,
            )
        )
        transfer = DcTransfer(
            transfer_id=transfer_id,
            from_dc_id=from_dc_id,
            to_dc_id=to_dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            status=TRANSFER_STATUS_IN_TRANSIT,
        )
        self._transfers[transfer_id] = transfer
        return transfer.to_dict()

    def complete_transfer(self, *, transfer_id: str) -> dict[str, Any]:
        transfer = self.require_transfer(transfer_id)
        if transfer.status != TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Transfer '{transfer_id}' is '{transfer.status}', cannot complete.",
            )
        self._freezes.require_unfrozen(transfer.to_dc_id, (transfer.sku_id,))
        self._ledger.record(
            MovementRequest(
                movement_id=f"TRANSFER:{transfer_id}:IN",
                from_bucket=IN_TRANSIT_INTER_DC,
                to_bucket=dc_available_bucket(transfer.to_dc_id),
                sku_id=transfer.sku_id,
                quantity_each=transfer.quantity_each,
                cause_id=transfer.transfer_id,
            )
        )
        completed = replace(transfer, status=TRANSFER_STATUS_COMPLETED)
        self._transfers[transfer_id] = completed
        return completed.to_dict()

    def require_transfer(self, transfer_id: str) -> DcTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Transfer '{transfer_id}' does not exist."
            )
        return transfer

    def in_transit_in_each(self, dc_id: str, sku_id: str) -> int:
        """Quantity of inter-DC transfers still inbound to `dc_id` for `sku_id`."""
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.status == TRANSFER_STATUS_IN_TRANSIT
            and transfer.to_dc_id == dc_id
            and transfer.sku_id == sku_id
        )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every inter-DC transfer."""
        return copy.deepcopy({"transfers": self._transfers})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the transfer registry with a fresh deep copy of `snapshot`."""
        self._transfers = copy.deepcopy(snapshot["transfers"])


# --- operation handlers ---------------------------------------------------


def _initiate_dc_transfer(service: TransferService, request: Request) -> dict[str, Any]:
    return service.initiate_transfer(
        transfer_id=require_text(request.get("transfer_id"), "transfer_id"),
        from_dc_id=require_text(request.get("from_dc_id"), "from_dc_id"),
        to_dc_id=require_text(request.get("to_dc_id"), "to_dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
    )


def _complete_dc_transfer(service: TransferService, request: Request) -> dict[str, Any]:
    return service.complete_transfer(
        transfer_id=require_text(request.get("transfer_id"), "transfer_id"),
    )


def _get_transfer(service: TransferService, request: Request) -> dict[str, Any]:
    return service.require_transfer(
        require_text(request.get("transfer_id"), "transfer_id"),
    ).to_dict()


def handlers(service: TransferService) -> dict[str, Handler]:
    return {
        "initiate_dc_transfer": lambda request: _initiate_dc_transfer(service, request),
        "complete_dc_transfer": lambda request: _complete_dc_transfer(service, request),
        "get_transfer": lambda request: _get_transfer(service, request),
    }
