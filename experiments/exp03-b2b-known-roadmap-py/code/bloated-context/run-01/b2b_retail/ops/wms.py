"""WMS shipment dispatch ingestion with idempotency.

A dispatch normally moves each line of a RESERVED PO into ``IN_TRANSIT`` and
marks the PO ``DISPATCHED``. A cross-docked ``STAGED`` PO dispatches the same
way, but its lines leave ``DC:<dc>:OUTBOUND_STAGING`` instead of the reserved
bucket. When a store receipt already arrived out of order the PO is
``RECEIPT_PENDING_DISPATCH`` and the dispatch completes both ledger legs in one
call, delivering the stock to the store and marking the PO ``DELIVERED``.
Successful payloads are cached under both the event identifier and the
idempotency key so replays return the original response untouched.

Module Attributes:
    RESERVED_STATUS (str): Status of a PO awaiting dispatch.
    STAGED_STATUS (str): Status of a cross-docked PO awaiting dispatch.
    PENDING_STATUS (str): Status of a PO whose receipt arrived before dispatch.
    DISPATCHED_STATUS (str): Status of a PO that has left the DC.
    DELIVERED_STATUS (str): Status of a PO received by the store.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.cross_dock import STAGED_STATUS
from b2b_retail.lookups import require_po
from b2b_retail.outbox import PO_DISPATCHED, record_po_event
from b2b_retail.po_transit import (
    post_dispatch_leg,
    post_receipt_leg,
    post_staged_dispatch_leg,
    require_dc_reserved,
    require_outbound_staging,
)
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str

RESERVED_STATUS = "RESERVED"
PENDING_STATUS = "RECEIPT_PENDING_DISPATCH"
DISPATCHED_STATUS = "DISPATCHED"
DELIVERED_STATUS = "DELIVERED"


@dataclass(frozen=True)
class DispatchEvent:
    """Validated identifiers of one WMS dispatch notification."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str


def ingest_wms_dispatch(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Ingest a WMS dispatch event for a reserved, staged, or pending PO.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with event, idempotency, PO, shipment.

    Returns:
        dict[str, Any]: Dispatch summary, or the original cached success data.

    Raises:
        DomainError: If identifiers are invalid, the PO is unknown, the PO
            status cannot be dispatched, or stock/shipment checks fail.
    """
    event = _parse_event(request)
    cached = state.dispatch_idempotency.find(event.event_id, event.idempotency_key)
    if cached is not None:
        return cached
    po = require_po(state, event.po_id)
    payload = _dispatch(state, po, event)
    state.dispatch_idempotency.remember(event.event_id, event.idempotency_key, payload)
    record_po_event(state, PO_DISPATCHED, po)
    return payload


def _parse_event(request: dict[str, Any]) -> DispatchEvent:
    """Validate the four WMS dispatch identifiers in a request.

    Args:
        request (dict[str, Any]): Raw ingest_wms_dispatch request.

    Returns:
        DispatchEvent: Validated dispatch event identifiers.

    Raises:
        DomainError: If any identifier is missing or not a non-empty string.
    """
    return DispatchEvent(
        event_id=require_non_empty_str(request.get("event_id"), "event_id"),
        idempotency_key=require_non_empty_str(request.get("idempotency_key"), "idempotency_key"),
        po_id=require_non_empty_str(request.get("po_id"), "po_id"),
        shipment_id=require_non_empty_str(request.get("shipment_id"), "shipment_id"),
    )


def _dispatch(state: SystemState, po: dict[str, Any], event: DispatchEvent) -> dict[str, Any]:
    """Apply the ledger and status effects of a dispatch for one PO status.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        event (DispatchEvent): Validated dispatch event identifiers.

    Returns:
        dict[str, Any]: Dispatch summary payload.

    Raises:
        DomainError: If the PO status cannot be dispatched or shipment checks
            fail.
    """
    if po["status"] == RESERVED_STATUS:
        return _dispatch_reserved(state, po, event)
    if po["status"] == STAGED_STATUS:
        return _dispatch_staged(state, po, event)
    if po["status"] == PENDING_STATUS:
        return _dispatch_pending(state, po, event)
    raise DomainError(
        "INVALID_STATUS",
        f"po {po['po_id']} cannot be dispatched from status {po['status']}.",
    )


def _dispatch_reserved(
    state: SystemState,
    po: dict[str, Any],
    event: DispatchEvent,
) -> dict[str, Any]:
    """Move reserved DC stock to IN_TRANSIT and mark the PO DISPATCHED.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored PO dictionary in RESERVED status.
        event (DispatchEvent): Validated dispatch event identifiers.

    Returns:
        dict[str, Any]: Dispatch summary payload in DISPATCHED status.

    Raises:
        DomainError: If the DC reserved bucket cannot cover every line.
    """
    require_dc_reserved(state, po)
    post_dispatch_leg(state, po, event.event_id)
    state.set_po_status(po["po_id"], DISPATCHED_STATUS)
    state.shipments.record_dispatch(po["po_id"], event.shipment_id)
    return _payload(po, event, DISPATCHED_STATUS)


def _dispatch_staged(
    state: SystemState,
    po: dict[str, Any],
    event: DispatchEvent,
) -> dict[str, Any]:
    """Move staged DC stock to IN_TRANSIT and mark the PO DISPATCHED.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored PO dictionary in STAGED status.
        event (DispatchEvent): Validated dispatch event identifiers.

    Returns:
        dict[str, Any]: Dispatch summary payload in DISPATCHED status.

    Raises:
        DomainError: If the outbound staging bucket cannot cover every line.
    """
    require_outbound_staging(state, po)
    post_staged_dispatch_leg(state, po, event.event_id)
    state.set_po_status(po["po_id"], DISPATCHED_STATUS)
    state.shipments.record_dispatch(po["po_id"], event.shipment_id)
    return _payload(po, event, DISPATCHED_STATUS)


def _dispatch_pending(
    state: SystemState,
    po: dict[str, Any],
    event: DispatchEvent,
) -> dict[str, Any]:
    """Complete an out-of-order dispatch after a pending store receipt.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored PO dictionary in RECEIPT_PENDING_DISPATCH.
        event (DispatchEvent): Validated dispatch event identifiers.

    Returns:
        dict[str, Any]: Dispatch summary payload in DELIVERED status.

    Raises:
        DomainError: If the shipment mismatches the pending receipt or the
            reserved stock is insufficient.
    """
    _require_pending_shipment(state, po, event.shipment_id)
    require_dc_reserved(state, po)
    post_dispatch_leg(state, po, event.event_id)
    post_receipt_leg(state, po, event.event_id)
    state.set_po_status(po["po_id"], DELIVERED_STATUS)
    state.shipments.clear_pending(po["po_id"])
    return _payload(po, event, DELIVERED_STATUS)


def _require_pending_shipment(
    state: SystemState,
    po: dict[str, Any],
    shipment_id: str,
) -> None:
    """Reject a dispatch whose shipment differs from the pending receipt.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored PO awaiting its dispatch.
        shipment_id (str): Shipment identifier reported by the dispatch.

    Returns:
        None.

    Raises:
        DomainError: If the pending receipt announced another shipment.
    """
    pending = state.shipments.pending_shipment(po["po_id"])
    if pending != shipment_id:
        raise DomainError(
            "SHIPMENT_MISMATCH",
            f"po {po['po_id']} pending receipt expects shipment {pending}, got {shipment_id}.",
        )


def _payload(po: dict[str, Any], event: DispatchEvent, status: str) -> dict[str, Any]:
    """Build the public dispatch response payload.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.
        event (DispatchEvent): Validated dispatch event identifiers.
        status (str): Resulting PO status.

    Returns:
        dict[str, Any]: Dispatch summary payload.

    Raises:
        None.
    """
    return {
        "event_id": event.event_id,
        "idempotency_key": event.idempotency_key,
        "po_id": event.po_id,
        "shipment_id": event.shipment_id,
        "dc_id": po["dc_id"],
        "status": status,
        "total_dispatched_each": sum(line["quantity_each"] for line in po["lines"]),
    }
