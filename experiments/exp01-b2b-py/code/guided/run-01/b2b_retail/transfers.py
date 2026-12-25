"""Inter-DC stock rebalancing transfers through the `IN_TRANSIT_INTER_DC` bucket."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from b2b_retail.errors import (
    duplicate_id,
    invalid_request,
    invalid_state,
    location_frozen,
    not_found,
)
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.master_data import MasterData
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.regions import require_shared_dc_region
from b2b_retail.uom import convert_to_each, sku_pack

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"

# A transfer can only be completed while its stock is still on the road.
COMPLETABLE_STATUSES: tuple[str, ...] = (TRANSFER_STATUS_IN_TRANSIT,)


@dataclass(frozen=True)
class DcTransferDraft:
    """A shape-validated `initiate_dc_transfer` request, before business rules."""

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    sku_id: str
    quantity: int
    unit: str


@dataclass(frozen=True)
class DcTransfer:
    """An immutable stored inter-DC transfer, its quantity expressed in EACH."""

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


class DcTransferBook:
    """Owns stored inter-DC transfers; one instance per system."""

    def __init__(self) -> None:
        self._transfers: dict[str, DcTransfer] = {}

    def exists(self, transfer_id: str) -> bool:
        return transfer_id in self._transfers

    def add(self, transfer: DcTransfer) -> DcTransfer:
        if transfer.transfer_id in self._transfers:
            raise duplicate_id("transfer", transfer.transfer_id)
        self._transfers[transfer.transfer_id] = transfer
        return transfer

    def replace(self, transfer: DcTransfer) -> DcTransfer:
        """Store the next state of an existing transfer."""
        if transfer.transfer_id not in self._transfers:
            raise not_found("transfer", transfer.transfer_id)
        self._transfers[transfer.transfer_id] = transfer
        return transfer

    def require(self, transfer_id: str) -> DcTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise not_found("transfer", transfer_id)
        return transfer

    def transfers_to(self, dc_id: str, sku_id: str) -> tuple[DcTransfer, ...]:
        """Return every transfer whose destination is `(dc_id, sku_id)`, in order."""
        return tuple(
            transfer
            for transfer in self._transfers.values()
            if transfer.to_dc_id == dc_id and transfer.sku_id == sku_id
        )

    def in_transit_to_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the EACH of the inter-DC transfers still on the road to a location."""
        return sum(
            transfer.quantity_each
            for transfer in self.transfers_to(dc_id, sku_id)
            if transfer.status == TRANSFER_STATUS_IN_TRANSIT
        )


class DcTransferService:
    """Rebalances stock between two distinct DCs via explicit inter-DC transit."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        transfers: DcTransferBook,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._transfers = transfers

    def initiate(self, draft: DcTransferDraft, *, stamp: MovementStamp) -> DcTransfer:
        """Move stock from the source DC into inter-DC transit and store the transfer.

        Every rule is checked before the ledger is touched, so a rejected
        transfer changes nothing.
        """
        if self._transfers.exists(draft.transfer_id):
            raise duplicate_id("transfer", draft.transfer_id)
        from_dc = self._master_data.require_dc(draft.from_dc_id)
        to_dc = self._master_data.require_dc(draft.to_dc_id)
        if from_dc.dc_id == to_dc.dc_id:
            raise invalid_request("from_dc_id and to_dc_id must be distinct.")
        require_shared_dc_region(from_dc, to_dc)
        sku = self._master_data.require_sku(draft.sku_id)
        self._require_unfrozen(from_dc.dc_id, sku.sku_id)
        self._require_unfrozen(to_dc.dc_id, sku.sku_id)
        quantity_each = convert_to_each(sku_pack(sku), draft.quantity, draft.unit)
        self._ledger.record_dc_transfer_dispatch(
            from_dc.dc_id,
            sku.sku_id,
            quantity_each,
            meta=stamp.for_entity(draft.transfer_id),
        )
        return self._transfers.add(
            DcTransfer(
                transfer_id=draft.transfer_id,
                from_dc_id=from_dc.dc_id,
                to_dc_id=to_dc.dc_id,
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                status=TRANSFER_STATUS_IN_TRANSIT,
            )
        )

    def complete(self, transfer_id: str, *, stamp: MovementStamp) -> DcTransfer:
        """Move an in-transit transfer's stock into the destination DC."""
        transfer = self._transfers.require(transfer_id)
        if transfer.status not in COMPLETABLE_STATUSES:
            raise invalid_state(
                "transfer", transfer.transfer_id, transfer.status, COMPLETABLE_STATUSES
            )
        self._require_unfrozen(transfer.to_dc_id, transfer.sku_id)
        self._ledger.record_dc_transfer_arrival(
            transfer.to_dc_id,
            transfer.sku_id,
            transfer.quantity_each,
            meta=stamp.for_entity(transfer.transfer_id),
        )
        return self._transfers.replace(
            replace(transfer, status=TRANSFER_STATUS_COMPLETED)
        )

    def get(self, transfer_id: str) -> DcTransfer:
        """Return the stored transfer for `transfer_id`, or fail when unknown."""
        return self._transfers.require(transfer_id)

    def _require_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject a transfer touching a `(dc_id, sku_id)` frozen after ledger drift."""
        if self._freezes.is_frozen(dc_id, sku_id):
            raise location_frozen(dc_id, sku_id)
