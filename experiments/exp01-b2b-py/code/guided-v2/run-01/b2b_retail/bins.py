"""DC storage bins and the put-away sub-ledger inside DC available stock.

A bin holds a *subset* of ``DC:<dc>:AVAILABLE`` stock: ``put_away`` moves EACH
from the DC's UNASSIGNED available stock into a named bin without touching the
ledger, so the ``DC:<dc>:AVAILABLE`` total is unchanged. The sub-ledger is kept
consistent with that total by two rules, both implemented here:

* every debit of ``DC:<dc>:AVAILABLE`` reported by the ledger (``put_away`` is
  the only gain, and it is not a ledger movement) drains named bins of that DC
  holding the SKU in **ascending ``bin_id``** order, and only what the bins
  cannot cover falls through to UNASSIGNED stock;
* stock entering ``DC:<dc>:AVAILABLE`` always lands in UNASSIGNED stock, so a
  gain never needs any bin bookkeeping.

Because a bin quantity is only ever increased by a :meth:`put_away` checked
against UNASSIGNED stock and only ever decreased by a debit that caps each bin
at what it holds, ``assigned_each + unassigned_each == total_available_each``
and both terms stay non-negative after every operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import DomainError
from .ledger import StockLedger, dc_available_bucket
from .lots import LotBook
from .master_data import MasterDataCatalog
from .validation import optional_non_empty_str, require_int, require_non_empty_str


@dataclass(frozen=True)
class Bin:
    """One named storage bin of a DC, holding at most ``capacity_each`` EACH."""

    dc_id: str
    bin_id: str
    zone: str
    capacity_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "bin_id": self.bin_id,
            "zone": self.zone,
            "capacity_each": self.capacity_each,
        }


@dataclass(frozen=True)
class BinDraft:
    """Validated ``register_bin`` request."""

    dc_id: str
    bin_id: str
    zone: str
    capacity_each: int


@dataclass(frozen=True)
class PutAwayRequest:
    """Validated ``put_away`` request; ``lot_id`` is ``None`` when omitted."""

    dc_id: str
    bin_id: str
    sku_id: str
    quantity_each: int
    lot_id: str | None


@dataclass(frozen=True)
class BinQuery:
    """Validated ``get_bin_balance`` request."""

    dc_id: str
    bin_id: str
    sku_id: str


@dataclass(frozen=True)
class DcBinsQuery:
    """Validated ``get_dc_bins_summary`` request."""

    dc_id: str
    sku_id: str


def parse_bin(request: dict[str, Any]) -> BinDraft:
    """Validate the fields of a ``register_bin`` request."""
    return BinDraft(
        dc_id=require_non_empty_str(request, "dc_id"),
        bin_id=require_non_empty_str(request, "bin_id"),
        zone=require_non_empty_str(request, "zone"),
        capacity_each=require_int(request, "capacity_each", minimum=1),
    )


def parse_put_away(request: dict[str, Any]) -> PutAwayRequest:
    """Validate the fields of a ``put_away`` request."""
    return PutAwayRequest(
        dc_id=require_non_empty_str(request, "dc_id"),
        bin_id=require_non_empty_str(request, "bin_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        quantity_each=require_int(request, "quantity_each", minimum=1),
        lot_id=optional_non_empty_str(request, "lot_id"),
    )


def parse_bin_query(request: dict[str, Any]) -> BinQuery:
    """Validate the fields of a ``get_bin_balance`` request."""
    return BinQuery(
        dc_id=require_non_empty_str(request, "dc_id"),
        bin_id=require_non_empty_str(request, "bin_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
    )


def parse_dc_bins_query(request: dict[str, Any]) -> DcBinsQuery:
    """Validate the fields of a ``get_dc_bins_summary`` request."""
    return DcBinsQuery(
        dc_id=require_non_empty_str(request, "dc_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
    )


class BinBook:
    """Per-instance registry of bins plus the EACH each bin holds per SKU."""

    def __init__(self) -> None:
        self._bins: dict[tuple[str, str], Bin] = {}
        self._quantities: dict[tuple[str, str, str], int] = {}

    # -- registration & lookup ------------------------------------------

    def register(self, bin: Bin) -> Bin:
        """Register ``bin``; reject a duplicate ``(dc_id, bin_id)``."""
        key = (bin.dc_id, bin.bin_id)
        if key in self._bins:
            raise DomainError(
                "CONFLICT",
                f"Bin '{bin.bin_id}' is already registered at dc '{bin.dc_id}'.",
            )
        self._bins[key] = bin
        return bin

    def get(self, dc_id: str, bin_id: str) -> Bin:
        """Return the bin registered at ``(dc_id, bin_id)``; reject an unknown one."""
        found = self._bins.get((dc_id, bin_id))
        if found is None:
            raise DomainError(
                "NOT_FOUND", f"Unknown bin: '{bin_id}' at dc '{dc_id}'."
            )
        return found

    # -- contents -------------------------------------------------------

    def quantity(self, dc_id: str, bin_id: str, sku_id: str) -> int:
        """Return the EACH of ``sku_id`` held in ``(dc_id, bin_id)``."""
        return self._quantities.get((dc_id, bin_id, sku_id), 0)

    def total_in_bin(self, dc_id: str, bin_id: str) -> int:
        """Return the EACH ``(dc_id, bin_id)`` holds across every SKU."""
        return sum(
            quantity
            for (bin_dc, held_bin, _), quantity in self._quantities.items()
            if bin_dc == dc_id and held_bin == bin_id
        )

    def available_capacity(self, stored: Bin) -> int:
        """Return the EACH ``stored`` can still take across every SKU."""
        return stored.capacity_each - self.total_in_bin(stored.dc_id, stored.bin_id)

    def assigned(self, dc_id: str, sku_id: str) -> int:
        """Return the EACH of ``sku_id`` held in every bin of ``dc_id``."""
        return sum(
            quantity
            for (bin_dc, _, held_sku), quantity in self._quantities.items()
            if bin_dc == dc_id and held_sku == sku_id
        )

    def holdings(self, dc_id: str, sku_id: str) -> tuple[tuple[Bin, int], ...]:
        """Return ``(bin, quantity)`` for every bin of ``dc_id`` holding ``sku_id``.

        Bins are listed in ascending ``bin_id`` order and a bin never appears
        with a zero quantity.
        """
        bins_of_dc = sorted(
            (
                registered
                for (bin_dc, _), registered in self._bins.items()
                if bin_dc == dc_id
            ),
            key=lambda registered: registered.bin_id,
        )
        holdings = [
            (registered, self.quantity(dc_id, registered.bin_id, sku_id))
            for registered in bins_of_dc
        ]
        return tuple(
            (registered, held) for registered, held in holdings if held > 0
        )

    # -- writes ---------------------------------------------------------

    def add(self, dc_id: str, bin_id: str, sku_id: str, quantity_each: int) -> None:
        """Add ``quantity_each`` EACH of ``sku_id`` to ``(dc_id, bin_id)``."""
        key = (dc_id, bin_id, sku_id)
        self._quantities[key] = self._quantities.get(key, 0) + quantity_each

    def deduct_available(self, dc_id: str, sku_id: str, quantity_each: int) -> None:
        """Mirror a debit of ``DC:<dc_id>:AVAILABLE`` onto the named bins.

        The named bins holding ``sku_id`` are drained in ascending ``bin_id``
        order, each down to zero at most; whatever they cannot cover is the
        UNASSIGNED stock the ledger already debited, so nothing else is stored.
        """
        remaining = quantity_each
        for registered, held in self.holdings(dc_id, sku_id):
            if remaining == 0:
                return
            taken = min(held, remaining)
            self._quantities[(dc_id, registered.bin_id, sku_id)] = held - taken
            remaining -= taken


class BinService:
    """Registers bins, moves UNASSIGNED stock into them and reports the sub-ledger."""

    def __init__(
        self,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        bins: BinBook,
        lots: LotBook,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._bins = bins
        self._lots = lots

    # -- operations -----------------------------------------------------

    def register(self, draft: BinDraft) -> dict[str, Any]:
        """Register a bin of an existing DC."""
        self._catalog.get_dc(draft.dc_id)
        bin = self._bins.register(
            Bin(
                dc_id=draft.dc_id,
                bin_id=draft.bin_id,
                zone=draft.zone,
                capacity_each=draft.capacity_each,
            )
        )
        return bin.as_dict()

    def put_away(self, request: PutAwayRequest) -> dict[str, Any]:
        """Move UNASSIGNED available stock of a DC into one of its bins.

        The ledger is untouched: the stock stays inside ``DC:<dc>:AVAILABLE``,
        it only becomes assigned to the bin. Everything is validated before the
        bin is credited, so a rejected request changes nothing.
        """
        self._catalog.get_dc(request.dc_id)
        bin = self._bins.get(request.dc_id, request.bin_id)
        sku = self._catalog.get_sku(request.sku_id)
        self._assert_lot_belongs(bin.dc_id, sku.sku_id, request.lot_id)
        self._assert_capacity(bin, request.quantity_each)
        if request.quantity_each > self.unassigned(bin.dc_id, sku.sku_id):
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"Dc '{bin.dc_id}' has insufficient unassigned stock of sku "
                f"'{sku.sku_id}'.",
            )
        self._bins.add(bin.dc_id, bin.bin_id, sku.sku_id, request.quantity_each)
        return {
            "dc_id": bin.dc_id,
            "bin_id": bin.bin_id,
            "sku_id": sku.sku_id,
            "quantity_each": request.quantity_each,
            "bin_total_each": self._bins.total_in_bin(bin.dc_id, bin.bin_id),
            "unassigned_each": self.unassigned(bin.dc_id, sku.sku_id),
        }

    def balance(self, query: BinQuery) -> dict[str, Any]:
        """Report one bin's EACH of one SKU and the capacity it has left."""
        self._catalog.get_dc(query.dc_id)
        bin = self._bins.get(query.dc_id, query.bin_id)
        sku = self._catalog.get_sku(query.sku_id)
        return {
            "dc_id": bin.dc_id,
            "bin_id": bin.bin_id,
            "sku_id": sku.sku_id,
            "quantity_each": self._bins.quantity(
                bin.dc_id, bin.bin_id, sku.sku_id
            ),
            "capacity_each": bin.capacity_each,
            "available_capacity_each": self._bins.available_capacity(bin),
        }

    def summary(self, query: DcBinsQuery) -> dict[str, Any]:
        """Report how a DC's available stock of one SKU splits into bins."""
        self._catalog.get_dc(query.dc_id)
        sku = self._catalog.get_sku(query.sku_id)
        total_available = self.total_available(query.dc_id, sku.sku_id)
        assigned = self._bins.assigned(query.dc_id, sku.sku_id)
        return {
            "dc_id": query.dc_id,
            "sku_id": sku.sku_id,
            "total_available_each": total_available,
            "assigned_each": assigned,
            "unassigned_each": total_available - assigned,
            "bins": [
                {
                    "bin_id": bin.bin_id,
                    "zone": bin.zone,
                    "quantity_each": quantity,
                }
                for bin, quantity in self._bins.holdings(query.dc_id, sku.sku_id)
            ],
        }

    # -- rules ----------------------------------------------------------

    def total_available(self, dc_id: str, sku_id: str) -> int:
        """Return the DC's ledger ``AVAILABLE`` balance of ``sku_id``."""
        return self._ledger.balance(dc_available_bucket(dc_id), sku_id)

    def unassigned(self, dc_id: str, sku_id: str) -> int:
        """Return the EACH of ``sku_id`` available at ``dc_id`` but in no bin."""
        return self.total_available(dc_id, sku_id) - self._bins.assigned(
            dc_id, sku_id
        )

    def _assert_lot_belongs(
        self, dc_id: str, sku_id: str, lot_id: str | None
    ) -> None:
        """Reject an optional ``lot_id`` that is unknown or not of ``(dc, sku)``."""
        if lot_id is None:
            return
        lot = self._lots.get(lot_id)
        if lot.dc_id != dc_id or lot.sku_id != sku_id:
            raise DomainError(
                "NOT_FOUND",
                f"Lot '{lot_id}' does not belong to dc '{dc_id}' and sku "
                f"'{sku_id}'.",
            )

    def _assert_capacity(self, bin: Bin, quantity_each: int) -> None:
        """Reject a put-away that would exceed the bin's capacity across all SKUs."""
        occupied = self._bins.total_in_bin(bin.dc_id, bin.bin_id)
        if occupied + quantity_each > bin.capacity_each:
            raise DomainError(
                "VALIDATION",
                f"Bin '{bin.bin_id}' at dc '{bin.dc_id}' would exceed its "
                f"capacity of {bin.capacity_each} each.",
            )
