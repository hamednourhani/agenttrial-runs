"""Two-phase inter-region stock transfers routed through a regional transit bucket.

Stock moving between DCs of different regions travels in two steps:
``initiate_region_transfer`` parks the EACH quantity in
``IN_TRANSIT_REGION:<from_dc_id>:<to_dc_id>`` and ``complete_region_transfer``
lands the same quantity in the destination DC's ``AVAILABLE`` bucket. Only DCs
of *different* regions may take part (same-region moves stay on
``initiate_dc_transfer``), and neither the source nor the destination
``(dc_id, sku_id)`` pair may be frozen.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Collection

from .business_clock import BusinessClock
from .errors import DomainError
from .ledger import (
    StockLedger,
    dc_available_bucket,
    region_in_transit_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef
from .reconciliation import FreezeBook
from .uom import UOM_UNITS, convert_to_each
from .validation import (
    optional_iso_date,
    require_choice,
    require_int,
    require_non_empty_str,
)

REGION_TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
REGION_TRANSFER_STATUS_COMPLETED = "COMPLETED"


def region_transfer_dispatch_movement_id(transfer_id: str) -> str:
    """Return the deterministic movement id of a region transfer's dispatch leg."""
    return f"REGION_TRANSFER:{transfer_id}:DISPATCH"


def region_transfer_receipt_movement_id(transfer_id: str) -> str:
    """Return the deterministic movement id of a region transfer's receipt leg."""
    return f"REGION_TRANSFER:{transfer_id}:RECEIPT"


@dataclass(frozen=True)
class RegionTransfer:
    """An immutable inter-region stock transfer, quantity denominated in EACH.

    ``from_region`` and ``to_region`` are the regions of the two DCs (always
    distinct), reported with every transfer state.
    """

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    from_region: str
    to_region: str
    sku_id: str
    quantity_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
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

    def with_status(self, status: str) -> RegionTransfer:
        """Return a copy of this transfer carrying ``status``."""
        return replace(self, status=status)


@dataclass(frozen=True)
class RegionTransferDraft:
    """Validated ``initiate_region_transfer`` fields, still in the request unit.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    sku_id: str
    quantity: int
    unit: str
    occurred_at: str | None = None


class RegionTransferBook:
    """Per-instance registry of region transfers, keyed by ``transfer_id``."""

    def __init__(self) -> None:
        self._transfers: dict[str, RegionTransfer] = {}

    def has(self, transfer_id: str) -> bool:
        return transfer_id in self._transfers

    def add(self, transfer: RegionTransfer) -> RegionTransfer:
        if transfer.transfer_id in self._transfers:
            raise DomainError(
                "CONFLICT",
                f"Region transfer '{transfer.transfer_id}' already exists.",
            )
        self._transfers[transfer.transfer_id] = transfer
        return transfer

    def replace(self, transfer: RegionTransfer) -> None:
        """Store ``transfer`` in place of the existing version with the same id."""
        if transfer.transfer_id not in self._transfers:
            raise DomainError(
                "NOT_FOUND",
                f"Unknown region transfer: '{transfer.transfer_id}'.",
            )
        self._transfers[transfer.transfer_id] = transfer

    def get(self, transfer_id: str) -> RegionTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(
                "NOT_FOUND", f"Unknown region transfer: '{transfer_id}'."
            )
        return transfer

    def active_transfers(self) -> tuple[RegionTransfer, ...]:
        """Return every region transfer still ``IN_TRANSIT``, in registration order."""
        return tuple(
            transfer
            for transfer in self._transfers.values()
            if transfer.status == REGION_TRANSFER_STATUS_IN_TRANSIT
        )

    def in_transit_outbound_each(
        self, dc_ids: Collection[str], sku_id: str
    ) -> int:
        """Sum the EACH travelling out of ``dc_ids`` for ``sku_id`` right now."""
        sources = set(dc_ids)
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.status == REGION_TRANSFER_STATUS_IN_TRANSIT
            and transfer.sku_id == sku_id
            and transfer.from_dc_id in sources
        )

    def in_transit_inbound_each(
        self, dc_ids: Collection[str], sku_id: str
    ) -> int:
        """Sum the EACH travelling into ``dc_ids`` for ``sku_id`` right now."""
        targets = set(dc_ids)
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.status == REGION_TRANSFER_STATUS_IN_TRANSIT
            and transfer.sku_id == sku_id
            and transfer.to_dc_id in targets
        )


def parse_region_transfer(request: dict[str, Any]) -> RegionTransferDraft:
    """Validate the field shapes of an ``initiate_region_transfer`` request."""
    return RegionTransferDraft(
        transfer_id=require_non_empty_str(request, "transfer_id"),
        from_dc_id=require_non_empty_str(request, "from_dc_id"),
        to_dc_id=require_non_empty_str(request, "to_dc_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class RegionTransferService:
    """Initiates and completes the two phases of an inter-region transfer."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        freezes: FreezeBook,
        transfers: RegionTransferBook,
        clock: BusinessClock,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._freezes = freezes
        self._transfers = transfers
        self._clock = clock

    def initiate(self, draft: RegionTransferDraft) -> RegionTransfer:
        """Park a source DC's stock in the regional transit bucket of a pair."""
        if self._transfers.has(draft.transfer_id):
            raise DomainError(
                "CONFLICT",
                f"Region transfer '{draft.transfer_id}' already exists.",
            )
        from_dc = self._catalog.get_dc(draft.from_dc_id)
        to_dc = self._catalog.get_dc(draft.to_dc_id)
        if from_dc.region == to_dc.region:
            raise DomainError(
                "INVALID_STATE",
                f"DCs '{from_dc.dc_id}' and '{to_dc.dc_id}' are both in "
                f"region '{from_dc.region}'; a region transfer needs two "
                "different regions.",
            )
        sku = self._catalog.get_sku(draft.sku_id)
        quantity_each = convert_to_each(sku, draft.quantity, draft.unit)
        self._freezes.assert_not_frozen(from_dc.dc_id, sku.sku_id)
        self._freezes.assert_not_frozen(to_dc.dc_id, sku.sku_id)
        self._ledger.record(
            movement_id=region_transfer_dispatch_movement_id(draft.transfer_id),
            from_bucket=dc_available_bucket(from_dc.dc_id),
            to_bucket=region_in_transit_bucket(from_dc.dc_id, to_dc.dc_id),
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            occurred_at=self._clock.date_or_clock(draft.occurred_at),
            cause_ref=CauseRef(
                op="initiate_region_transfer", id=draft.transfer_id
            ),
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

    def complete(
        self, transfer_id: str, *, occurred_at: str | None = None
    ) -> RegionTransfer:
        """Land an in-transit region transfer in the destination DC's ``AVAILABLE``."""
        transfer = self._transfers.get(transfer_id)
        if transfer.status != REGION_TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                "INVALID_STATE",
                f"Region transfer '{transfer_id}' cannot be completed "
                f"from status '{transfer.status}'.",
            )
        self._freezes.assert_not_frozen(transfer.to_dc_id, transfer.sku_id)
        self._ledger.record(
            movement_id=region_transfer_receipt_movement_id(transfer.transfer_id),
            from_bucket=region_in_transit_bucket(
                transfer.from_dc_id, transfer.to_dc_id
            ),
            to_bucket=dc_available_bucket(transfer.to_dc_id),
            sku_id=transfer.sku_id,
            quantity_each=transfer.quantity_each,
            occurred_at=self._clock.date_or_clock(occurred_at),
            cause_ref=CauseRef(
                op="complete_region_transfer", id=transfer.transfer_id
            ),
        )
        completed = transfer.with_status(REGION_TRANSFER_STATUS_COMPLETED)
        self._transfers.replace(completed)
        return completed
