"""Full release semantics shared by cancellation, amendment, and expiry.

The single authoritative place for what releasing a reservation means: which
bucket a PO's stock leaves (per status), FEFO lot restoration, the floored store
credit refund, and the stock release of a fair-share allocation. A
``BACKORDERED`` PO committed neither stock nor credit, so it releases neither.

Module Attributes:
    RESERVED_STATUS (str): Status of a PO holding DC reserved stock.
    STAGED_STATUS (str): Status of a cross-docked PO holding staged stock.
    BACKORDERED_STATUS (str): Status of a PO holding no stock at all.
    CANCELLED_STATUS (str): Status of a cancelled PO.
    EXPIRED_STATUS (str): Status of a PO expired by the business clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.credit import po_credit_costs, refund_credit
from b2b_retail.ledger import (
    BucketStock,
    Transfer,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState

RESERVED_STATUS = "RESERVED"
STAGED_STATUS = "STAGED"
BACKORDERED_STATUS = "BACKORDERED"
CANCELLED_STATUS = "CANCELLED"
EXPIRED_STATUS = "EXPIRED"


@dataclass(frozen=True)
class ReleaseSpec:
    """Immutable description of one releasing action.

    Attributes:
        bucket (str): Bucket the committed stock leaves.
        base_prefix (str): Movement id prefix naming the releasing action.
    """

    bucket: str
    base_prefix: str


def source_bucket_of(po: dict[str, Any]) -> str | None:
    """Return the bucket holding the stock committed to a PO.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        str | None: Source bucket name, or ``None`` when a ``BACKORDERED`` PO
        holds no stock.

    Raises:
        DomainError: If the PO status cannot release any stock.
    """
    status = po["status"]
    if status == RESERVED_STATUS:
        return dc_reserved_bucket(po["dc_id"])
    if status == STAGED_STATUS:
        return dc_outbound_staging_bucket(po["dc_id"])
    if status == BACKORDERED_STATUS:
        return None
    raise DomainError(
        "INVALID_STATUS",
        f"po {po['po_id']} cannot release stock from status {status}.",
    )


def require_releasable_po(state: SystemState, po: dict[str, Any]) -> None:
    """Verify the source bucket covers every line of a PO before releasing.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the PO status cannot release stock or the source bucket
            holds less than a line quantity.
    """
    bucket = source_bucket_of(po)
    if bucket is None:
        return
    for line in po["lines"]:
        state.ledger.require_balance(BucketStock(bucket, line["sku_id"]), line["quantity_each"])


def release_po(
    state: SystemState,
    po: dict[str, Any],
    base_prefix: str,
) -> tuple[int, int]:
    """Release every commitment of one PO: stock, FEFO lots, and credit.

    A ``RESERVED`` or ``STAGED`` PO returns its stock and refunds its cost; a
    ``BACKORDERED`` PO committed nothing, so it releases nothing.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        base_prefix (str): Movement id prefix identifying the releasing action.

    Returns:
        tuple[int, int]: Released EACH quantity and refunded credit amount.

    Raises:
        DomainError: If the PO status cannot release any commitment.
    """
    bucket = source_bucket_of(po)
    if bucket is None:
        return 0, 0
    released = _post_release_lines(state, po, ReleaseSpec(bucket, base_prefix))
    _restore_lot_allocations(state, po["po_id"])
    refunded = refund_credit(
        state,
        po["store_id"],
        po_credit_costs(state, po["po_id"]),
        po["po_id"],
    )
    return released, refunded


def _post_release_lines(
    state: SystemState,
    po: dict[str, Any],
    spec: ReleaseSpec,
) -> int:
    """Move every PO line from its committed bucket back to available stock.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        spec (ReleaseSpec): Bucket the stock leaves and movement id prefix.

    Returns:
        int: Integral quantity returned to available stock in EACH.

    Raises:
        None.
    """
    available = dc_available_bucket(po["dc_id"])
    released = 0
    for line in po["lines"]:
        state.ledger.post_transfer(
            Transfer(
                base_id=f"{spec.base_prefix}:{po['po_id']}:{line['sku_id']}",
                from_bucket=spec.bucket,
                to_bucket=available,
                sku_id=line["sku_id"],
                quantity_each=line["quantity_each"],
            )
        )
        released += line["quantity_each"]
    return released


def require_releasable_allocation(state: SystemState, record: dict[str, Any]) -> None:
    """Verify the DC reserved bucket covers every grant of an allocation.

    Args:
        state (SystemState): Owning system state.
        record (dict[str, Any]): Stored allocation record.

    Returns:
        None.

    Raises:
        DomainError: If the reserved bucket cannot cover the granted quantity.
    """
    needed = sum(grant["allocated_each"] for grant in record["allocations"])
    bucket = dc_reserved_bucket(record["dc_id"])
    state.ledger.require_balance(BucketStock(bucket, record["sku_id"]), needed)


def release_allocation_stock(
    state: SystemState,
    record: dict[str, Any],
    base_prefix: str,
) -> int:
    """Return every granted quantity of an allocation to DC available stock.

    Args:
        state (SystemState): Owning system state.
        record (dict[str, Any]): Stored allocation record.
        base_prefix (str): Movement id prefix identifying the releasing action.

    Returns:
        int: Integral quantity returned to available stock in EACH.

    Raises:
        None.
    """
    available = dc_available_bucket(record["dc_id"])
    reserved = dc_reserved_bucket(record["dc_id"])
    released = 0
    for grant in record["allocations"]:
        quantity_each = grant["allocated_each"]
        if quantity_each <= 0:
            continue
        state.ledger.post_transfer(
            Transfer(
                base_id=(
                    f"{base_prefix}:{record['allocation_id']}:"
                    f"{record['sku_id']}:{grant['store_id']}"
                ),
                from_bucket=reserved,
                to_bucket=available,
                sku_id=record["sku_id"],
                quantity_each=quantity_each,
            )
        )
        released += quantity_each
    return released


def _restore_lot_allocations(state: SystemState, po_id: str) -> None:
    """Return every FEFO lot reservation of a PO to lot available stock.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier whose lots are restored.

    Returns:
        None.

    Raises:
        None.
    """
    for allocation in state.reservations.lot_allocations(po_id):
        state.lots.release(allocation.lot_id, allocation.quantity_each)
