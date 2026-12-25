"""Bins & zones sub-ledger: named storage bins allocated inside DC available stock.

A bin is a physical slot in one DC with a `zone` and a `capacity_each`;
`put_away` parks stock the DC already holds as UNASSIGNED available inside a
bin without touching the `DC:<dc_id>:AVAILABLE` ledger total, because a bin
allocation is a sub-ledger split of that bucket rather than a movement.

`BinBook` is registered as the ledger's available-stock consumer, so the
conservation invariant `assigned_each + unassigned_each == total_available_each`
holds for every `(dc_id, sku_id)` without any operation knowing bins exist:
whenever anything deducts from `DC:<dc_id>:AVAILABLE` the named bins holding
that SKU are drawn down first in ascending `bin_id` order and whatever they
cannot cover is left to the unassigned remainder; stock entering or returning
to AVAILABLE always lands in UNASSIGNED.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.errors import (
    bin_capacity_exceeded,
    duplicate_id,
    insufficient_unassigned_stock,
    lot_location_mismatch,
    not_found,
)
from b2b_retail.ledger import StockLedger, dc_available_bucket
from b2b_retail.lots import LotBook
from b2b_retail.master_data import MasterData


@dataclass(frozen=True)
class BinDraft:
    """A shape-validated `register_bin` request, before any business rule."""

    dc_id: str
    bin_id: str
    zone: str
    capacity_each: int


@dataclass(frozen=True)
class Bin:
    """An immutable registered storage bin inside one DC."""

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


@dataclass(frozen=True)
class PutAwayDraft:
    """A shape-validated `put_away` request, before any business rule.

    `lot_id` is optional: when supplied it must name a lot held for the very
    `(dc_id, sku_id)` the stock is put away as.
    """

    dc_id: str
    bin_id: str
    sku_id: str
    quantity_each: int
    lot_id: str | None = None


@dataclass(frozen=True)
class PutAway:
    """The immutable outcome of one put-away, in EACH units."""

    dc_id: str
    bin_id: str
    sku_id: str
    quantity_each: int
    bin_total_each: int
    unassigned_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "bin_total_each": self.bin_total_each,
            "unassigned_each": self.unassigned_each,
        }


@dataclass(frozen=True)
class BinBalance:
    """One bin's holding of one SKU plus the capacity it has left."""

    dc_id: str
    bin_id: str
    sku_id: str
    quantity_each: int
    capacity_each: int
    available_capacity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "capacity_each": self.capacity_each,
            "available_capacity_each": self.available_capacity_each,
        }


@dataclass(frozen=True)
class BinSummaryEntry:
    """One bin occupying space with `sku_id`, as `get_dc_bins_summary` lists it."""

    bin_id: str
    zone: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "bin_id": self.bin_id,
            "zone": self.zone,
            "quantity_each": self.quantity_each,
        }


@dataclass(frozen=True)
class DcBinsSummary:
    """One SKU's assigned/unassigned split at one DC, with its occupied bins."""

    dc_id: str
    sku_id: str
    total_available_each: int
    assigned_each: int
    unassigned_each: int
    bins: tuple[BinSummaryEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "total_available_each": self.total_available_each,
            "assigned_each": self.assigned_each,
            "unassigned_each": self.unassigned_each,
            "bins": [entry.to_dict() for entry in self.bins],
        }


class BinBook:
    """Owns every registered bin and the stock currently parked in it.

    It is the single owner of bin holdings and the ledger's available-stock
    consumer; one instance per system.
    """

    def __init__(self) -> None:
        self._bins: dict[tuple[str, str], Bin] = {}
        self._holdings: dict[tuple[str, str], dict[str, int]] = {}

    # -- registry ----------------------------------------------------------
    def add(self, bin_record: Bin) -> Bin:
        """Register a bin, rejecting a `(dc_id, bin_id)` already taken."""
        key = (bin_record.dc_id, bin_record.bin_id)
        if key in self._bins:
            raise duplicate_id("bin", bin_record.bin_id)
        self._bins[key] = bin_record
        return bin_record

    def require(self, dc_id: str, bin_id: str) -> Bin:
        bin_record = self._bins.get((dc_id, bin_id))
        if bin_record is None:
            raise not_found("bin", bin_id)
        return bin_record

    def bin_ids(self, dc_id: str) -> tuple[str, ...]:
        """Return every bin registered at `dc_id`, in ascending `bin_id` order."""
        return tuple(
            sorted(bin_id for owner, bin_id in self._bins if owner == dc_id)
        )

    # -- holdings ----------------------------------------------------------
    def quantity(self, dc_id: str, bin_id: str, sku_id: str) -> int:
        """Return the EACH of `sku_id` parked in one bin; zero when none."""
        return self._holdings.get((dc_id, bin_id), {}).get(sku_id, 0)

    def bin_total(self, dc_id: str, bin_id: str) -> int:
        """Return the EACH parked in one bin across every SKU."""
        return sum(self._holdings.get((dc_id, bin_id), {}).values())

    def add_quantity(
        self, dc_id: str, bin_id: str, sku_id: str, quantity_each: int
    ) -> int:
        """Park `quantity_each` of `sku_id` in one bin, returning the new holding."""
        holdings = self._holdings.setdefault((dc_id, bin_id), {})
        updated = holdings.get(sku_id, 0) + quantity_each
        holdings[sku_id] = updated
        return updated

    # -- available-stock consumer ------------------------------------------
    def consume_available(
        self, dc_id: str, sku_id: str, quantity_each: int
    ) -> None:
        """Draw `quantity_each` out of `dc_id`'s bins for `sku_id`, ascending by id.

        Every bin holding `sku_id` is emptied in ascending `bin_id` order until
        the deduction is covered; anything the bins cannot cover is the
        unassigned pool's share, which needs no bookkeeping here because
        unassigned is derived as `total_available_each - assigned_each`.
        """
        remaining = quantity_each
        for bin_id in self.bin_ids(dc_id):
            if remaining <= 0:
                return
            held = self.quantity(dc_id, bin_id, sku_id)
            if held <= 0:
                continue
            taken = min(held, remaining)
            self._set_quantity(dc_id, bin_id, sku_id, held - taken)
            remaining -= taken

    def _set_quantity(
        self, dc_id: str, bin_id: str, sku_id: str, quantity_each: int
    ) -> None:
        """Store one bin's holding of one SKU, dropping a holding that reaches zero."""
        holdings = self._holdings.setdefault((dc_id, bin_id), {})
        if quantity_each > 0:
            holdings[sku_id] = quantity_each
        else:
            holdings.pop(sku_id, None)


class BinService:
    """Registers bins, parks unassigned stock in them and reads the sub-ledger.

    It reads the very ledger and lot book their owners write to and never moves
    stock between buckets: a put-away only splits the DC's available stock into
    bins and the unassigned remainder.
    """

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        lots: LotBook,
        book: BinBook,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._lots = lots
        self._book = book

    def register(self, draft: BinDraft) -> Bin:
        """Register one named bin in a registered DC's zone."""
        dc = self._master_data.require_dc(draft.dc_id)
        return self._book.add(
            Bin(
                dc_id=dc.dc_id,
                bin_id=draft.bin_id,
                zone=draft.zone,
                capacity_each=draft.capacity_each,
            )
        )

    def put_away(self, draft: PutAwayDraft) -> PutAway:
        """Park unassigned available stock of one SKU inside one bin.

        Every rule (registered DC, bin and SKU, lot ownership, bin capacity and
        unassigned supply) is checked before the holding changes, so a rejected
        put-away changes nothing.
        """
        dc = self._master_data.require_dc(draft.dc_id)
        bin_record = self._book.require(dc.dc_id, draft.bin_id)
        sku = self._master_data.require_sku(draft.sku_id)
        self._require_lot_ownership(draft.lot_id, dc.dc_id, sku.sku_id)
        bin_total = self._book.bin_total(dc.dc_id, bin_record.bin_id)
        if bin_total + draft.quantity_each > bin_record.capacity_each:
            raise bin_capacity_exceeded(
                dc.dc_id,
                bin_record.bin_id,
                bin_record.capacity_each,
                bin_total + draft.quantity_each,
            )
        unassigned = self._unassigned_each(dc.dc_id, sku.sku_id)
        if draft.quantity_each > unassigned:
            raise insufficient_unassigned_stock(
                dc.dc_id, sku.sku_id, unassigned, draft.quantity_each
            )
        self._book.add_quantity(
            dc.dc_id, bin_record.bin_id, sku.sku_id, draft.quantity_each
        )
        return PutAway(
            dc_id=dc.dc_id,
            bin_id=bin_record.bin_id,
            sku_id=sku.sku_id,
            quantity_each=draft.quantity_each,
            bin_total_each=self._book.bin_total(dc.dc_id, bin_record.bin_id),
            unassigned_each=self._unassigned_each(dc.dc_id, sku.sku_id),
        )

    def get_balance(self, dc_id: str, bin_id: str, sku_id: str) -> BinBalance:
        """Report one bin's holding of one SKU and its remaining capacity."""
        dc = self._master_data.require_dc(dc_id)
        bin_record = self._book.require(dc.dc_id, bin_id)
        sku = self._master_data.require_sku(sku_id)
        return BinBalance(
            dc_id=dc.dc_id,
            bin_id=bin_record.bin_id,
            sku_id=sku.sku_id,
            quantity_each=self._book.quantity(
                dc.dc_id, bin_record.bin_id, sku.sku_id
            ),
            capacity_each=bin_record.capacity_each,
            available_capacity_each=(
                bin_record.capacity_each
                - self._book.bin_total(dc.dc_id, bin_record.bin_id)
            ),
        )

    def get_summary(self, dc_id: str, sku_id: str) -> DcBinsSummary:
        """Report one SKU's assigned/unassigned split at one DC and its bins."""
        dc = self._master_data.require_dc(dc_id)
        sku = self._master_data.require_sku(sku_id)
        total_available = self._total_available_each(dc.dc_id, sku.sku_id)
        assigned = self._assigned_each(dc.dc_id, sku.sku_id)
        return DcBinsSummary(
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            total_available_each=total_available,
            assigned_each=assigned,
            unassigned_each=total_available - assigned,
            bins=self._occupied_bins(dc.dc_id, sku.sku_id),
        )

    # -- internals ---------------------------------------------------------
    def _require_lot_ownership(
        self, lot_id: str | None, dc_id: str, sku_id: str
    ) -> None:
        """Reject an unknown lot, or one held for another `(dc_id, sku_id)`."""
        if lot_id is None:
            return
        lot = self._lots.require(lot_id)
        if lot.dc_id != dc_id or lot.sku_id != sku_id:
            raise lot_location_mismatch(lot_id, dc_id, sku_id)

    def _total_available_each(self, dc_id: str, sku_id: str) -> int:
        """Return the DC's whole available balance of one SKU, bins included."""
        return self._ledger.balance(dc_available_bucket(dc_id), sku_id)

    def _assigned_each(self, dc_id: str, sku_id: str) -> int:
        """Return the EACH of one SKU parked across every bin of the DC."""
        return sum(
            self._book.quantity(dc_id, bin_id, sku_id)
            for bin_id in self._book.bin_ids(dc_id)
        )

    def _unassigned_each(self, dc_id: str, sku_id: str) -> int:
        """Derive the unassigned pool as available stock minus the binned total."""
        return self._total_available_each(dc_id, sku_id) - self._assigned_each(
            dc_id, sku_id
        )

    def _occupied_bins(
        self, dc_id: str, sku_id: str
    ) -> tuple[BinSummaryEntry, ...]:
        """List the bins holding a positive quantity of `sku_id`, ascending."""
        entries: list[BinSummaryEntry] = []
        for bin_id in self._book.bin_ids(dc_id):
            quantity = self._book.quantity(dc_id, bin_id, sku_id)
            if quantity <= 0:
                continue
            entries.append(
                BinSummaryEntry(
                    bin_id=bin_id,
                    zone=self._book.require(dc_id, bin_id).zone,
                    quantity_each=quantity,
                )
            )
        return tuple(entries)
