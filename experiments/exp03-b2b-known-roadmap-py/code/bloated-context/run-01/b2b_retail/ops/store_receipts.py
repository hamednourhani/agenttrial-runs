"""Idempotent store receipt ingestion, including out-of-order events.

A receipt arriving after its WMS dispatch moves the dispatched quantities from
``IN_TRANSIT`` into the store on-hand bucket and marks the PO ``DELIVERED``. A
receipt arriving before dispatch only records the pending receipt, so
``IN_TRANSIT`` never goes negative; the matching dispatch later executes both
ledger legs and the final balances converge to the same state.

Module Attributes:
    OUT_OF_ORDER_ANOMALY (str): Anomaly reported for a receipt seen before its dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.lookups import require_po
from b2b_retail.outbox import GOODS_RECEIVED, record_po_event
from b2b_retail.po_transit import post_receipt_leg, require_in_transit
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_non_empty_str

DISPATCHED_STATUS = "DISPATCHED"
RESERVED_STATUS = "RESERVED"
DELIVERED_STATUS = "DELIVERED"
PENDING_STATUS = "RECEIPT_PENDING_DISPATCH"
OUT_OF_ORDER_ANOMALY = "OUT_OF_ORDER_RECEIPT"


@dataclass(frozen=True)
class ReceiptEvent:
    """Validated identifiers of one store receipt notification."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str


def ingest_store_receipt(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Ingest a store receipt event in normal or out-of-order arrival.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with event, idempotency, PO, shipment.

    Returns:
        dict[str, Any]: Receipt summary, or the original cached success data.

    Raises:
        DomainError: If identifiers are invalid, the PO is unknown, the
            shipment mismatches, or the PO status cannot accept a receipt.
    """
    event = _parse_event(request)
    cached = state.receipt_idempotency.find(event.event_id, event.idempotency_key)
    if cached is not None:
        return cached
    po = require_po(state, event.po_id)
    payload = _apply_receipt(state, po, event)
    state.receipt_idempotency.remember(event.event_id, event.idempotency_key, payload)
    if payload["status"] == DELIVERED_STATUS:
        record_po_event(state, GOODS_RECEIVED, po)
    return payload


def _parse_event(request: dict[str, Any]) -> ReceiptEvent:
    """Validate the four store receipt identifiers in a request.

    Args:
        request (dict[str, Any]): Raw ingest_store_receipt request.

    Returns:
        ReceiptEvent: Validated receipt event identifiers.

    Raises:
        DomainError: If any identifier is missing or not a non-empty string.
    """
    return ReceiptEvent(
        event_id=require_non_empty_str(request.get("event_id"), "event_id"),
        idempotency_key=require_non_empty_str(request.get("idempotency_key"), "idempotency_key"),
        po_id=require_non_empty_str(request.get("po_id"), "po_id"),
        shipment_id=require_non_empty_str(request.get("shipment_id"), "shipment_id"),
    )


def _apply_receipt(
    state: SystemState,
    po: dict[str, Any],
    event: ReceiptEvent,
) -> dict[str, Any]:
    """Apply the ledger or pending effect of a receipt for its PO status.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored purchase order dictionary.
        event (ReceiptEvent): Validated receipt event identifiers.

    Returns:
        dict[str, Any]: Receipt summary payload.

    Raises:
        DomainError: If the PO status cannot accept a receipt, the shipment
            mismatches, or the in-transit stock is insufficient.
    """
    if po["status"] == DISPATCHED_STATUS:
        _require_dispatched_shipment(state, po, event.shipment_id)
        require_in_transit(state, po)
        post_receipt_leg(state, po, event.event_id)
        state.set_po_status(po["po_id"], DELIVERED_STATUS)
        return _payload(po, event, None)
    if po["status"] == RESERVED_STATUS:
        state.shipments.record_pending_receipt(po["po_id"], event.shipment_id)
        state.set_po_status(po["po_id"], PENDING_STATUS)
        return _payload(po, event, OUT_OF_ORDER_ANOMALY)
    raise DomainError(
        "INVALID_STATUS",
        f"po {po['po_id']} cannot receive store stock from status {po['status']}.",
    )


def _require_dispatched_shipment(
    state: SystemState,
    po: dict[str, Any],
    shipment_id: str,
) -> None:
    """Reject a receipt whose shipment differs from the dispatched shipment.

    Args:
        state (SystemState): Owning system state.
        po (dict[str, Any]): Stored PO dictionary in DISPATCHED status.
        shipment_id (str): Shipment identifier reported by the receipt.

    Returns:
        None.

    Raises:
        DomainError: If the receipt announces another shipment.
    """
    dispatched = state.shipments.dispatched_shipment(po["po_id"])
    if dispatched != shipment_id:
        raise DomainError(
            "SHIPMENT_MISMATCH",
            f"po {po['po_id']} dispatched as shipment {dispatched}, got {shipment_id}.",
        )


def _payload(po: dict[str, Any], event: ReceiptEvent, anomaly: str | None) -> dict[str, Any]:
    """Build the public receipt payload for one arrival order.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.
        event (ReceiptEvent): Validated receipt event identifiers.
        anomaly (str | None): Reported anomaly, or ``None`` for a normal receipt.

    Returns:
        dict[str, Any]: Receipt summary payload.

    Raises:
        None.
    """
    status = PENDING_STATUS if anomaly is not None else DELIVERED_STATUS
    return {
        "event_id": event.event_id,
        "idempotency_key": event.idempotency_key,
        "po_id": event.po_id,
        "shipment_id": event.shipment_id,
        "store_id": po["store_id"],
        "status": status,
        "total_received_each": sum(line["quantity_each"] for line in po["lines"]),
        "anomaly": anomaly,
    }
