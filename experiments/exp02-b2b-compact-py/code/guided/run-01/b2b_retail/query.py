"""Read-model queries: PO search, movement history, and inventory summaries.

Every operation here is a pure read built from other modules' public accessors;
no query mutates a balance, PO, lot, transfer, or outbox event.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .dates import optional_iso_date
from .ledger import (
    IN_TRANSIT,
    Movement,
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_quarantine_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from .lots import LotRegistry
from .master_data import MasterData
from .region_transfers import RegionTransferService
from .replenishment import PurchaseOrder, ReplenishmentService
from .validation import (
    int_field,
    optional_choice,
    optional_text,
    require_choice,
    require_sequence_cursor,
    require_text,
)

SORT_BY_PO_ID = "po_id"
SORT_BY_TOTAL_COST = "total_cost"
PO_SORT_FIELDS: tuple[str, ...] = (SORT_BY_PO_ID, SORT_BY_TOTAL_COST)
DEFAULT_QUERY_LIMIT = 50

GROUP_BY_DC = "dc"
GROUP_BY_REGION = "region"
GROUP_BY_SKU = "sku"
GROUP_BY_LOT = "lot"
SUMMARY_GROUP_FIELDS: tuple[str, ...] = (
    GROUP_BY_DC,
    GROUP_BY_REGION,
    GROUP_BY_SKU,
    GROUP_BY_LOT,
)

# The `<total_cost>` half of a cost keyset cursor: a non-negative decimal string.
_CURSOR_COST_PATTERN = re.compile(r"[0-9]+")


@dataclass(frozen=True)
class PoFilter:
    """The optional `query_pos` equality predicates, ANDed together."""

    store_id: str | None = None
    dc_id: str | None = None
    status: str | None = None

    def matches(self, order: PurchaseOrder) -> bool:
        return (
            (self.store_id is None or order.store_id == self.store_id)
            and (self.dc_id is None or order.dc_id == self.dc_id)
            and (self.status is None or order.status == self.status)
        )


@dataclass(frozen=True)
class MovementFilter:
    """The optional `query_movements` predicates, ANDed together."""

    sku_id: str | None = None
    bucket: str | None = None
    cause_op: str | None = None
    from_date: str | None = None
    to_date: str | None = None

    def matches(self, movement: Movement) -> bool:
        if self.sku_id is not None and movement.sku_id != self.sku_id:
            return False
        if self.bucket is not None and self.bucket not in (
            movement.from_bucket,
            movement.to_bucket,
        ):
            return False
        if self.cause_op is not None and movement.cause_ref.op != self.cause_op:
            return False
        if self.from_date is None and self.to_date is None:
            return True
        # Undated movements never match a date filter.
        occurred_at = movement.occurred_at
        if occurred_at is None:
            return False
        if self.from_date is not None and occurred_at < self.from_date:
            return False
        if self.to_date is not None and occurred_at > self.to_date:
            return False
        return True


def _parse_po_cursor(sort_by: str, cursor: str) -> tuple[int, str] | str:
    """Parse the keyset cursor that belongs to `sort_by`.

    A `po_id` sort pages on the last `po_id`; a `total_cost` sort pages on the
    `"<total_cost>:<po_id>"` pair, so both stay stable under new insertions.
    """
    if sort_by == SORT_BY_TOTAL_COST:
        text = require_text(cursor, "cursor")
        cost_text, separator, po_id = text.partition(":")
        if (
            not separator
            or _CURSOR_COST_PATTERN.fullmatch(cost_text) is None
            or not po_id.strip()
        ):
            raise DomainError(
                ERROR_VALIDATION, "'cursor' must be '<total_cost>:<po_id>'."
            )
        return int(cost_text), po_id.strip()
    return require_text(cursor, "cursor")


def _format_po_cursor(order: PurchaseOrder, sort_by: str) -> str:
    """The keyset cursor of one returned PO under `sort_by`."""
    if sort_by == SORT_BY_TOTAL_COST:
        return f"{order.total_cost}:{order.po_id}"
    return order.po_id


def _movement_item(seq: int, movement: Movement) -> dict[str, Any]:
    """One `query_movements` row: the movement plus its 1-based ledger sequence."""
    return {
        "seq": seq,
        "movement_id": movement.movement_id,
        "from_bucket": movement.from_bucket,
        "to_bucket": movement.to_bucket,
        "sku_id": movement.sku_id,
        "quantity_each": movement.quantity_each,
        "occurred_at": movement.occurred_at,
        "op": movement.cause_ref.op,
    }


class QueryService:
    """Read-only queries over POs, ledger movements, and inventory positions."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        replenishment: ReplenishmentService,
        ledger: StockLedger,
        lots: LotRegistry,
        transfers: RegionTransferService,
    ) -> None:
        self._master = master_data
        self._replenishment = replenishment
        self._ledger = ledger
        self._lots = lots
        self._transfers = transfers

    # --- purchase orders --------------------------------------------------

    def query_pos(
        self,
        *,
        filters: PoFilter,
        sort_by: str,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        """Keyset-paginated PO search, ascending, always tie-broken by `po_id`."""
        matched = [
            order for order in self._replenishment.orders() if filters.matches(order)
        ]
        total_matched = len(matched)
        matched.sort(key=_po_sort_key(sort_by))
        remaining = _after_po_cursor(matched, sort_by=sort_by, cursor=cursor)
        page = remaining[:limit]
        next_cursor = (
            _format_po_cursor(page[-1], sort_by)
            if page and len(remaining) > limit
            else None
        )
        return {
            "items": [order.to_dict() for order in page],
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    # --- ledger movements -------------------------------------------------

    def query_movements(
        self,
        *,
        filters: MovementFilter,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        """Movements matching `filters` in ascending 1-based sequence order."""
        after_seq = 0 if cursor is None else require_sequence_cursor(cursor, "cursor")
        total_matched = 0
        items: list[dict[str, Any]] = []
        last_seq: int | None = None
        has_more = False
        for seq, movement in self._ledger.iter_movements():
            if not filters.matches(movement):
                continue
            total_matched += 1
            if seq <= after_seq:
                continue
            if len(items) == limit:
                has_more = True
                continue
            items.append(_movement_item(seq, movement))
            last_seq = seq
        next_cursor = str(last_seq) if has_more and last_seq is not None else None
        return {
            "items": items,
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    # --- inventory summaries ----------------------------------------------

    def inventory_summary(
        self, *, group_by: str, sku_id: str | None
    ) -> dict[str, Any]:
        """Deterministically sorted inventory groups for one `group_by` dimension."""
        builders: dict[str, Callable[[str | None], list[dict[str, Any]]]] = {
            GROUP_BY_DC: self._groups_by_dc,
            GROUP_BY_REGION: self._groups_by_region,
            GROUP_BY_SKU: self._groups_by_sku,
            GROUP_BY_LOT: self._groups_by_lot,
        }
        builder = builders.get(group_by)
        if builder is None:
            raise DomainError(
                ERROR_VALIDATION,
                f"'group_by' must be one of {list(SUMMARY_GROUP_FIELDS)}.",
            )
        resolved_sku = (
            self._master.require_sku(sku_id).sku_id if sku_id is not None else None
        )
        return {"group_by": group_by, "groups": builder(resolved_sku)}

    def _groups_by_dc(self, sku_id: str | None) -> list[dict[str, Any]]:
        return [
            {
                "dc_id": dc.dc_id,
                "available_each": self._bucket_each(
                    dc_available_bucket(dc.dc_id), sku_id
                ),
                "reserved_each": self._bucket_each(
                    dc_reserved_bucket(dc.dc_id), sku_id
                ),
                "staged_each": self._bucket_each(
                    dc_outbound_staging_bucket(dc.dc_id), sku_id
                ),
                "quarantine_each": self._bucket_each(
                    dc_quarantine_bucket(dc.dc_id), sku_id
                ),
            }
            for dc in self._master.dcs()
        ]

    def _groups_by_region(self, sku_id: str | None) -> list[dict[str, Any]]:
        dcs = self._master.dcs()
        transfers = tuple(
            transfer
            for transfer in self._transfers.active_in_transit()
            if sku_id is None or transfer.sku_id == sku_id
        )
        groups: list[dict[str, Any]] = []
        for region in sorted({dc.region for dc in dcs}):
            region_dcs = [dc for dc in dcs if dc.region == region]
            dc_ids = frozenset(dc.dc_id for dc in region_dcs)
            groups.append(
                {
                    "region": region,
                    "available_each": sum(
                        self._bucket_each(dc_available_bucket(dc.dc_id), sku_id)
                        for dc in region_dcs
                    ),
                    "reserved_each": sum(
                        self._bucket_each(dc_reserved_bucket(dc.dc_id), sku_id)
                        for dc in region_dcs
                    ),
                    "in_transit_inbound_each": sum(
                        transfer.quantity_each
                        for transfer in transfers
                        if transfer.to_dc_id in dc_ids
                    ),
                    "in_transit_outbound_each": sum(
                        transfer.quantity_each
                        for transfer in transfers
                        if transfer.from_dc_id in dc_ids
                    ),
                }
            )
        return groups

    def _groups_by_sku(self, sku_id: str | None) -> list[dict[str, Any]]:
        skus = self._master.skus()
        if sku_id is not None:
            skus = tuple(sku for sku in skus if sku.sku_id == sku_id)
        dcs = self._master.dcs()
        stores = self._master.stores()
        return [
            {
                "sku_id": sku.sku_id,
                "dc_available_each": sum(
                    self._ledger.balance(dc_available_bucket(dc.dc_id), sku.sku_id)
                    for dc in dcs
                ),
                "dc_reserved_each": sum(
                    self._ledger.balance(dc_reserved_bucket(dc.dc_id), sku.sku_id)
                    for dc in dcs
                ),
                "in_transit_each": self._ledger.balance(IN_TRANSIT, sku.sku_id),
                "store_on_hand_each": sum(
                    self._ledger.balance(
                        store_on_hand_bucket(store.store_id), sku.sku_id
                    )
                    for store in stores
                ),
            }
            for sku in skus
        ]

    def _groups_by_lot(self, sku_id: str | None) -> list[dict[str, Any]]:
        lots = self._lots.all_lots()
        if sku_id is not None:
            lots = tuple(lot for lot in lots if lot.sku_id == sku_id)
        return [
            {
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
            for lot in lots
        ]

    def _bucket_each(self, bucket: str, sku_id: str | None) -> int:
        """Materialized EACH in `bucket` for one SKU, or across every SKU."""
        if sku_id is None:
            return self._ledger.bucket_total(bucket)
        return self._ledger.balance(bucket, sku_id)


def _po_sort_key(sort_by: str) -> Callable[[PurchaseOrder], Any]:
    """Ascending sort key for `sort_by`, always tie-broken by ascending `po_id`."""
    if sort_by == SORT_BY_TOTAL_COST:
        return lambda order: (order.total_cost, order.po_id)
    return lambda order: order.po_id


def _after_po_cursor(
    orders: list[PurchaseOrder], *, sort_by: str, cursor: str | None
) -> list[PurchaseOrder]:
    """Keep only orders strictly after `cursor` in `sort_by` order."""
    if cursor is None:
        return orders
    parsed = _parse_po_cursor(sort_by, cursor)
    if isinstance(parsed, tuple):
        cost, po_id = parsed
        return [
            order for order in orders if (order.total_cost, order.po_id) > (cost, po_id)
        ]
    return [order for order in orders if order.po_id > parsed]


# --- operation handlers ---------------------------------------------------


def _query_pos(service: QueryService, request: Request) -> dict[str, Any]:
    return service.query_pos(
        filters=PoFilter(
            store_id=optional_text(request, "store_id"),
            dc_id=optional_text(request, "dc_id"),
            status=optional_text(request, "status"),
        ),
        sort_by=optional_choice(request, "sort_by", PO_SORT_FIELDS) or SORT_BY_PO_ID,
        limit=int_field(request, "limit", default=DEFAULT_QUERY_LIMIT),
        cursor=optional_text(request, "cursor"),
    )


def _query_movements(service: QueryService, request: Request) -> dict[str, Any]:
    return service.query_movements(
        filters=MovementFilter(
            sku_id=optional_text(request, "sku_id"),
            bucket=optional_text(request, "bucket"),
            # `op` is the request envelope key, so the operation-name filter is
            # carried on `cause_op`.
            cause_op=optional_text(request, "cause_op"),
            from_date=optional_iso_date(request, "from_date"),
            to_date=optional_iso_date(request, "to_date"),
        ),
        limit=int_field(request, "limit", default=DEFAULT_QUERY_LIMIT),
        cursor=optional_text(request, "cursor"),
    )


def _inventory_summary(service: QueryService, request: Request) -> dict[str, Any]:
    return service.inventory_summary(
        group_by=require_choice(request.get("group_by"), "group_by", SUMMARY_GROUP_FIELDS),
        sku_id=optional_text(request, "sku_id"),
    )


def handlers(service: QueryService) -> dict[str, Handler]:
    return {
        "query_pos": lambda request: _query_pos(service, request),
        "query_movements": lambda request: _query_movements(service, request),
        "inventory_summary": lambda request: _inventory_summary(service, request),
    }
