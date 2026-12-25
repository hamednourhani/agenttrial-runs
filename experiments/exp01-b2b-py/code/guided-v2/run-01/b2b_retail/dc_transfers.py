"""Inter-DC stock transfers routed through an explicit in-transit bucket.

Initiating a transfer takes EACH stock out of the source DC's ``AVAILABLE``
bucket and parks it in ``IN_TRANSIT_INTER_DC``; completing it moves the same
quantity into the destination DC's ``AVAILABLE`` bucket. Only non-frozen
``(dc_id, sku_id)`` pairs may take part on either side, and both DCs must
belong to the same region (moves between regions go through
``region_transfers``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .business_clock import BusinessClock
from .errors import DomainError
from .ledger import (
    IN_TRANSIT_INTER_DC_BUCKET,
    StockLedger,
    dc_available_bucket,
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

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"


def transfer_dispatch_movement_id(transfer_id: str) -> str:
    """Return the deterministic ledger movement id of a transfer's dispatch leg."""
    return f"TRANSFER:{transfer_id}:DISPATCH"


def transfer_receipt_movement_id(transfer_id: str) -> str:
    """Return the deterministic ledger movement id of a transfer's receipt leg."""
    return f"TRANSFER:{transfer_id}:RECEIPT"


@dataclass(frozen=True)
class DcTransfer:
    """An immutable inter-DC stock transfer, quantity denominated in EACH."""

    transfer_id: str
    from_dc_id: str
    to_dc_id: str
    sku_id: str
    quantity_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "from_dc_id": self.from_dc_id,
            "to_dc_id": self.to_dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "status": self.status,
        }

    def with_status(self, status: str) -> DcTransfer:
        """Return a copy of this transfer carrying ``status``."""
        return replace(self, status=status)


@dataclass(frozen=True)
class DcTransferDraft:
    """Validated ``initiate_dc_transfer`` fields, still in the request unit.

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


class DcTransferBook:
    """Per-instance registry of transfers, keyed by ``transfer_id``."""

    def __init__(self) -> None:
        self._transfers: dict[str, DcTransfer] = {}

    def has(self, transfer_id: str) -> bool:
        return transfer_id in self._transfers

    def add(self, transfer: DcTransfer) -> None:
        if transfer.transfer_id in self._transfers:
            raise DomainError(
                "CONFLICT",
                f"Transfer '{transfer.transfer_id}' already exists.",
            )
        self._transfers[transfer.transfer_id] = transfer

    def replace(self, transfer: DcTransfer) -> None:
        """Store ``transfer`` in place of the existing version with the same id."""
        if transfer.transfer_id not in self._transfers:
            raise DomainError(
                "NOT_FOUND", f"Unknown transfer: '{transfer.transfer_id}'."
            )
        self._transfers[transfer.transfer_id] = transfer

    def get(self, transfer_id: str) -> DcTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError("NOT_FOUND", f"Unknown transfer: '{transfer_id}'.")
        return transfer

    def in_transit_to(self, dc_id: str, sku_id: str) -> tuple[DcTransfer, ...]:
        """Return transfers of ``sku_id`` currently in transit towards ``dc_id``."""
        return tuple(
            transfer
            for transfer in self._transfers.values()
            if transfer.to_dc_id == dc_id
            and transfer.sku_id == sku_id
            and transfer.status == TRANSFER_STATUS_IN_TRANSIT
        )


def parse_dc_transfer(request: dict[str, Any]) -> DcTransferDraft:
    """Validate the field shapes of an ``initiate_dc_transfer`` request."""
    return DcTransferDraft(
        transfer_id=require_non_empty_str(request, "transfer_id"),
        from_dc_id=require_non_empty_str(request, "from_dc_id"),
        to_dc_id=require_non_empty_str(request, "to_dc_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class DcTransferService:
    """Initiates, completes and reads inter-DC stock transfers."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        freezes: FreezeBook,
        transfers: DcTransferBook,
        clock: BusinessClock,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._freezes = freezes
        self._transfers = transfers
        self._clock = clock

    def initiate(self, draft: DcTransferDraft) -> DcTransfer:
        """Park stock of the source DC in ``IN_TRANSIT_INTER_DC``."""
        if self._transfers.has(draft.transfer_id):
            raise DomainError(
                "CONFLICT",
                f"Transfer '{draft.transfer_id}' already exists.",
            )
        from_dc = self._catalog.get_dc(draft.from_dc_id)
        to_dc = self._catalog.get_dc(draft.to_dc_id)
        if from_dc.dc_id == to_dc.dc_id:
            raise DomainError(
                "VALIDATION",
                "'from_dc_id' and 'to_dc_id' must be distinct DCs.",
            )
        if from_dc.region != to_dc.region:
            raise DomainError(
                "INVALID_STATE",
                f"DCs '{from_dc.dc_id}' (region '{from_dc.region}') and "
                f"'{to_dc.dc_id}' (region '{to_dc.region}') are in different "
                "regions; use 'initiate_region_transfer' instead.",
            )
        sku = self._catalog.get_sku(draft.sku_id)
        quantity_each = convert_to_each(sku, draft.quantity, draft.unit)
        self._freezes.assert_not_frozen(from_dc.dc_id, sku.sku_id)
        self._freezes.assert_not_frozen(to_dc.dc_id, sku.sku_id)
        self._ledger.record(
            movement_id=transfer_dispatch_movement_id(draft.transfer_id),
            from_bucket=dc_available_bucket(from_dc.dc_id),
            to_bucket=IN_TRANSIT_INTER_DC_BUCKET,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            occurred_at=self._clock.date_or_clock(draft.occurred_at),
            cause_ref=CauseRef(op="initiate_dc_transfer", id=draft.transfer_id),
        )
        transfer = DcTransfer(
            transfer_id=draft.transfer_id,
            from_dc_id=from_dc.dc_id,
            to_dc_id=to_dc.dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            status=TRANSFER_STATUS_IN_TRANSIT,
        )
        self._transfers.add(transfer)
        return transfer

    def complete(
        self, transfer_id: str, *, occurred_at: str | None = None
    ) -> DcTransfer:
        """Land an in-transit transfer in the destination DC's ``AVAILABLE`` bucket."""
        transfer = self._transfers.get(transfer_id)
        if transfer.status != TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                "INVALID_STATE",
                f"Transfer '{transfer_id}' cannot be completed "
                f"from status '{transfer.status}'.",
            )
        self._freezes.assert_not_frozen(transfer.to_dc_id, transfer.sku_id)
        self._ledger.record(
            movement_id=transfer_receipt_movement_id(transfer.transfer_id),
            from_bucket=IN_TRANSIT_INTER_DC_BUCKET,
            to_bucket=dc_available_bucket(transfer.to_dc_id),
            sku_id=transfer.sku_id,
            quantity_each=transfer.quantity_each,
            occurred_at=self._clock.date_or_clock(occurred_at),
            cause_ref=CauseRef(op="complete_dc_transfer", id=transfer.transfer_id),
        )
        completed = transfer.with_status(TRANSFER_STATUS_COMPLETED)
        self._transfers.replace(completed)
        return completed

    def get(self, transfer_id: str) -> DcTransfer:
        """Return the stored transfer identified by ``transfer_id``."""
        return self._transfers.get(transfer_id)
