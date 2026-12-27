"""Read-only cross-echelon available-to-promise queries.

Synthesizes the DC position from the materialized available and reserved
balances, lot expiry, inbound supplier POs, in-flight inter-DC transfers, and
backordered store POs without mutating any state. The cross-dock query reports
the two cross-dock buckets next to the same net availability figure.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.atp import (
    AtpPosition,
    CrossDockAtp,
    sum_backordered_each,
    sum_in_transit_in_each,
    sum_inbound_po_each,
)
from b2b_retail.clock import resolve_as_of_date
from b2b_retail.ledger import (
    dc_available_bucket,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from b2b_retail.lookups import require_entity
from b2b_retail.lots import eligible_lots, expired_available_each
from b2b_retail.state import SystemState


@dataclass(frozen=True)
class PositionQuery:
    """Validated ``get_atp`` query for one DC and SKU."""

    dc_id: str
    sku_id: str
    as_of_date: str | None


def get_atp(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Synthesize cross-echelon availability for one DC and SKU.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with dc_id, sku_id, and the optional
            as_of_date.

    Returns:
        dict[str, Any]: Availability figures plus the open lot list.

    Raises:
        DomainError: If the DC or SKU is unknown or as_of_date is invalid.
    """
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    query = PositionQuery(
        dc_id=dc["dc_id"],
        sku_id=sku["sku_id"],
        as_of_date=resolve_as_of_date(state.clock, request, False),
    )
    return position_of(state, query).to_dict()


def position_of(state: SystemState, query: PositionQuery) -> AtpPosition:
    """Assemble the cross-echelon position of a validated query.

    Shared by ``get_atp`` and ``get_cross_dock_atp`` so both report the same
    net availability figure.

    Args:
        state (SystemState): Owning system state.
        query (PositionQuery): Validated DC, SKU, and optional date.

    Returns:
        AtpPosition: Immutable cross-echelon availability position.

    Raises:
        None.
    """
    lots = state.lots.views_at(query.dc_id, query.sku_id)
    expired_each = expired_available_each(lots, query.as_of_date)
    return AtpPosition(
        dc_id=query.dc_id,
        sku_id=query.sku_id,
        available_each=_materialized_available(state, query) - expired_each,
        reserved_each=state.projection.materialized(dc_reserved_bucket(query.dc_id), query.sku_id),
        inbound_po_each=sum_inbound_po_each(state.list_supplier_pos(), query.dc_id, query.sku_id),
        in_transit_in_each=sum_in_transit_in_each(state.transfers.list_all(), query.dc_id, query.sku_id),
        backordered_each=sum_backordered_each(state.list_pos(), query.dc_id, query.sku_id),
        lots=eligible_lots(lots, query.as_of_date),
    )


def get_cross_dock_atp(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Report cross-dock availability for one DC and SKU on a given date.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with dc_id, sku_id, and the optional
            as_of_date (defaults to the business clock).

    Returns:
        dict[str, Any]: Available, staged, inbound dock, and net ATP figures.

    Raises:
        DomainError: If the DC or SKU is unknown, as_of_date is invalid, or
            neither as_of_date nor the business clock is set.
    """
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    as_of_date = resolve_as_of_date(state.clock, request, True)
    query = PositionQuery(dc_id=dc["dc_id"], sku_id=sku["sku_id"], as_of_date=as_of_date)
    position = position_of(state, query)
    return CrossDockAtp(
        dc_id=query.dc_id,
        sku_id=query.sku_id,
        as_of_date=as_of_date,
        available_each=position.available_each,
        staged_each=_bucket_each(state, dc_outbound_staging_bucket(query.dc_id), query.sku_id),
        inbound_dock_each=_bucket_each(state, dc_inbound_dock_bucket(query.dc_id), query.sku_id),
        net_atp_each=position.net_atp_each(),
    ).to_dict()


def _bucket_each(state: SystemState, bucket: str, sku_id: str) -> int:
    """Read the materialized balance of one bucket for a SKU.

    Args:
        state (SystemState): Owning system state.
        bucket (str): Bucket name to read.
        sku_id (str): SKU identifier to read.

    Returns:
        int: Integral materialized balance in EACH.

    Raises:
        None.
    """
    return state.projection.materialized(bucket, sku_id)


def _materialized_available(state: SystemState, query: PositionQuery) -> int:
    """Read the materialized available balance of a query position.

    Args:
        state (SystemState): Owning system state.
        query (PositionQuery): Validated DC and SKU.

    Returns:
        int: Integral materialized balance of ``DC:<dc_id>:AVAILABLE``.

    Raises:
        None.
    """
    bucket = dc_available_bucket(query.dc_id)
    return _bucket_each(state, bucket, query.sku_id)
