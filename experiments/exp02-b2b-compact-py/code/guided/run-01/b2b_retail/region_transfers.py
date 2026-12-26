"""Two-phase inter-region transfers plus the per-region inventory summary.

`RegionTransferService` owns every region transfer: stock leaves the source DC's
available bucket into `IN_TRANSIT_REGION:<from_dc_id>:<to_dc_id>` on initiate and
lands in the destination DC's available bucket on complete. `region_summary`
aggregates the ledger and open transfers of every DC belonging to one region.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any

from .contract import (
    ERROR_CONFLICT,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    DomainError,
    Handler,
    Request,
)
from .ledger import (
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_reserved_bucket,
    in_transit_region_bucket,
)
from .master_data import MasterData
from .reconciliation import FreezeRegistry
from .uom import require_unit
from .validation import require_positive_int, require_text

REGION_TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
REGION_TRANSFER_STATUS_COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class RegionTransfer:
    """One inter-region stock transfer and its two-phase lifecycle state."""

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


class RegionTransferService:
    """Inter-region transfers routed through `IN_TRANSIT_REGION:<from>:<to>`."""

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
        self._transfers: dict[str, RegionTransfer] = {}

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
        if from_dc.region == to_dc.region:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Distribution centers '{from_dc.dc_id}' and '{to_dc.dc_id}' are both "
                f"in region '{from_dc.region}'; use an inter-DC transfer instead.",
            )
        sku = self._master.require_sku(sku_id)
        quantity_each = sku.to_each(quantity, unit)
        self._freezes.require_unfrozen(from_dc.dc_id, (sku.sku_id,))
        self._freezes.require_unfrozen(to_dc.dc_id, (sku.sku_id,))

        # record() checks source availability before touching any state, so a
        # rejected transfer leaves no ledger or transfer state behind.
        self._ledger.record(
            MovementRequest(
                movement_id=f"REGION_TRANSFER:{transfer_id}:OUT",
                from_bucket=dc_available_bucket(from_dc.dc_id),
                to_bucket=in_transit_region_bucket(from_dc.dc_id, to_dc.dc_id),
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                cause_id=transfer_id,
            )
        )
        transfer = RegionTransfer(
            transfer_id=transfer_id,
            from_dc_id=from_dc.dc_id,
            to_dc_id=to_dc.dc_id,
            from_region=from_dc.region,
            to_region=to_dc.region,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            status=REGION_TRANSFER_STATUS_IN_TRANSIT,
        )
        self._transfers[transfer_id] = transfer
        return transfer.to_dict()

    def complete_transfer(self, *, transfer_id: str) -> dict[str, Any]:
        transfer = self.require_transfer(transfer_id)
        if transfer.status != REGION_TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Transfer '{transfer_id}' is '{transfer.status}', cannot complete.",
            )
        self._freezes.require_unfrozen(transfer.to_dc_id, (transfer.sku_id,))
        self._ledger.record(
            MovementRequest(
                movement_id=f"REGION_TRANSFER:{transfer_id}:IN",
                from_bucket=in_transit_region_bucket(
                    transfer.from_dc_id, transfer.to_dc_id
                ),
                to_bucket=dc_available_bucket(transfer.to_dc_id),
                sku_id=transfer.sku_id,
                quantity_each=transfer.quantity_each,
                cause_id=transfer.transfer_id,
            )
        )
        completed = replace(transfer, status=REGION_TRANSFER_STATUS_COMPLETED)
        self._transfers[transfer_id] = completed
        return completed.to_dict()

    def require_transfer(self, transfer_id: str) -> RegionTransfer:
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Region transfer '{transfer_id}' does not exist."
            )
        return transfer

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every inter-region transfer."""
        return copy.deepcopy({"transfers": self._transfers})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the transfer registry with a fresh deep copy of `snapshot`."""
        self._transfers = copy.deepcopy(snapshot["transfers"])

    def in_transit_in_each(self, dc_id: str, sku_id: str) -> int:
        """Quantity of region transfers still inbound to `dc_id` for `sku_id`."""
        return self._in_transit_each(
            sku_id=sku_id, dc_ids=frozenset({dc_id}), outbound=False
        )

    def active_in_transit(self) -> tuple[RegionTransfer, ...]:
        """Every region transfer still `IN_TRANSIT`, ordered by `transfer_id`."""
        return tuple(
            sorted(
                (
                    transfer
                    for transfer in self._transfers.values()
                    if transfer.status == REGION_TRANSFER_STATUS_IN_TRANSIT
                ),
                key=lambda transfer: transfer.transfer_id,
            )
        )

    def region_summary(self, *, region: str, sku_id: str) -> dict[str, Any]:
        """Aggregate DC balances and open region transfers for one region's SKU."""
        sku = self._master.require_sku(sku_id)
        dcs = self._master.dcs_in_region(region)
        dc_ids = frozenset(dc.dc_id for dc in dcs)
        return {
            "region": region,
            "sku_id": sku.sku_id,
            "dc_available_each": sum(
                self._ledger.balance(dc_available_bucket(dc.dc_id), sku.sku_id)
                for dc in dcs
            ),
            "dc_reserved_each": sum(
                self._ledger.balance(dc_reserved_bucket(dc.dc_id), sku.sku_id)
                for dc in dcs
            ),
            "in_transit_outbound_each": self._in_transit_each(
                sku_id=sku.sku_id, dc_ids=dc_ids, outbound=True
            ),
            "in_transit_inbound_each": self._in_transit_each(
                sku_id=sku.sku_id, dc_ids=dc_ids, outbound=False
            ),
        }

    def _in_transit_each(
        self, *, sku_id: str, dc_ids: frozenset[str], outbound: bool
    ) -> int:
        """Open region-transfer EACH leaving (or entering) `dc_ids` for `sku_id`."""
        return sum(
            transfer.quantity_each
            for transfer in self._transfers.values()
            if transfer.status == REGION_TRANSFER_STATUS_IN_TRANSIT
            and transfer.sku_id == sku_id
            and (transfer.from_dc_id if outbound else transfer.to_dc_id) in dc_ids
        )


# --- operation handlers ---------------------------------------------------


def _initiate_region_transfer(
    service: RegionTransferService, request: Request
) -> dict[str, Any]:
    return service.initiate_transfer(
        transfer_id=require_text(request.get("transfer_id"), "transfer_id"),
        from_dc_id=require_text(request.get("from_dc_id"), "from_dc_id"),
        to_dc_id=require_text(request.get("to_dc_id"), "to_dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
    )


def _complete_region_transfer(
    service: RegionTransferService, request: Request
) -> dict[str, Any]:
    return service.complete_transfer(
        transfer_id=require_text(request.get("transfer_id"), "transfer_id"),
    )


def _get_region_summary(
    service: RegionTransferService, request: Request
) -> dict[str, Any]:
    return service.region_summary(
        region=require_text(request.get("region"), "region"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def handlers(service: RegionTransferService) -> dict[str, Handler]:
    return {
        "initiate_region_transfer": lambda request: _initiate_region_transfer(
            service, request
        ),
        "complete_region_transfer": lambda request: _complete_region_transfer(
            service, request
        ),
        "get_region_summary": lambda request: _get_region_summary(service, request),
    }
