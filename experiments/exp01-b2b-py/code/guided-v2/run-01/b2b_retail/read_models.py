"""Read-only query & read-model projections over the system's owned state.

Five strictly read-only operations live here; none of them mutates a registry,
the ledger or any balance, and none appears in the authorization policy table
(any valid actor, or none at all, may call them):

* ``query_pos`` -- keyset-paginated listing of stored purchase orders, filtered
  by ``store_id`` / ``dc_id`` / ``status`` and ordered by ``po_id`` or by
  ``(total_cost, po_id)``;
* ``query_movements`` -- keyset-paginated listing of ledger movements, filtered
  by SKU, bucket (either side), causing operation and inclusive date range and
  ordered by the 1-based ledger sequence;
* ``inventory_summary`` -- deterministic stock aggregation grouped by DC,
  region, SKU or lot;
* ``export_ledger_paged`` -- sequence-ordered page of the ledger's movements,
  sliced out of the log without copying it;
* ``get_system_stats`` -- O(1) snapshot of the system's entity and log counts.

Each query only reads through the owning registry's public read accessor
(``PurchaseOrderBook``, ``StockLedger``, ``MasterDataCatalog``, ``LotBook``,
``RegionTransferBook``, ``EventOutbox``) and returns a fresh immutable page or
dict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .errors import DomainError
from .ledger import (
    IN_TRANSIT_BUCKET,
    SequencedMovement,
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_quarantine_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .lots import Lot, LotBook
from .master_data import MasterDataCatalog
from .models import Movement
from .outbox import EventOutbox
from .purchase_orders import PurchaseOrder, PurchaseOrderBook
from .region_transfers import RegionTransfer, RegionTransferBook
from .validation import (
    optional_choice,
    optional_int,
    optional_iso_date,
    optional_non_empty_str,
    require_choice,
    require_int,
)

#: Default page size of both paged queries when the request omits ``limit``.
DEFAULT_QUERY_LIMIT = 50

#: The sort fields ``query_pos`` accepts.
PO_SORT_FIELDS: tuple[str, ...] = ("po_id", "total_cost")

#: The grouping dimensions ``inventory_summary`` accepts.
SUMMARY_GROUP_BYS: tuple[str, ...] = ("dc", "region", "sku", "lot")

_DIGITS_PATTERN = re.compile(r"[0-9]+")
_COST_CURSOR_PATTERN = re.compile(r"([0-9]+):(.+)")


# -- shared parsing helpers ----------------------------------------------


def _parse_limit(request: dict[str, Any]) -> int:
    """Return the request's strict-int ``limit`` (>= 1), defaulting to 50."""
    limit = optional_int(request, "limit", minimum=1)
    return DEFAULT_QUERY_LIMIT if limit is None else limit


def _parse_decimal_int(text: str, label: str) -> int:
    """Return the non-negative integer spelled by the ASCII digits ``text``."""
    try:
        return int(text)
    except ValueError:
        raise DomainError(
            "VALIDATION", f"'{label}' is not a usable integer cursor."
        ) from None


# -- purchase-order query ------------------------------------------------


@dataclass(frozen=True)
class PoCursor:
    """The sort key of the last item of a previous ``query_pos`` page.

    ``total_cost`` is ``None`` when paging by ``po_id`` (the key is then just
    ``po_id``); it carries the last returned order's ``total_cost`` when paging
    by ``total_cost``, where the ``po_id`` is the ascending tie-breaker.
    """

    po_id: str
    total_cost: int | None = None

    @property
    def key(self) -> tuple[Any, ...]:
        """Return the ascending sort key this cursor stands for."""
        if self.total_cost is None:
            return (self.po_id,)
        return (self.total_cost, self.po_id)


@dataclass(frozen=True)
class PoQuery:
    """Validated ``query_pos`` request: filters, sort field, page and cursor."""

    store_id: str | None
    dc_id: str | None
    status: str | None
    sort_by: str
    limit: int
    cursor: PoCursor | None


@dataclass(frozen=True)
class PoPage:
    """One ``query_pos`` page plus the next keyset cursor and the match count."""

    orders: tuple[PurchaseOrder, ...]
    next_cursor: str | None
    total_matched: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": [order.as_dict() for order in self.orders],
            "next_cursor": self.next_cursor,
            "total_matched": self.total_matched,
        }


def po_sort_key(order: PurchaseOrder, sort_by: str) -> tuple[Any, ...]:
    """Return the ascending sort key of ``order`` under ``sort_by``.

    Sorting by ``total_cost`` always tie-breaks by ascending ``po_id``.
    """
    if sort_by == "total_cost":
        return (order.total_cost, order.po_id)
    return (order.po_id,)


def _po_cursor_text(order: PurchaseOrder, sort_by: str) -> str:
    """Return the keyset cursor text of ``order`` under ``sort_by``."""
    if sort_by == "total_cost":
        return f"{order.total_cost}:{order.po_id}"
    return order.po_id


def _parse_po_cursor(value: Any, sort_by: str) -> PoCursor | None:
    """Validate ``cursor`` against ``sort_by``; ``None`` when not supplied."""
    if value is None:
        return None
    if type(value) is not str or not value.strip():
        raise DomainError(
            "VALIDATION", "'cursor' must be a non-empty cursor string."
        )
    if sort_by != "total_cost":
        return PoCursor(po_id=value)
    match = _COST_CURSOR_PATTERN.fullmatch(value)
    if match is None:
        raise DomainError(
            "VALIDATION",
            "'cursor' must be '<total_cost>:<po_id>' when sorting by "
            "'total_cost'.",
        )
    return PoCursor(
        po_id=match.group(2),
        total_cost=_parse_decimal_int(match.group(1), "cursor"),
    )


def _po_matches(order: PurchaseOrder, query: PoQuery) -> bool:
    """Return True when ``order`` passes every filter of ``query``."""
    if query.store_id is not None and order.store_id != query.store_id:
        return False
    if query.dc_id is not None and order.dc_id != query.dc_id:
        return False
    if query.status is not None and order.status != query.status:
        return False
    return True


def parse_po_query(request: dict[str, Any]) -> PoQuery:
    """Validate the filters, sort field, page size and cursor of ``query_pos``."""
    sort_by = optional_choice(request, "sort_by", PO_SORT_FIELDS) or "po_id"
    return PoQuery(
        store_id=optional_non_empty_str(request, "store_id"),
        dc_id=optional_non_empty_str(request, "dc_id"),
        status=optional_non_empty_str(request, "status"),
        sort_by=sort_by,
        limit=_parse_limit(request),
        cursor=_parse_po_cursor(request.get("cursor"), sort_by),
    )


class PurchaseOrderQueryService:
    """Read-only keyset-paginated listing of the stored purchase orders."""

    def __init__(self, orders: PurchaseOrderBook) -> None:
        self._orders = orders

    def query(self, query: PoQuery) -> PoPage:
        """Return one page of matching orders, ordered by ``query.sort_by``."""
        matched = [
            order
            for order in self._orders.orders()
            if _po_matches(order, query)
        ]
        total_matched = len(matched)
        matched.sort(key=lambda order: po_sort_key(order, query.sort_by))
        if query.cursor is not None:
            after = query.cursor.key
            matched = [
                order
                for order in matched
                if po_sort_key(order, query.sort_by) > after
            ]
        page = tuple(matched[: query.limit])
        next_cursor = (
            _po_cursor_text(page[-1], query.sort_by)
            if page and len(matched) > len(page)
            else None
        )
        return PoPage(
            orders=page, next_cursor=next_cursor, total_matched=total_matched
        )


# -- ledger movement query -----------------------------------------------


@dataclass(frozen=True)
class MovementQuery:
    """Validated ``query_movements`` request: filters, page and sequence cursor."""

    sku_id: str | None
    bucket: str | None
    cause_op: str | None
    from_date: str | None
    to_date: str | None
    limit: int
    after_seq: int | None


@dataclass(frozen=True)
class MovementPage:
    """One ``query_movements`` page plus the next sequence cursor and count."""

    entries: tuple[SequencedMovement, ...]
    next_cursor: str | None
    total_matched: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": [_movement_item(entry) for entry in self.entries],
            "next_cursor": self.next_cursor,
            "total_matched": self.total_matched,
        }


def _movement_item(entry: SequencedMovement) -> dict[str, Any]:
    """Return one movement in the exact ``query_movements`` item schema."""
    movement = entry.movement
    return {
        "seq": entry.seq,
        "movement_id": movement.movement_id,
        "from_bucket": movement.from_bucket,
        "to_bucket": movement.to_bucket,
        "sku_id": movement.sku_id,
        "quantity_each": movement.quantity_each,
        "occurred_at": movement.occurred_at,
        "op": movement.cause_ref.op,
    }


def _parse_seq_cursor(value: Any) -> int | None:
    """Validate the ``query_movements`` cursor: a ledger sequence as text."""
    if value is None:
        return None
    if type(value) is not str or _DIGITS_PATTERN.fullmatch(value) is None:
        raise DomainError(
            "VALIDATION",
            "'cursor' must be the string form of a ledger sequence number.",
        )
    return _parse_decimal_int(value, "cursor")


def _movement_matches(entry: SequencedMovement, query: MovementQuery) -> bool:
    """Return True when ``entry`` passes every filter of ``query``.

    A movement without an ``occurred_at`` never matches a date filter.
    """
    movement = entry.movement
    if query.sku_id is not None and movement.sku_id != query.sku_id:
        return False
    if query.bucket is not None and query.bucket not in (
        movement.from_bucket,
        movement.to_bucket,
    ):
        return False
    if query.cause_op is not None and movement.cause_ref.op != query.cause_op:
        return False
    if query.from_date is not None and (
        movement.occurred_at is None
        or movement.occurred_at < query.from_date
    ):
        return False
    if query.to_date is not None and (
        movement.occurred_at is None
        or movement.occurred_at > query.to_date
    ):
        return False
    return True


def parse_movement_query(request: dict[str, Any]) -> MovementQuery:
    """Validate the filters, page size and sequence cursor of ``query_movements``.

    The operation-name filter is ``cause_op``: ``op`` is reserved for the
    request envelope.
    """
    return MovementQuery(
        sku_id=optional_non_empty_str(request, "sku_id"),
        bucket=optional_non_empty_str(request, "bucket"),
        cause_op=optional_non_empty_str(request, "cause_op"),
        from_date=optional_iso_date(request, "from_date"),
        to_date=optional_iso_date(request, "to_date"),
        limit=_parse_limit(request),
        after_seq=_parse_seq_cursor(request.get("cursor")),
    )


class MovementQueryService:
    """Read-only keyset-paginated listing of the ledger's movements."""

    def __init__(self, ledger: StockLedger) -> None:
        self._ledger = ledger

    def query(self, query: MovementQuery) -> MovementPage:
        """Return one page of matching movements in ascending ``seq`` order."""
        matched = [
            entry
            for entry in self._ledger.sequenced_movements()
            if _movement_matches(entry, query)
        ]
        total_matched = len(matched)
        if query.after_seq is not None:
            matched = [
                entry for entry in matched if entry.seq > query.after_seq
            ]
        page = tuple(matched[: query.limit])
        next_cursor = (
            str(page[-1].seq) if page and len(matched) > len(page) else None
        )
        return MovementPage(
            entries=page, next_cursor=next_cursor, total_matched=total_matched
        )


# -- paged ledger export -------------------------------------------------


@dataclass(frozen=True)
class LedgerExportQuery:
    """Validated ``export_ledger_paged`` request: page size and sequence cursor."""

    limit: int
    after_seq: int


@dataclass(frozen=True)
class LedgerExportPage:
    """One ``export_ledger_paged`` page plus the next sequence cursor."""

    movements: tuple[Movement, ...]
    next_cursor: str | None
    total_movements: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "movements": [movement.as_dict() for movement in self.movements],
            "next_cursor": self.next_cursor,
            "total_movements": self.total_movements,
        }


def parse_ledger_export_query(request: dict[str, Any]) -> LedgerExportQuery:
    """Validate ``limit`` (strict ``int >= 1``) and the optional sequence ``cursor``.

    ``cursor`` is the string form of the last returned 1-based sequence number
    (``"0"`` starts from the beginning); anything but ASCII digits, including a
    negative number, is ``VALIDATION``.
    """
    limit = require_int(request, "limit", minimum=1)
    cursor = _parse_seq_cursor(request.get("cursor"))
    return LedgerExportQuery(
        limit=limit, after_seq=0 if cursor is None else cursor
    )


class LedgerExportService:
    """Read-only paged export of the ledger's movements, in sequence order."""

    def __init__(self, ledger: StockLedger) -> None:
        self._ledger = ledger

    def page(self, query: LedgerExportQuery) -> LedgerExportPage:
        """Return one page of movements after ``query.after_seq``.

        Only the requested page is sliced out of the log, so the cost depends
        on ``query.limit`` and not on how many movements the ledger holds.
        """
        movements = self._ledger.movements_after(query.after_seq, query.limit)
        total_movements = self._ledger.movement_count
        last_seq = query.after_seq + len(movements)
        next_cursor = (
            str(last_seq)
            if movements and last_seq < total_movements
            else None
        )
        return LedgerExportPage(
            movements=movements,
            next_cursor=next_cursor,
            total_movements=total_movements,
        )


# -- inventory summary ---------------------------------------------------


@dataclass(frozen=True)
class InventorySummaryQuery:
    """Validated ``inventory_summary`` request: a grouping and an optional SKU."""

    group_by: str
    sku_id: str | None


def parse_inventory_summary_query(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> InventorySummaryQuery:
    """Validate ``group_by`` and the optional ``sku_id`` (must be registered)."""
    group_by = require_choice(request, "group_by", SUMMARY_GROUP_BYS)
    sku_id = optional_non_empty_str(request, "sku_id")
    if sku_id is not None:
        sku_id = catalog.get_sku(sku_id).sku_id
    return InventorySummaryQuery(group_by=group_by, sku_id=sku_id)


class InventorySummaryService:
    """Read-only stock aggregation grouped by DC, region, SKU or lot.

    Every grouping enumerates its registered dimension in ascending order
    (``dc_id``, ``region``, ``sku_id`` or ``lot_id``) so the reported ``groups``
    are deterministic; an optional ``sku_id`` narrows every balance and lot to
    that one SKU.
    """

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        lots: LotBook,
        region_transfers: RegionTransferBook,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._lots = lots
        self._region_transfers = region_transfers
        self._builders: dict[
            str, Callable[[str | None], list[dict[str, Any]]]
        ] = {
            "dc": self._dc_groups,
            "region": self._region_groups,
            "sku": self._sku_groups,
            "lot": self._lot_groups,
        }

    def summary(self, query: InventorySummaryQuery) -> dict[str, Any]:
        """Return the report of ``query.group_by`` with its sorted groups."""
        return {
            "group_by": query.group_by,
            "groups": self._builders[query.group_by](query.sku_id),
        }

    # -- group builders -------------------------------------------------

    def _dc_groups(self, sku_id: str | None) -> list[dict[str, Any]]:
        """Report each DC's available, reserved, staged and quarantined EACH."""
        dcs = sorted(self._catalog.all_dcs(), key=lambda dc: dc.dc_id)
        return [
            {
                "dc_id": dc.dc_id,
                "available_each": self._bucket_total(
                    dc_available_bucket(dc.dc_id), sku_id
                ),
                "reserved_each": self._bucket_total(
                    dc_reserved_bucket(dc.dc_id), sku_id
                ),
                "staged_each": self._bucket_total(
                    dc_outbound_staging_bucket(dc.dc_id), sku_id
                ),
                "quarantine_each": self._bucket_total(
                    dc_quarantine_bucket(dc.dc_id), sku_id
                ),
            }
            for dc in dcs
        ]

    def _region_groups(self, sku_id: str | None) -> list[dict[str, Any]]:
        """Report each region's DC balances plus its active region transfers."""
        regions = self._regions()
        transfers = self._region_transfers.active_transfers()
        groups: list[dict[str, Any]] = []
        for region in sorted(regions):
            dc_ids = regions[region]
            groups.append(
                {
                    "region": region,
                    "available_each": sum(
                        self._bucket_total(dc_available_bucket(dc_id), sku_id)
                        for dc_id in dc_ids
                    ),
                    "reserved_each": sum(
                        self._bucket_total(dc_reserved_bucket(dc_id), sku_id)
                        for dc_id in dc_ids
                    ),
                    "in_transit_inbound_each": self._region_transit_each(
                        transfers, sku_id, dc_ids, inbound=True
                    ),
                    "in_transit_outbound_each": self._region_transit_each(
                        transfers, sku_id, dc_ids, inbound=False
                    ),
                }
            )
        return groups

    def _sku_groups(self, sku_id: str | None) -> list[dict[str, Any]]:
        """Report each SKU's DC, in-transit and store on-hand EACH."""
        dc_ids = [dc.dc_id for dc in self._catalog.all_dcs()]
        store_ids = [store.store_id for store in self._catalog.all_stores()]
        skus = sorted(self._catalog.all_skus(), key=lambda sku: sku.sku_id)
        return [
            {
                "sku_id": sku.sku_id,
                "dc_available_each": sum(
                    self._ledger.balance(dc_available_bucket(dc_id), sku.sku_id)
                    for dc_id in dc_ids
                ),
                "dc_reserved_each": sum(
                    self._ledger.balance(dc_reserved_bucket(dc_id), sku.sku_id)
                    for dc_id in dc_ids
                ),
                "in_transit_each": self._ledger.balance(
                    IN_TRANSIT_BUCKET, sku.sku_id
                ),
                "store_on_hand_each": sum(
                    self._ledger.balance(
                        store_on_hand_bucket(store_id), sku.sku_id
                    )
                    for store_id in store_ids
                ),
            }
            for sku in skus
            if sku_id is None or sku.sku_id == sku_id
        ]

    def _lot_groups(self, sku_id: str | None) -> list[dict[str, Any]]:
        """Report each lot's lifecycle quantities, in ascending ``lot_id``."""
        lots = sorted(self._lots.all_lots(), key=lambda lot: lot.lot_id)
        return [
            _lot_group(lot)
            for lot in lots
            if sku_id is None or lot.sku_id == sku_id
        ]

    # -- rules ----------------------------------------------------------

    def _bucket_total(self, bucket: str, sku_id: str | None) -> int:
        """Return ``bucket``'s EACH total for one SKU, or across every SKU."""
        if sku_id is not None:
            return self._ledger.balance(bucket, sku_id)
        return self._ledger.bucket_total(bucket)

    def _regions(self) -> dict[str, tuple[str, ...]]:
        """Map each registered DC region to its DC ids, in registration order."""
        regions: dict[str, list[str]] = {}
        for dc in self._catalog.all_dcs():
            regions.setdefault(dc.region, []).append(dc.dc_id)
        return {region: tuple(dc_ids) for region, dc_ids in regions.items()}

    def _region_transit_each(
        self,
        transfers: tuple[RegionTransfer, ...],
        sku_id: str | None,
        dc_ids: tuple[str, ...],
        *,
        inbound: bool,
    ) -> int:
        """Sum the active region transfers arriving at (or leaving) ``dc_ids``."""
        return sum(
            transfer.quantity_each
            for transfer in transfers
            if (transfer.to_dc_id if inbound else transfer.from_dc_id) in dc_ids
            and (sku_id is None or transfer.sku_id == sku_id)
        )


def _lot_group(lot: Lot) -> dict[str, Any]:
    """Return one lot in the exact ``inventory_summary`` lot-group schema."""
    return {
        "lot_id": lot.lot_id,
        "dc_id": lot.dc_id,
        "sku_id": lot.sku_id,
        "status": lot.status,
        "available_each": lot.available_each,
        "reserved_each": lot.reserved_each,
        "in_transit_each": lot.in_transit_each,
        "quarantined_each": lot.quarantined_each,
        "expired_each": lot.expired_each,
    }


# -- system stats --------------------------------------------------------


@dataclass(frozen=True)
class SystemStats:
    """The entity and log counts of one system instance."""

    stores_count: int
    dcs_count: int
    skus_count: int
    pos_count: int
    movements_count: int
    outbox_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "stores_count": self.stores_count,
            "dcs_count": self.dcs_count,
            "skus_count": self.skus_count,
            "pos_count": self.pos_count,
            "movements_count": self.movements_count,
            "outbox_count": self.outbox_count,
        }


class SystemStatsService:
    """Read-only snapshot of every entity and log count, each read in O(1)."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        orders: PurchaseOrderBook,
        ledger: StockLedger,
        outbox: EventOutbox,
    ) -> None:
        self._catalog = catalog
        self._orders = orders
        self._ledger = ledger
        self._outbox = outbox

    def snapshot(self) -> SystemStats:
        """Return the current counts of the catalog, the PO book and both logs."""
        return SystemStats(
            stores_count=self._catalog.store_count,
            dcs_count=self._catalog.dc_count,
            skus_count=self._catalog.sku_count,
            pos_count=self._orders.order_count,
            movements_count=self._ledger.movement_count,
            outbox_count=self._outbox.last_seq,
        )
