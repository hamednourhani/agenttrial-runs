"""Inter-region stock transfers through the `IN_TRANSIT_REGION:<from>:<to>` bucket."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable

from b2b_retail.errors import (
    duplicate_id,
    invalid_state,
    location_frozen,
    not_found,
)
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.master_data import MasterData
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.regions import require_distinct_dc_regions
from b2b_retail.uom import convert_to_each, sku_pack

REGION_TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
REGION_TRANSFER_STATUS_COMPLETED = "COMPLETED"

# A region transfer can only be completed while its stock is still on the road.
REGION_TRANSFER_COMPLETABLE_STATUSES: tuple[str, ...] = (
    REGION_TRANSFER_STATUS_IN_TRANSIT,
)


@dataclass(frozen=True)
class RegionTransferDraft:
    """A shape-validated `initiate_region_transfer` request, before business rules."""

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    sku_id: str
    quantity: int
    unit: str


@dataclass(frozen=True)
class RegionTransfer:
    """An immutable stored inter-region transfer, its quantity expressed in EACH."""

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    from_region: str
    to_region: str
    sku_id: str
    quantity_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "from_dc_id": self.from_dc_id,
            "to_dc_id": self.to_dc_id,
            "from_region": self.from_region,
            "to_region": self.to_region,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "status": self.status,
        }


class RegionTransferBook:
    """Owns stored inter-region transfers; one instance per system."""

    def __init__(self) -> None:
        self._transfers: dict[str, RegionTransfer] = {}

    def exists(self, transfer_id: str) -> bool:
        return transfer_id in self._transfers

    def add(self, transfer: RegionTransfer) -> RegionTransfer:
        if transfer.transfer_id in self._transfers:
            raise duplicate_id("transfer", transfer.transfer_id)
        self._transfers[transfer.transfer_id] = transfer
        return transfer

    def replace(self, transfer: RegionTransfer) -> RegionTransfer:
        """Store the next state of an existing transfer."""
        if transfer.transfer_id not in self._transfers:
            raise not_found("transfer", transfer.transfer_id)
        self._transfers[transfer.transfer_id] = transfer
        return transfer

    def require(self, transfer_id: str) -> RegionTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise not_found("transfer", transfer_id)
        return transfer

    def in_transit_out_of(self, region: str, sku_id: str) -> tuple[RegionTransfer, ...]:
        """Return every in-transit transfer of `sku_id` leaving `region`, in order."""
        return self._in_transit_matching(
            region, sku_id, lambda transfer: transfer.from_region
        )

    def in_transit_into(self, region: str, sku_id: str) -> tuple[RegionTransfer, ...]:
        """Return every in-transit transfer of `sku_id` arriving in `region`, in order."""
        return self._in_transit_matching(
            region, sku_id, lambda transfer: transfer.to_region
        )

    def in_transit_out_of_each(self, region: str, sku_id: str | None = None) -> int:
        """Sum the EACH leaving `region` on the road, for one SKU or every SKU."""
        return self._in_transit_each_touching(
            region, sku_id, lambda transfer: transfer.from_region
        )

    def in_transit_into_each(self, region: str, sku_id: str | None = None) -> int:
        """Sum the EACH arriving in `region` on the road, for one SKU or every SKU."""
        return self._in_transit_each_touching(
            region, sku_id, lambda transfer: transfer.to_region
        )

    def in_transit_to_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the EACH of the region transfers still on the road to a DC."""
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if _in_transit(transfer)
            and transfer.sku_id == sku_id
            and transfer.to_dc_id == dc_id
        )

    def _in_transit_matching(
        self,
        region: str,
        sku_id: str,
        region_of: Callable[[RegionTransfer], str],
    ) -> tuple[RegionTransfer, ...]:
        """Select the still-moving transfers of one SKU touching `region`."""
        return tuple(
            transfer
            for transfer in self._transfers.values()
            if _in_transit(transfer)
            and transfer.sku_id == sku_id
            and region_of(transfer) == region
        )

    def _in_transit_each_touching(
        self,
        region: str,
        sku_id: str | None,
        region_of: Callable[[RegionTransfer], str],
    ) -> int:
        """Total the still-moving transfers touching `region`, optionally per SKU."""
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if _in_transit(transfer)
            and region_of(transfer) == region
            and (sku_id is None or transfer.sku_id == sku_id)
        )


def _in_transit(transfer: RegionTransfer) -> bool:
    """Report whether a transfer's stock still sits in its transit bucket.

    Only an `IN_TRANSIT` transfer still holds stock in the region transit
    bucket, so a completed transfer contributes to no total.
    """
    return transfer.status == REGION_TRANSFER_STATUS_IN_TRANSIT


class RegionTransferService:
    """Moves stock between DCs of two different regions, in two phases."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        transfers: RegionTransferBook,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._transfers = transfers

    def initiate(
        self, draft: RegionTransferDraft, *, stamp: MovementStamp
    ) -> RegionTransfer:
        """Move stock from the source DC into inter-region transit.

        Every rule (duplicate id, both registered DCs in different regions, the
        registered SKU and both frozen locations) is checked before the ledger is
        touched, so a rejected transfer changes nothing.
        """
        if self._transfers.exists(draft.transfer_id):
            raise duplicate_id("transfer", draft.transfer_id)
        from_dc = self._master_data.require_dc(draft.from_dc_id)
        to_dc = self._master_data.require_dc(draft.to_dc_id)
        require_distinct_dc_regions(from_dc, to_dc)
        sku = self._master_data.require_sku(draft.sku_id)
        self._require_unfrozen(from_dc.dc_id, sku.sku_id)
        self._require_unfrozen(to_dc.dc_id, sku.sku_id)
        quantity_each = convert_to_each(sku_pack(sku), draft.quantity, draft.unit)
        self._ledger.record_region_transfer_dispatch(
            from_dc.dc_id,
            to_dc.dc_id,
            sku.sku_id,
            quantity_each,
            meta=stamp.for_entity(draft.transfer_id),
        )
        return self._transfers.add(
            RegionTransfer(
                transfer_id=draft.transfer_id,
                from_dc_id=from_dc.dc_id,
                to_dc_id=to_dc.dc_id,
                from_region=from_dc.region,
                to_region=to_dc.region,
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                status=REGION_TRANSFER_STATUS_IN_TRANSIT,
            )
        )

    def complete(self, transfer_id: str, *, stamp: MovementStamp) -> RegionTransfer:
        """Move an in-transit region transfer's stock into the destination DC."""
        transfer = self._transfers.require(transfer_id)
        if transfer.status not in REGION_TRANSFER_COMPLETABLE_STATUSES:
            raise invalid_state(
                "transfer",
                transfer.transfer_id,
                transfer.status,
                REGION_TRANSFER_COMPLETABLE_STATUSES,
            )
        self._require_unfrozen(transfer.to_dc_id, transfer.sku_id)
        self._ledger.record_region_transfer_arrival(
            transfer.from_dc_id,
            transfer.to_dc_id,
            transfer.sku_id,
            transfer.quantity_each,
            meta=stamp.for_entity(transfer.transfer_id),
        )
        return self._transfers.replace(
            replace(transfer, status=REGION_TRANSFER_STATUS_COMPLETED)
        )

    def _require_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject a transfer touching a `(dc_id, sku_id)` frozen after ledger drift."""
        if self._freezes.is_frozen(dc_id, sku_id):
            raise location_frozen(dc_id, sku_id)
