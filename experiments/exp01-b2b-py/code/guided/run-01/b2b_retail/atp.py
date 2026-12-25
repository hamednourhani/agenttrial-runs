"""Cross-echelon available-to-promise: one read-only, synthesized availability view.

The query reads the ledger projection, supplier POs, inter-DC transfers, store
PO backorders and lot records, and mutates none of them: every figure is derived
from the owning book, so nothing can drift out of sync with its source.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from b2b_retail.clock import (
    BusinessClock,
    resolve_as_of_date,
    resolve_optional_as_of_date,
)
from b2b_retail.inbound import SupplierPoBook
from b2b_retail.ledger import (
    StockLedger,
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from b2b_retail.lifecycle import LifecycleService
from b2b_retail.lots import LOT_STATUS_ACTIVE, Lot, LotBook, is_expired
from b2b_retail.master_data import MasterData
from b2b_retail.replenishment import PurchaseOrderBook
from b2b_retail.transfers import DcTransferBook


@dataclass(frozen=True)
class AtpQueryDraft:
    """A shape-validated `get_atp` request, before any business rule is applied."""

    dc_id: str
    sku_id: str
    as_of_date: str | None


@dataclass(frozen=True)
class CrossDockAtpQueryDraft:
    """A shape-validated `get_cross_dock_atp` request, before any business rule.

    `as_of_date` is optional: when omitted the business clock supplies it.
    """

    dc_id: str
    sku_id: str
    as_of_date: str | None = None


@dataclass(frozen=True)
class AtpLot:
    """One lot that still counts as available in an ATP snapshot."""

    lot_id: str
    expiry_date: str
    available_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "expiry_date": self.expiry_date,
            "available_each": self.available_each,
        }


@dataclass(frozen=True)
class AtpSnapshot:
    """The cross-echelon availability of one SKU at one DC, in EACH units."""

    dc_id: str
    sku_id: str
    available_each: int
    reserved_each: int
    inbound_po_each: int
    in_transit_in_each: int
    backordered_each: int
    net_atp_each: int
    lots: tuple[AtpLot, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "inbound_po_each": self.inbound_po_each,
            "in_transit_in_each": self.in_transit_in_each,
            "backordered_each": self.backordered_each,
            "net_atp_each": self.net_atp_each,
            "lots": [lot.to_dict() for lot in self.lots],
        }


@dataclass(frozen=True)
class CrossDockAtpSnapshot:
    """Dock-to-staging availability of one SKU at one DC on one date.

    `staged_each` and `inbound_dock_each` are reported but never folded into
    `net_atp_each`: staged stock has already left AVAILABLE but has not been
    dispatched, so counting it would promise the same EACH twice.
    """

    dc_id: str
    sku_id: str
    as_of_date: str
    available_each: int
    staged_each: int
    inbound_dock_each: int
    net_atp_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "available_each": self.available_each,
            "staged_each": self.staged_each,
            "inbound_dock_each": self.inbound_dock_each,
            "net_atp_each": self.net_atp_each,
        }


@dataclass(frozen=True)
class SubstitutableAtpDraft:
    """A shape-validated `get_substitutable_atp` query, before business rules."""

    dc_id: str
    sku_id: str


@dataclass(frozen=True)
class SubstitutableAtp:
    """One location's availability of a SKU plus what its substitutes cover.

    `substitute_available_equiv_each` is expressed in the requested SKU's
    equivalent EACH (each substitute contributes `available // ratio`), so the
    two figures add up into `total_available_equiv_each` without conversion.
    """

    dc_id: str
    sku_id: str
    direct_available_each: int
    substitute_available_equiv_each: int
    total_available_equiv_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "direct_available_each": self.direct_available_each,
            "substitute_available_equiv_each": self.substitute_available_equiv_each,
            "total_available_equiv_each": self.total_available_equiv_each,
        }


@dataclass(frozen=True)
class NetAtp:
    """One location's three inbound/demand echelons and the net figure they imply."""

    inbound_po_each: int
    in_transit_in_each: int
    backordered_each: int
    net_atp_each: int


def net_atp_each(
    available_each: int,
    inbound_po_each: int,
    in_transit_in_each: int,
    backordered_each: int,
) -> int:
    """Combine the four echelons into the net available-to-promise quantity.

    `reserved_each` is deliberately excluded: reserved stock has already left
    the `DC:<dc>:AVAILABLE` balance, so counting it again would double-count.
    """
    return available_each + inbound_po_each + in_transit_in_each - backordered_each


class AtpService:
    """Synthesizes one consistent availability snapshot without side effects."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        purchase_orders: PurchaseOrderBook,
        supplier_orders: SupplierPoBook,
        transfers: DcTransferBook,
        lots: LotBook,
        clock: BusinessClock,
        lifecycle: LifecycleService,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._purchase_orders = purchase_orders
        self._supplier_orders = supplier_orders
        self._transfers = transfers
        self._lots = lots
        self._clock = clock
        self._lifecycle = lifecycle

    def get_substitutable(self, draft: SubstitutableAtpDraft) -> SubstitutableAtp:
        """Report a SKU's direct and substitute-equivalent availability.

        Both figures come from the lifecycle service, which owns the rule that
        discontinued and frozen stock is untradable, so this read can never
        disagree with what a substitute-aware `submit_po` would allocate.
        """
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        direct_available_each = self._lifecycle.tradable_available_each(
            dc.dc_id, sku.sku_id
        )
        substitute_equiv_each = self._lifecycle.substitute_available_equiv_each(
            dc.dc_id, sku.sku_id
        )
        return SubstitutableAtp(
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            direct_available_each=direct_available_each,
            substitute_available_equiv_each=substitute_equiv_each,
            total_available_equiv_each=direct_available_each + substitute_equiv_each,
        )

    def get(self, draft: AtpQueryDraft) -> AtpSnapshot:
        """Return the availability of one registered `(dc_id, sku_id)` location.

        An omitted `as_of_date` falls back to the business clock, and stays
        unfiltered while the clock is unset.
        """
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        as_of_date = resolve_optional_as_of_date(self._clock, draft.as_of_date)
        lot_records = self._lots.lots_at(dc.dc_id, sku.sku_id)
        available_each = self._available_each(dc.dc_id, sku.sku_id, as_of_date)
        reserved_each = self._ledger.balance(dc_reserved_bucket(dc.dc_id), sku.sku_id)
        net = self._net_atp(dc.dc_id, sku.sku_id, available_each)
        return AtpSnapshot(
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            available_each=available_each,
            reserved_each=reserved_each,
            inbound_po_each=net.inbound_po_each,
            in_transit_in_each=net.in_transit_in_each,
            backordered_each=net.backordered_each,
            net_atp_each=net.net_atp_each,
            lots=_available_lot_rows(lot_records, as_of_date),
        )

    def get_cross_dock(self, draft: CrossDockAtpQueryDraft) -> CrossDockAtpSnapshot:
        """Return the dock-to-staging availability of one registered location.

        An omitted `as_of_date` falls back to the business clock, which must be
        set when no explicit date is given.
        """
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        as_of_date = resolve_as_of_date(self._clock, draft.as_of_date)
        available_each = self._available_each(dc.dc_id, sku.sku_id, as_of_date)
        net = self._net_atp(dc.dc_id, sku.sku_id, available_each)
        return CrossDockAtpSnapshot(
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            as_of_date=as_of_date,
            available_each=available_each,
            staged_each=self._ledger.balance(
                dc_outbound_staging_bucket(dc.dc_id), sku.sku_id
            ),
            inbound_dock_each=self._ledger.balance(
                dc_inbound_dock_bucket(dc.dc_id), sku.sku_id
            ),
            net_atp_each=net.net_atp_each,
        )

    # -- echelon reads -----------------------------------------------------
    def _available_each(
        self, dc_id: str, sku_id: str, as_of_date: str | None
    ) -> int:
        """Available EACH at a location, net of lots expired on `as_of_date`."""
        return self._ledger.balance(
            dc_available_bucket(dc_id), sku_id
        ) - _expired_available_each(self._lots.lots_at(dc_id, sku_id), as_of_date)

    def _net_atp(self, dc_id: str, sku_id: str, available_each: int) -> NetAtp:
        """Combine one location's four echelons into its net ATP figure."""
        inbound_po_each = self._inbound_po_each(dc_id, sku_id)
        in_transit_in_each = self._in_transit_in_each(dc_id, sku_id)
        backordered_each = self._backordered_each(dc_id, sku_id)
        return NetAtp(
            inbound_po_each=inbound_po_each,
            in_transit_in_each=in_transit_in_each,
            backordered_each=backordered_each,
            net_atp_each=net_atp_each(
                available_each=available_each,
                inbound_po_each=inbound_po_each,
                in_transit_in_each=in_transit_in_each,
                backordered_each=backordered_each,
            ),
        )

    def _inbound_po_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the still-outstanding EACH of supplier POs inbound to the location."""
        return self._supplier_orders.open_remaining_each(dc_id, sku_id)

    def _in_transit_in_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the EACH of inter-DC transfers still on the road toward the location."""
        return self._transfers.in_transit_to_each(dc_id, sku_id)

    def _backordered_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the backordered EACH of every PO at the DC, roots and children alike."""
        return self._purchase_orders.backordered_each(dc_id, sku_id)


def _counts_toward_availability(lot: Lot, as_of_date: str | None) -> bool:
    """Report whether a lot still counts as available on `as_of_date`.

    A recalled lot never counts again, so it is never shown as available. While
    the business clock is unset (`as_of_date is None`) every other lot counts,
    expired or not; with a date, the boundary rule owned by `lots.is_expired`
    decides.
    """
    if lot.status != LOT_STATUS_ACTIVE:
        return False
    return as_of_date is None or not is_expired(lot, as_of_date)


def _expired_available_each(lots: Sequence[Lot], as_of_date: str | None) -> int:
    """Total EACH still held by lots already expired on `as_of_date`."""
    return sum(
        lot.available_each
        for lot in lots
        if not _counts_toward_availability(lot, as_of_date)
    )


def _available_lot_rows(
    lots: Sequence[Lot], as_of_date: str | None
) -> tuple[AtpLot, ...]:
    """List the lots still holding available stock, earliest expiry first."""
    rows = [
        AtpLot(
            lot_id=lot.lot_id,
            expiry_date=lot.expiry_date,
            available_each=lot.available_each,
        )
        for lot in lots
        if lot.available_each > 0 and _counts_toward_availability(lot, as_of_date)
    ]
    return tuple(sorted(rows, key=lambda row: (row.expiry_date, row.lot_id)))
