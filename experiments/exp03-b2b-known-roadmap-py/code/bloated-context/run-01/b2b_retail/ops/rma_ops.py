"""Reverse logistics (RMA): store returns to DC quarantine and disposition.

``create_rma`` moves store on-hand stock into DC quarantine and records the
credit of the returned units. ``dispose_rma`` restocks the quarantined units
into DC available stock or returns them to the vendor bucket, and reverses the
recorded store credit. Every guard runs before the first ledger movement, so a
rejected request leaves zero trace.

Module Attributes:
    DISPOSITIONS (tuple[str, ...]): Accepted RMA disposition names.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.credit import refund_credit, sku_default_supplier, store_credit_used
from b2b_retail.ledger import (
    BucketStock,
    Transfer,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from b2b_retail.lookups import require_entity, require_unfrozen_position
from b2b_retail.outbox import EventDraft, RMA_CREATED, RMA_DISPOSED
from b2b_retail.responses import DomainError
from b2b_retail.rma import (
    QUARANTINE_STATUS,
    RESTOCKED_STATUS,
    RETURNED_STATUS,
    RmaRecord,
)
from b2b_retail.state import SystemState
from b2b_retail.uom import to_each
from b2b_retail.validation import require_choice, require_int, require_non_empty_str

DISPOSITIONS = ("RESTOCK", "RETURN_TO_VENDOR")


def create_rma(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Create an RMA moving store on-hand stock into DC quarantine.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with rma, store, DC, SKU, quantity,
            unit, unit_credit, and reason.

    Returns:
        dict[str, Any]: The stored RMA dictionary in IN_QUARANTINE status.

    Raises:
        DomainError: If a field is invalid, the rma id repeats, an entity is
            unknown, or the store lacks on-hand stock.
    """
    record = _parse_create(state, request)
    _post_store_to_quarantine(state, record)
    stored = state.rmas.save(record)
    _record_event(state, RMA_CREATED, stored)
    return stored


def dispose_rma(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Dispose of a quarantined RMA and reverse its store credit.

    The recorded credit is refunded to the ``(store_id, supplier_id)`` bucket of
    the SKU default supplier, floored at zero; the reported
    ``store_credit_used`` sums the committed credit of every supplier bucket of
    the store after the reversal.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying rma_id and disposition.

    Returns:
        dict[str, Any]: The updated RMA dictionary plus the store credit used
        after the reversal.

    Raises:
        DomainError: If the RMA is unknown, already disposed, the disposition
            is invalid, the position is frozen, or quarantine lacks the units.
    """
    rma = _require_quarantined(state, request)
    disposition = require_choice(request.get("disposition"), "disposition", DISPOSITIONS)
    _apply_disposition(state, rma, disposition)
    updated = state.rmas.set_status(rma["rma_id"], _status_for(disposition))
    refund_credit(
        state,
        updated["store_id"],
        {sku_default_supplier(state, updated["sku_id"]): updated["total_credit"]},
    )
    _record_event(state, RMA_DISPOSED, updated)
    return {**updated, "store_credit_used": store_credit_used(state, updated["store_id"])}


def _record_event(state: SystemState, event_type: str, rma: dict[str, Any]) -> None:
    """Append the outbox event of an RMA transition.

    Args:
        state (SystemState): Owning system state.
        event_type (str): ``RMA_CREATED`` or ``RMA_DISPOSED``.
        rma (dict[str, Any]): Stored RMA dictionary the transition applied to.

    Returns:
        None.

    Raises:
        None.
    """
    state.outbox.append(
        EventDraft(
            event_type=event_type,
            entity_id=rma["rma_id"],
            store_id=rma["store_id"],
            dc_id=rma["dc_id"],
            sku_id=rma["sku_id"],
            quantity_each=rma["quantity_each"],
            amount=rma["total_credit"],
        )
    )


def _require_new_rma_id(state: SystemState, request: dict[str, Any]) -> str:
    """Validate the rma_id of a create request and require it to be unused.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw create_rma request.

    Returns:
        str: Validated, previously unused RMA identifier.

    Raises:
        DomainError: If the identifier is invalid or already stored.
    """
    rma_id = require_non_empty_str(request.get("rma_id"), "rma_id")
    if state.rmas.exists(rma_id):
        raise DomainError("DUPLICATE_ID", f"rma already exists: {rma_id}")
    return rma_id


def _parse_create(state: SystemState, request: dict[str, Any]) -> RmaRecord:
    """Validate every create_rma field into an immutable RMA record.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw create_rma request.

    Returns:
        RmaRecord: Validated RMA record in IN_QUARANTINE status.

    Raises:
        DomainError: If an identifier, quantity, unit, or credit is invalid or
            an entity is unknown.
    """
    rma_id = _require_new_rma_id(state, request)
    store = require_entity(state, request, "store")
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    reason = require_non_empty_str(request.get("reason"), "reason")
    quantity_each = to_each(sku, request.get("quantity"), request.get("unit"))
    unit_credit = require_int(request.get("unit_credit"), "unit_credit", 0)
    return RmaRecord(
        rma_id=rma_id,
        store_id=store["store_id"],
        dc_id=dc["dc_id"],
        sku_id=sku["sku_id"],
        quantity_each=quantity_each,
        total_credit=quantity_each * unit_credit,
        reason=reason,
        status=QUARANTINE_STATUS,
    )


def _post_store_to_quarantine(state: SystemState, record: RmaRecord) -> None:
    """Move the RMA quantity from store on-hand into DC quarantine.

    Args:
        state (SystemState): Owning system state.
        record (RmaRecord): Validated RMA record to post.

    Returns:
        None.

    Raises:
        DomainError: If the store lacks the required on-hand stock.
    """
    from_bucket = store_on_hand_bucket(record.store_id)
    state.ledger.require_balance(BucketStock(from_bucket, record.sku_id), record.quantity_each)
    state.ledger.post_transfer(
        Transfer(
            base_id=f"RMA:{record.rma_id}:OUT",
            from_bucket=from_bucket,
            to_bucket=dc_quarantine_bucket(record.dc_id),
            sku_id=record.sku_id,
            quantity_each=record.quantity_each,
        )
    )


def _require_quarantined(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Load an RMA that still holds quarantined units.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the rma_id.

    Returns:
        dict[str, Any]: Copy of the stored RMA dictionary.

    Raises:
        DomainError: If the RMA is unknown or no longer in quarantine.
    """
    rma_id = require_non_empty_str(request.get("rma_id"), "rma_id")
    rma = state.rmas.get(rma_id)
    if rma is None:
        raise DomainError("NOT_FOUND", f"Unknown rma: {rma_id}")
    if rma["status"] != QUARANTINE_STATUS:
        raise DomainError(
            "INVALID_STATUS",
            f"rma {rma_id} cannot be disposed from status {rma['status']}.",
        )
    return rma


def _apply_disposition(state: SystemState, rma: dict[str, Any], disposition: str) -> None:
    """Move the quarantined units to their disposition destination bucket.

    Args:
        state (SystemState): Owning system state.
        rma (dict[str, Any]): Stored RMA dictionary in IN_QUARANTINE status.
        disposition (str): Validated disposition name.

    Returns:
        None.

    Raises:
        DomainError: If the quarantine lacks the units, the position is frozen,
            or the SKU is unknown.
    """
    quarantine = dc_quarantine_bucket(rma["dc_id"])
    state.ledger.require_balance(BucketStock(quarantine, rma["sku_id"]), rma["quantity_each"])
    destination = _destination_bucket(state, rma, disposition)
    state.ledger.post_transfer(
        Transfer(
            base_id=f"RMA:{rma['rma_id']}:{disposition}",
            from_bucket=quarantine,
            to_bucket=destination,
            sku_id=rma["sku_id"],
            quantity_each=rma["quantity_each"],
        )
    )


def _destination_bucket(state: SystemState, rma: dict[str, Any], disposition: str) -> str:
    """Resolve and guard the destination bucket of a disposition.

    Args:
        state (SystemState): Owning system state.
        rma (dict[str, Any]): Stored RMA dictionary in IN_QUARANTINE status.
        disposition (str): Validated disposition name.

    Returns:
        str: Destination bucket name for the quarantined units.

    Raises:
        DomainError: If a restock touches a frozen position or the SKU is
            unknown.
    """
    if disposition == "RESTOCK":
        require_unfrozen_position(state, rma["dc_id"], rma["sku_id"])
        return dc_available_bucket(rma["dc_id"])
    sku = require_entity(state, {"sku_id": rma["sku_id"]}, "sku")
    return vendor_credit_bucket(sku["supplier_id"])


def _status_for(disposition: str) -> str:
    """Map a validated disposition to the resulting RMA status.

    Args:
        disposition (str): Validated disposition name.

    Returns:
        str: Resulting RMA status.

    Raises:
        None.
    """
    return RESTOCKED_STATUS if disposition == "RESTOCK" else RETURNED_STATUS
