"""Bins & zones sub-ledger: named storage bins inside a DC's available stock.

Bins are a *sub-ledger* of `DC:<dc_id>:AVAILABLE`: a unit stored in a bin is
still counted in that bucket, and whatever part of the bucket is not in any bin
is the location's `UNASSIGNED` stock (`available - assigned`). Nothing here
posts a ledger movement:

* `put_away` moves units from `UNASSIGNED` into a bin.
* `BinSubLedger.on_available_deduction` is the ledger's `AvailableDeductionListener`
  and pulls units back out of the bins (ascending `bin_id`) whenever any
  operation deducts from `DC:<dc_id>:AVAILABLE`; the remainder of the deduction
  is what came out of `UNASSIGNED`.
* Anything entering `AVAILABLE` simply lands in `UNASSIGNED`, because bins are
  only ever credited by an explicit `put_away`.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .contract import (
    ERROR_CONFLICT,
    ERROR_INSUFFICIENT_STOCK,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .ledger import StockLedger, dc_available_bucket
from .lots import LotRegistry
from .master_data import MasterData
from .validation import optional_text, require_positive_int, require_text


@dataclass(frozen=True)
class Bin:
    """One named storage bin of a DC, able to hold units of any number of SKUs."""

    dc_id: str
    bin_id: str
    zone: str
    capacity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "zone": self.zone,
            "capacity_each": self.capacity_each,
        }


class BinSubLedger:
    """Per-system storage for bins and the quantities they hold.

    Also the ledger's `AvailableDeductionListener`, so every drain of a DC's
    available stock keeps the bin quantities and the `UNASSIGNED` remainder in
    step. This class owns the two bin invariants: the capacity limit across all
    SKUs, and the ascending-`bin_id` consumption order.
    """

    def __init__(self) -> None:
        self._bins: dict[tuple[str, str], Bin] = {}
        # Quantity per `(dc_id, bin_id, sku_id)`; zero quantities are never kept.
        self._quantities: dict[tuple[str, str, str], int] = {}

    # --- registration & lookup -------------------------------------------

    def register(
        self, *, dc_id: str, bin_id: str, zone: str, capacity_each: int
    ) -> Bin:
        """Register a new bin; `(dc_id, bin_id)` is unique."""
        key = (dc_id, bin_id)
        if key in self._bins:
            raise DomainError(
                ERROR_CONFLICT,
                f"Bin '{bin_id}' is already registered at distribution center "
                f"'{dc_id}'.",
            )
        bin = Bin(dc_id=dc_id, bin_id=bin_id, zone=zone, capacity_each=capacity_each)
        self._bins[key] = bin
        return bin

    def require_bin(self, dc_id: str, bin_id: str) -> Bin:
        bin = self._bins.get((dc_id, bin_id))
        if bin is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"Bin '{bin_id}' is not registered at distribution center '{dc_id}'.",
            )
        return bin

    def _bin_ids_at(self, dc_id: str) -> tuple[str, ...]:
        """Every bin of `dc_id`, ascending — the one ordering rule of this module."""
        return tuple(
            sorted(bin_id for (bin_dc, bin_id) in self._bins if bin_dc == dc_id)
        )

    # --- quantities ------------------------------------------------------

    def quantity_each(self, dc_id: str, bin_id: str, sku_id: str) -> int:
        return self._quantities.get((dc_id, bin_id, sku_id), 0)

    def _set_quantity_each(
        self, dc_id: str, bin_id: str, sku_id: str, quantity_each: int
    ) -> None:
        key = (dc_id, bin_id, sku_id)
        if quantity_each > 0:
            self._quantities[key] = quantity_each
        else:
            self._quantities.pop(key, None)

    def bin_total_each(self, dc_id: str, bin_id: str) -> int:
        """Units of every SKU currently stored in one bin (its capacity usage)."""
        return sum(
            quantity
            for (bin_dc, bin_id_owner, _), quantity in self._quantities.items()
            if bin_dc == dc_id and bin_id_owner == bin_id
        )

    def assigned_each(self, dc_id: str, sku_id: str) -> int:
        """Units of `sku_id` currently sitting in any bin of `dc_id`."""
        return sum(
            quantity
            for (bin_dc, _, bin_sku), quantity in self._quantities.items()
            if bin_dc == dc_id and bin_sku == sku_id
        )

    def bins_holding(self, dc_id: str, sku_id: str) -> tuple[tuple[Bin, int], ...]:
        """`(bin, quantity)` for every bin holding `sku_id`, ascending `bin_id`."""
        holdings: list[tuple[Bin, int]] = []
        for bin_id in self._bin_ids_at(dc_id):
            quantity = self.quantity_each(dc_id, bin_id, sku_id)
            if quantity > 0:
                holdings.append((self._bins[(dc_id, bin_id)], quantity))
        return tuple(holdings)

    # --- invariants ------------------------------------------------------

    def available_capacity_each(self, bin: Bin) -> int:
        return bin.capacity_each - self.bin_total_each(bin.dc_id, bin.bin_id)

    def require_capacity(self, bin: Bin, quantity_each: int) -> None:
        """Reject any allocation that would overflow the bin across all SKUs."""
        used_each = self.bin_total_each(bin.dc_id, bin.bin_id)
        if used_each + quantity_each > bin.capacity_each:
            raise DomainError(
                ERROR_VALIDATION,
                f"Bin '{bin.bin_id}' at distribution center '{bin.dc_id}' holds "
                f"{used_each} of {bin.capacity_each} each, cannot add "
                f"{quantity_each}.",
            )

    def assign(self, bin: Bin, sku_id: str, quantity_each: int) -> None:
        """Store `quantity_each` more units of `sku_id` in `bin`."""
        updated = self.quantity_each(bin.dc_id, bin.bin_id, sku_id) + quantity_each
        self._set_quantity_each(bin.dc_id, bin.bin_id, sku_id, updated)

    # --- ledger listener --------------------------------------------------

    def on_available_deduction(
        self, dc_id: str, sku_id: str, quantity_each: int
    ) -> None:
        """Pull `quantity_each` out of `dc_id`'s bins, ascending `bin_id`.

        Whatever the bins cannot cover is implicitly taken from `UNASSIGNED`,
        which is always `available - assigned` and so never a stored number.
        """
        remaining = quantity_each
        for bin, quantity in self.bins_holding(dc_id, sku_id):
            if remaining <= 0:
                break
            taken = min(quantity, remaining)
            self._set_quantity_each(dc_id, bin.bin_id, sku_id, quantity - taken)
            remaining -= taken

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every registered bin and its stored quantities."""
        return copy.deepcopy({"bins": self._bins, "quantities": self._quantities})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the bins and their quantities with a fresh deep copy."""
        state = copy.deepcopy(snapshot)
        self._bins = state["bins"]
        self._quantities = state["quantities"]


class BinService:
    """`register_bin`, `put_away`, and the two bin balance views."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        bins: BinSubLedger,
        lots: LotRegistry,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._bins = bins
        self._lots = lots

    def register_bin(
        self, *, dc_id: str, bin_id: str, zone: str, capacity_each: int
    ) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        return self._bins.register(
            dc_id=dc_id, bin_id=bin_id, zone=zone, capacity_each=capacity_each
        ).to_dict()

    def put_away(
        self,
        *,
        dc_id: str,
        bin_id: str,
        sku_id: str,
        quantity_each: int,
        lot_id: str | None = None,
    ) -> dict[str, Any]:
        """Assign unassigned available stock of `sku_id` at `dc_id` into `bin_id`."""
        self._master.require_dc(dc_id)
        bin = self._bins.require_bin(dc_id, bin_id)
        sku = self._master.require_sku(sku_id)
        self._require_lot_at_location(lot_id, dc_id, sku.sku_id)
        self._bins.require_capacity(bin, quantity_each)
        unassigned_each = self._unassigned_each(dc_id, sku.sku_id)
        if quantity_each > unassigned_each:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"Distribution center '{dc_id}' holds {unassigned_each} unassigned "
                f"each of '{sku.sku_id}', cannot put away {quantity_each}.",
            )
        self._bins.assign(bin, sku.sku_id, quantity_each)
        return {
            "dc_id": dc_id,
            "bin_id": bin.bin_id,
            "sku_id": sku.sku_id,
            # The applied quantity, plus the bin's and DC's resulting state.
            "quantity_each": quantity_each,
            "bin_total_each": self._bins.bin_total_each(dc_id, bin.bin_id),
            "unassigned_each": self._unassigned_each(dc_id, sku.sku_id),
        }

    def get_bin_balance(
        self, *, dc_id: str, bin_id: str, sku_id: str
    ) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        bin = self._bins.require_bin(dc_id, bin_id)
        sku = self._master.require_sku(sku_id)
        return {
            "dc_id": dc_id,
            "bin_id": bin.bin_id,
            "sku_id": sku.sku_id,
            "quantity_each": self._bins.quantity_each(dc_id, bin.bin_id, sku.sku_id),
            "capacity_each": bin.capacity_each,
            "available_capacity_each": self._bins.available_capacity_each(bin),
        }

    def get_dc_bins_summary(self, *, dc_id: str, sku_id: str) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        total_available_each = self._total_available_each(dc_id, sku.sku_id)
        assigned_each = self._bins.assigned_each(dc_id, sku.sku_id)
        return {
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "total_available_each": total_available_each,
            "assigned_each": assigned_each,
            "unassigned_each": self._unassigned_each(dc_id, sku.sku_id),
            "bins": [
                {
                    "bin_id": bin.bin_id,
                    "zone": bin.zone,
                    "quantity_each": quantity,
                }
                for bin, quantity in self._bins.bins_holding(dc_id, sku.sku_id)
            ],
        }

    # --- shared balance rules ---------------------------------------------

    def _total_available_each(self, dc_id: str, sku_id: str) -> int:
        """The DC's `AVAILABLE` balance, of which bins and UNASSIGNED are parts."""
        return self._ledger.balance(dc_available_bucket(dc_id), sku_id)

    def _unassigned_each(self, dc_id: str, sku_id: str) -> int:
        """Available stock not parked in any bin: `available - assigned`."""
        return self._total_available_each(dc_id, sku_id) - self._bins.assigned_each(
            dc_id, sku_id
        )

    def _require_lot_at_location(
        self, lot_id: str | None, dc_id: str, sku_id: str
    ) -> None:
        """An optional `lot_id` must exist and belong to this `(dc_id, sku_id)`."""
        if lot_id is None:
            return
        lot = self._lots.require_lot(lot_id)
        if lot.dc_id != dc_id or lot.sku_id != sku_id:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"Lot '{lot_id}' does not belong to SKU '{sku_id}' at distribution "
                f"center '{dc_id}'.",
            )


# --- operation handlers ---------------------------------------------------


def _register_bin(service: BinService, request: Request) -> dict[str, Any]:
    return service.register_bin(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        bin_id=require_text(request.get("bin_id"), "bin_id"),
        zone=require_text(request.get("zone"), "zone"),
        capacity_each=require_positive_int(request.get("capacity_each"), "capacity_each"),
    )


def _put_away(service: BinService, request: Request) -> dict[str, Any]:
    return service.put_away(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        bin_id=require_text(request.get("bin_id"), "bin_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity_each=require_positive_int(request.get("quantity_each"), "quantity_each"),
        lot_id=optional_text(request, "lot_id"),
    )


def _get_bin_balance(service: BinService, request: Request) -> dict[str, Any]:
    return service.get_bin_balance(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        bin_id=require_text(request.get("bin_id"), "bin_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def _get_dc_bins_summary(service: BinService, request: Request) -> dict[str, Any]:
    return service.get_dc_bins_summary(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def handlers(service: BinService) -> dict[str, Handler]:
    return {
        "register_bin": lambda request: _register_bin(service, request),
        "put_away": lambda request: _put_away(service, request),
        "get_bin_balance": lambda request: _get_bin_balance(service, request),
        "get_dc_bins_summary": lambda request: _get_dc_bins_summary(service, request),
    }
