"""Read-only query surface: PO paging, ledger paging, inventory roll-ups.

Every operation here is a read: nothing is mutated, and each figure is derived
from the books the owning services write to (`PurchaseOrderBook`, `StockLedger`,
`LotBook`, `RegionTransferBook` and `MasterData`), so a query can never disagree
with the state it reports. Paging is keyset-based — a cursor names the last row
handed out, never a count of rows matched — so `query_pos` keeps pointing at the
same place when new POs are inserted between two fetches, and
`export_ledger_paged` slices only the page it was asked for off the log.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from b2b_retail.errors import invalid_request
from b2b_retail.ledger import (
    IN_TRANSIT,
    Movement,
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from b2b_retail.lots import LotBook
from b2b_retail.master_data import MasterData
from b2b_retail.region_transfers import RegionTransferBook
from b2b_retail.replenishment import PurchaseOrder, PurchaseOrderBook

# The `query_pos` sort keys: every one is ascending and tie-breaks on `po_id`.
PO_SORT_PO_ID = "po_id"
PO_SORT_TOTAL_COST = "total_cost"
PO_SORT_KEYS: tuple[str, ...] = (PO_SORT_PO_ID, PO_SORT_TOTAL_COST)

# The `inventory_summary` grouping keys.
GROUP_BY_DC = "dc"
GROUP_BY_REGION = "region"
GROUP_BY_SKU = "sku"
GROUP_BY_LOT = "lot"
SUMMARY_GROUP_BY_KEYS: tuple[str, ...] = (
    GROUP_BY_DC,
    GROUP_BY_REGION,
    GROUP_BY_SKU,
    GROUP_BY_LOT,
)

# The page size both paged queries apply when the request omits `limit`.
DEFAULT_QUERY_LIMIT = 50

# A `total_cost` cursor joins its two key parts with this single separator.
CURSOR_FIELD_SEPARATOR = ":"

# Cursor segments are parsed strictly, mirroring the strict-int input rule.
_CURSOR_INT_TEXT = re.compile(r"-?[0-9]+")
_CURSOR_SEQ_TEXT = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class PoQueryDraft:
    """A shape-validated `query_pos` request, before any paging rule is applied."""

    store_id: str | None = None
    dc_id: str | None = None
    status: str | None = None
    sort_by: str = PO_SORT_PO_ID
    limit: int = DEFAULT_QUERY_LIMIT
    cursor: str | None = None


@dataclass(frozen=True)
class MovementQueryDraft:
    """A shape-validated `query_movements` request, before any paging rule.

    `op` is the movement-cause filter (requested as `cause_op`, because the
    request envelope's own `op` names the operation being run).
    """

    sku_id: str | None = None
    bucket: str | None = None
    op: str | None = None
    from_date: str | None = None
    to_date: str | None = None
    limit: int = DEFAULT_QUERY_LIMIT
    cursor: str | None = None


@dataclass(frozen=True)
class PoPage:
    """One page of POs plus the matched total and the cursor to resume from."""

    items: tuple[PurchaseOrder, ...]
    next_cursor: str | None
    total_matched: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [order.to_dict() for order in self.items],
            "next_cursor": self.next_cursor,
            "total_matched": self.total_matched,
        }


@dataclass(frozen=True)
class MovementPage:
    """One page of ledger movements, each paired with its 1-based `seq`."""

    items: tuple[tuple[int, Movement], ...]
    next_cursor: str | None
    total_matched: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [
                movement.query_dict(seq) for seq, movement in self.items
            ],
            "next_cursor": self.next_cursor,
            "total_matched": self.total_matched,
        }


@dataclass(frozen=True)
class LedgerExportPage:
    """One page of the ledger export, in `seq` order, plus the resume cursor."""

    items: tuple[Movement, ...]
    next_cursor: str | None
    total_movements: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "movements": [movement.to_dict() for movement in self.items],
            "next_cursor": self.next_cursor,
            "total_movements": self.total_movements,
        }


@dataclass(frozen=True)
class DcStockGroup:
    """One DC's stock position across every SKU (or one SKU)."""

    dc_id: str
    available_each: int
    reserved_each: int
    staged_each: int
    quarantine_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "staged_each": self.staged_each,
            "quarantine_each": self.quarantine_each,
        }


@dataclass(frozen=True)
class RegionStockGroup:
    """One region's DC stock plus the stock still moving to and from it."""

    region: str
    available_each: int
    reserved_each: int
    in_transit_inbound_each: int
    in_transit_outbound_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "in_transit_inbound_each": self.in_transit_inbound_each,
            "in_transit_outbound_each": self.in_transit_outbound_each,
        }


@dataclass(frozen=True)
class SkuStockGroup:
    """One SKU's position at the DCs, on the road and on store shelves."""

    sku_id: str
    dc_available_each: int
    dc_reserved_each: int
    in_transit_each: int
    store_on_hand_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "dc_available_each": self.dc_available_each,
            "dc_reserved_each": self.dc_reserved_each,
            "in_transit_each": self.in_transit_each,
            "store_on_hand_each": self.store_on_hand_each,
        }


@dataclass(frozen=True)
class LotStockGroup:
    """One lot's position breakdown, as the lot record itself tracks it."""

    lot_id: str
    dc_id: str
    sku_id: str
    status: str
    available_each: int
    reserved_each: int
    in_transit_each: int
    quarantined_each: int
    expired_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lot_id": self.lot_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "status": self.status,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "in_transit_each": self.in_transit_each,
            "quarantined_each": self.quarantined_each,
            "expired_each": self.expired_each,
        }


SummaryGroup = DcStockGroup | RegionStockGroup | SkuStockGroup | LotStockGroup


@dataclass(frozen=True)
class InventorySummary:
    """Every group of one `inventory_summary` roll-up, in its sort order."""

    group_by: str
    groups: tuple[SummaryGroup, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_by": self.group_by,
            "groups": [group.to_dict() for group in self.groups],
        }


class QueryService:
    """Answers the read queries over the very books their owners write.

    It holds no state of its own, so it can never fall out of step with the PO
    book, the ledger, the lot book, the region transfer book or the master data
    registry it reads.
    """

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        lots: LotBook,
        region_transfers: RegionTransferBook,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._orders = orders
        self._lots = lots
        self._region_transfers = region_transfers

    # -- purchase orders ---------------------------------------------------
    def query_pos(self, draft: PoQueryDraft) -> PoPage:
        """Page the POs matching every given filter, ordered by `sort_by`.

        `total_matched` counts every match before the cursor and `limit`; the
        keyset cursor resumes strictly after the sort key it names, so inserting
        a PO between two fetches never shifts a page.
        """
        after = _po_cursor_key(draft.sort_by, draft.cursor)
        matched = tuple(
            sorted(
                (
                    order
                    for order in self._orders.all_orders()
                    if _po_matches(order, draft)
                ),
                key=lambda order: _po_sort_key(order, draft.sort_by),
            )
        )
        remaining = (
            matched
            if after is None
            else tuple(
                order
                for order in matched
                if _po_sort_key(order, draft.sort_by) > after
            )
        )
        page = remaining[: draft.limit]
        return PoPage(
            items=page,
            next_cursor=(
                _po_cursor_of(page[-1], draft.sort_by)
                if len(remaining) > draft.limit
                else None
            ),
            total_matched=len(matched),
        )

    # -- ledger movements --------------------------------------------------
    def query_movements(self, draft: MovementQueryDraft) -> MovementPage:
        """Page the ledger movements matching every given filter, in `seq` order."""
        after_seq = _movement_cursor_seq(draft.cursor)
        matched = tuple(
            (seq, movement)
            for seq, movement in enumerate(self._ledger.entries(), start=1)
            if _movement_matches(movement, draft)
        )
        remaining = (
            matched
            if after_seq is None
            else tuple(entry for entry in matched if entry[0] > after_seq)
        )
        page = remaining[: draft.limit]
        return MovementPage(
            items=page,
            next_cursor=(
                str(page[-1][0]) if len(remaining) > draft.limit else None
            ),
            total_matched=len(matched),
        )

    # -- ledger export -----------------------------------------------------
    def export_ledger_paged(
        self, limit: int, cursor: str | None
    ) -> LedgerExportPage:
        """Page the full ledger export in `seq` order, one slice at a time.

        The cursor is the 1-based `seq` of the last movement handed out, so the
        page starts at that same offset and only `limit` movements are read off
        the ledger; `next_cursor` is reported only when more movements follow.
        """
        after_seq = _movement_cursor_seq(cursor)
        start = 0 if after_seq is None else after_seq
        total = self._ledger.movement_count()
        items = self._ledger.page(start, limit)
        returned = start + len(items)
        return LedgerExportPage(
            items=items,
            next_cursor=str(returned) if returned < total else None,
            total_movements=total,
        )

    # -- inventory roll-ups ------------------------------------------------
    def inventory_summary(
        self, group_by: str, sku_id: str | None = None
    ) -> InventorySummary:
        """Roll the stock books up by `group_by`, optionally for one SKU."""
        if sku_id is not None:
            self._master_data.require_sku(sku_id)
        builders: dict[str, Callable[[str | None], tuple[SummaryGroup, ...]]] = {
            GROUP_BY_DC: self._dc_groups,
            GROUP_BY_REGION: self._region_groups,
            GROUP_BY_SKU: self._sku_groups,
            GROUP_BY_LOT: self._lot_groups,
        }
        builder = builders.get(group_by)
        if builder is None:
            raise invalid_request(
                f"group_by must be one of: {', '.join(SUMMARY_GROUP_BY_KEYS)}."
            )
        return InventorySummary(group_by=group_by, groups=builder(sku_id))

    def _dc_groups(self, sku_id: str | None) -> tuple[SummaryGroup, ...]:
        """Report every registered DC's available/reserved/staged/quarantine."""
        return tuple(
            DcStockGroup(
                dc_id=dc.dc_id,
                available_each=self._ledger.bucket_total(
                    dc_available_bucket(dc.dc_id), sku_id
                ),
                reserved_each=self._ledger.bucket_total(
                    dc_reserved_bucket(dc.dc_id), sku_id
                ),
                staged_each=self._ledger.bucket_total(
                    dc_outbound_staging_bucket(dc.dc_id), sku_id
                ),
                quarantine_each=self._ledger.bucket_total(
                    dc_quarantine_bucket(dc.dc_id), sku_id
                ),
            )
            for dc in sorted(self._master_data.all_dcs(), key=lambda dc: dc.dc_id)
        )

    def _region_groups(self, sku_id: str | None) -> tuple[SummaryGroup, ...]:
        """Total each DC region's stock plus its active inter-region transit."""
        dcs = self._master_data.all_dcs()
        return tuple(
            RegionStockGroup(
                region=region,
                available_each=sum(
                    self._ledger.bucket_total(
                        dc_available_bucket(dc.dc_id), sku_id
                    )
                    for dc in dcs
                    if dc.region == region
                ),
                reserved_each=sum(
                    self._ledger.bucket_total(dc_reserved_bucket(dc.dc_id), sku_id)
                    for dc in dcs
                    if dc.region == region
                ),
                in_transit_inbound_each=self._region_transfers.in_transit_into_each(
                    region, sku_id
                ),
                in_transit_outbound_each=(
                    self._region_transfers.in_transit_out_of_each(region, sku_id)
                ),
            )
            for region in sorted({dc.region for dc in dcs})
        )

    def _sku_groups(self, sku_id: str | None) -> tuple[SummaryGroup, ...]:
        """Report every registered SKU's DC, transit and store-held stock."""
        dcs = self._master_data.all_dcs()
        stores = self._master_data.all_stores()
        return tuple(
            SkuStockGroup(
                sku_id=sku.sku_id,
                dc_available_each=sum(
                    self._ledger.balance(dc_available_bucket(dc.dc_id), sku.sku_id)
                    for dc in dcs
                ),
                dc_reserved_each=sum(
                    self._ledger.balance(dc_reserved_bucket(dc.dc_id), sku.sku_id)
                    for dc in dcs
                ),
                in_transit_each=self._ledger.balance(IN_TRANSIT, sku.sku_id),
                store_on_hand_each=sum(
                    self._ledger.balance(
                        store_on_hand_bucket(store.store_id), sku.sku_id
                    )
                    for store in stores
                ),
            )
            for sku in sorted(
                self._master_data.all_skus(), key=lambda sku: sku.sku_id
            )
            if sku_id is None or sku.sku_id == sku_id
        )

    def _lot_groups(self, sku_id: str | None) -> tuple[SummaryGroup, ...]:
        """Report every stored lot's position breakdown, sorted by `lot_id`."""
        return tuple(
            LotStockGroup(
                lot_id=lot.lot_id,
                dc_id=lot.dc_id,
                sku_id=lot.sku_id,
                status=lot.status,
                available_each=lot.available_each,
                reserved_each=lot.reserved_each,
                in_transit_each=lot.in_transit_each,
                quarantined_each=lot.quarantined_each,
                expired_each=lot.expired_each,
            )
            for lot in sorted(self._lots.all_lots(), key=lambda lot: lot.lot_id)
            if sku_id is None or lot.sku_id == sku_id
        )


def _po_matches(order: PurchaseOrder, draft: PoQueryDraft) -> bool:
    """Report whether a PO satisfies every filter the request named."""
    return (
        (draft.store_id is None or order.store_id == draft.store_id)
        and (draft.dc_id is None or order.dc_id == draft.dc_id)
        and (draft.status is None or order.status == draft.status)
    )


def _po_sort_key(order: PurchaseOrder, sort_by: str) -> tuple[Any, ...]:
    """Return a PO's sort key; every key ascends and tie-breaks on `po_id`."""
    if sort_by == PO_SORT_TOTAL_COST:
        return (order.total_cost, order.po_id)
    return (order.po_id,)


def _po_cursor_of(order: PurchaseOrder, sort_by: str) -> str:
    """Render the keyset cursor that resumes strictly after `order`."""
    if sort_by == PO_SORT_TOTAL_COST:
        return f"{order.total_cost}{CURSOR_FIELD_SEPARATOR}{order.po_id}"
    return order.po_id


def _po_cursor_key(sort_by: str, cursor: str | None) -> tuple[Any, ...] | None:
    """Parse a PO cursor into the sort key it resumes strictly after."""
    if cursor is None:
        return None
    if sort_by != PO_SORT_TOTAL_COST:
        return (cursor,)
    cost_text, separator, po_id = cursor.partition(CURSOR_FIELD_SEPARATOR)
    if not separator or not po_id:
        raise invalid_request(
            f"cursor must be '<total_cost>{CURSOR_FIELD_SEPARATOR}<po_id>' "
            f"when sort_by is {PO_SORT_TOTAL_COST}."
        )
    return (_cursor_int(cost_text, _CURSOR_INT_TEXT), po_id)


def _movement_cursor_seq(cursor: str | None) -> int | None:
    """Parse a movement cursor into the last returned 1-based `seq`."""
    if cursor is None:
        return None
    return _cursor_int(cursor, _CURSOR_SEQ_TEXT)


def _cursor_int(text: str, pattern: re.Pattern[str]) -> int:
    """Parse one cursor segment strictly, rejecting anything that is not an int."""
    if not pattern.fullmatch(text):
        raise invalid_request(f"cursor '{text}' is malformed.")
    return int(text)


def _movement_matches(movement: Movement, draft: MovementQueryDraft) -> bool:
    """Report whether a movement satisfies every filter the request named."""
    return (
        (draft.sku_id is None or movement.sku_id == draft.sku_id)
        and (
            draft.bucket is None
            or draft.bucket in (movement.from_bucket, movement.to_bucket)
        )
        and (draft.op is None or movement.cause.op == draft.op)
        and _occurred_within(movement, draft.from_date, draft.to_date)
    )


def _occurred_within(
    movement: Movement, from_date: str | None, to_date: str | None
) -> bool:
    """Report whether a movement's business date falls inside an inclusive window.

    A movement with no business timestamp belongs to no date, so it never
    matches a date filter, however open the window is.
    """
    if from_date is None and to_date is None:
        return True
    occurred_at = movement.occurred_at
    if occurred_at is None:
        return False
    if from_date is not None and occurred_at < from_date:
        return False
    if to_date is not None and occurred_at > to_date:
        return False
    return True
