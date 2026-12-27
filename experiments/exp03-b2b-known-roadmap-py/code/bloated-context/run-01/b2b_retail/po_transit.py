"""Ledger legs shared by WMS dispatch and store receipt ingestion.

A replenishment PO travels through ``IN_TRANSIT`` in two legs: the dispatch leg
(``DC:<dc>:RESERVED`` for a reserved PO, ``DC:<dc>:OUTBOUND_STAGING`` for a
cross-docked ``STAGED`` PO) and the receipt leg ``IN_TRANSIT`` ->
``STORE:<store>:ON_HAND``. Both operations post exactly these legs, so they
live here together with the balance guards that keep ``IN_TRANSIT`` free of
negative balances.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.ledger import (
    IN_TRANSIT,
    BucketStock,
    Transfer,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
    store_on_hand_bucket,
)
from b2b_retail.state import SystemState


def require_dc_reserved(state: SystemState, po: dict[str, Any]) -> None:
    """Verify the DC reserved bucket covers every PO line.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If any reserved balance is below the ordered quantity.
    """
    _require_bucket(state, dc_reserved_bucket(po["dc_id"]), po)


def require_outbound_staging(state: SystemState, po: dict[str, Any]) -> None:
    """Verify the DC outbound staging bucket covers every PO line.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored STAGED purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If any staged balance is below the staged quantity.
    """
    _require_bucket(state, dc_outbound_staging_bucket(po["dc_id"]), po)


def require_in_transit(state: SystemState, po: dict[str, Any]) -> None:
    """Verify the IN_TRANSIT bucket covers every PO line.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the in-transit balance is below a line quantity.
    """
    _require_bucket(state, IN_TRANSIT, po)


def _require_bucket(state: SystemState, bucket: str, po: dict[str, Any]) -> None:
    """Verify one DC bucket covers every line of a purchase order.

    Args:
        state (SystemState): Owning system state.
        bucket (str): Bucket name expected to hold the PO lines.
        po (dict[str, Any]): Stored purchase order dictionary.

    Returns:
        None.

    Raises:
        DomainError: If any bucket balance is below a line quantity.
    """
    for line in po["lines"]:
        state.ledger.require_balance(BucketStock(bucket, line["sku_id"]), line["quantity_each"])


def post_dispatch_leg(state: SystemState, po: dict[str, Any], event_id: str) -> None:
    """Move each PO line from the DC reserved bucket into IN_TRANSIT.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        event_id (str): WMS event identifier used to build movement ids.

    Returns:
        None.

    Raises:
        None.
    """
    _post_dispatch_lines(state, po, event_id, dc_reserved_bucket(po["dc_id"]))


def post_staged_dispatch_leg(state: SystemState, po: dict[str, Any], event_id: str) -> None:
    """Move each STAGED PO line from DC outbound staging into IN_TRANSIT.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored STAGED purchase order dictionary.
        event_id (str): WMS event identifier used to build movement ids.

    Returns:
        None.

    Raises:
        None.
    """
    _post_dispatch_lines(state, po, event_id, dc_outbound_staging_bucket(po["dc_id"]))


def _post_dispatch_lines(
    state: SystemState,
    po: dict[str, Any],
    event_id: str,
    from_bucket: str,
) -> None:
    """Post one dispatch movement per PO line from a source bucket.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        event_id (str): WMS event identifier used to build movement ids.
        from_bucket (str): Bucket the dispatched lines leave.

    Returns:
        None.

    Raises:
        None.
    """
    for line in po["lines"]:
        state.ledger.post_transfer(
            Transfer(
                base_id=f"WMS:{event_id}:{line['sku_id']}",
                from_bucket=from_bucket,
                to_bucket=IN_TRANSIT,
                sku_id=line["sku_id"],
                quantity_each=line["quantity_each"],
            )
        )


def post_receipt_leg(state: SystemState, po: dict[str, Any], event_id: str) -> None:
    """Move each PO line from IN_TRANSIT into the store on-hand bucket.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        event_id (str): Receipt event identifier used to build movement ids.

    Returns:
        None.

    Raises:
        None.
    """
    on_hand = store_on_hand_bucket(po["store_id"])
    for line in po["lines"]:
        state.ledger.post_transfer(
            Transfer(
                base_id=f"RCPT:{event_id}:{line['sku_id']}",
                from_bucket=IN_TRANSIT,
                to_bucket=on_hand,
                sku_id=line["sku_id"],
                quantity_each=line["quantity_each"],
            )
        )
