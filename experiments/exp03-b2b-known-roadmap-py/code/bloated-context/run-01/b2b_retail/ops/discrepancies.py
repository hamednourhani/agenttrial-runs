"""Store receipt discrepancies: damaged and short units become unsellable loss.

Every shipped unit of the recorded PO line is conserved: good units land in the
store on-hand bucket and damaged plus short units land in ``LOSS:UNSELLABLE``.
All validation (identifier, PO status, line, quantity bounds, in-transit
coverage) happens before the first ledger movement.

Module Attributes:
    DISPATCHED_STATUS (str): Status a PO must hold to record discrepancies.
    DELIVERED_STATUS (str): Status of a discrepancy-free receipt.
    DISCREPANCY_STATUS (str): Status of a receipt that lost units.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.ledger import (
    IN_TRANSIT,
    LOSS_UNSELLABLE,
    BucketStock,
    Transfer,
    store_on_hand_bucket,
)
from b2b_retail.lookups import require_po
from b2b_retail.outbox import DISCREPANCY_RECORDED, EventDraft
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_int, require_non_empty_str

DISPATCHED_STATUS = "DISPATCHED"
DELIVERED_STATUS = "DELIVERED"
DISCREPANCY_STATUS = "DELIVERED_WITH_DISCREPANCY"


@dataclass(frozen=True)
class DiscrepancyReceipt:
    """Validated discrepancy receipt ready to be applied and reported."""

    receipt_id: str
    po: dict[str, Any]
    sku_id: str
    shipped_each: int
    good_each: int
    damaged_each: int

    def short_each(self) -> int:
        """Compute the units that never arrived.

        Args:
            None.

        Returns:
            int: ``shipped_each - good_each - damaged_each``.

        Raises:
            None.
        """
        return self.shipped_each - self.good_each - self.damaged_each

    def loss_each(self) -> int:
        """Compute the units that must be written off as unsellable.

        Args:
            None.

        Returns:
            int: ``damaged_each + short_each``.

        Raises:
            None.
        """
        return self.damaged_each + self.short_each()

    def status(self) -> str:
        """Derive the PO status closing this receipt.

        Args:
            None.

        Returns:
            str: ``DELIVERED_WITH_DISCREPANCY`` when units were lost, else
            ``DELIVERED``.

        Raises:
            None.
        """
        return DISCREPANCY_STATUS if self.loss_each() > 0 else DELIVERED_STATUS

    def to_dict(self) -> dict[str, Any]:
        """Render the receipt as the public dictionary shape.

        Args:
            None.

        Returns:
            dict[str, Any]: Receipt fields in API order.

        Raises:
            None.
        """
        return {
            "receipt_id": self.receipt_id,
            "po_id": self.po["po_id"],
            "store_id": self.po["store_id"],
            "sku_id": self.sku_id,
            "shipped_each": self.shipped_each,
            "good_each": self.good_each,
            "damaged_each": self.damaged_each,
            "short_each": self.short_each(),
            "status": self.status(),
        }


def record_store_discrepancy_receipt(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Record a store receipt reporting good, damaged, and short units.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with receipt, PO, SKU, and both the
            good and damaged EACH quantities.

    Returns:
        dict[str, Any]: The stored discrepancy receipt summary.

    Raises:
        DomainError: If any field is invalid, the receipt id repeats, the PO is
            not dispatched, the line is missing, or the quantities do not fit
            the shipped quantity.
    """
    receipt = _parse_receipt(state, request)
    _apply_receipt(state, receipt)
    state.discrepancies.save(receipt.to_dict())
    _record_event(state, receipt)
    return receipt.to_dict()


def _record_event(state: SystemState, receipt: DiscrepancyReceipt) -> None:
    """Append the DISCREPANCY_RECORDED outbox event of a receipt.

    The receipt closes the received purchase order, so the event belongs to
    that PO: it carries the units written off as unsellable loss
    (``damaged + short``) valued at the unit price the PO was created with.

    Args:
        state (SystemState): Owning system state.
        receipt (DiscrepancyReceipt): Validated receipt that was applied.

    Returns:
        None.

    Raises:
        None.
    """
    loss_each = receipt.loss_each()
    state.outbox.append(
        EventDraft(
            event_type=DISCREPANCY_RECORDED,
            entity_id=receipt.po["po_id"],
            store_id=receipt.po["store_id"],
            dc_id=receipt.po["dc_id"],
            sku_id=receipt.sku_id,
            quantity_each=loss_each,
            amount=loss_each * state.po_unit_price(receipt.po["po_id"]),
        )
    )


def _parse_receipt(state: SystemState, request: dict[str, Any]) -> DiscrepancyReceipt:
    """Validate every request field into a discrepancy receipt value object.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw record_store_discrepancy_receipt request.

    Returns:
        DiscrepancyReceipt: Validated receipt ready to be applied.

    Raises:
        DomainError: If an identifier is invalid or repeated, the PO is not
            dispatched, the line is missing, or the quantities are invalid.
    """
    receipt_id = require_non_empty_str(request.get("receipt_id"), "receipt_id")
    if state.discrepancies.exists(receipt_id):
        raise DomainError("DUPLICATE_ID", f"receipt already exists: {receipt_id}")
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    sku_id = require_non_empty_str(request.get("sku_id"), "sku_id")
    good_each = require_int(request.get("good_each"), "good_each", 0)
    damaged_each = require_int(request.get("damaged_each"), "damaged_each", 0)
    po = _require_dispatched_po(state, po_id)
    shipped_each = _line_quantity(po, sku_id)
    if good_each + damaged_each > shipped_each:
        raise DomainError(
            "VALIDATION_ERROR",
            f"good_each + damaged_each exceeds shipped_each {shipped_each}.",
        )
    return DiscrepancyReceipt(receipt_id, po, sku_id, shipped_each, good_each, damaged_each)


def _require_dispatched_po(state: SystemState, po_id: str) -> dict[str, Any]:
    """Load a PO that is eligible for a discrepancy receipt.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier to load.

    Returns:
        dict[str, Any]: Copy of the PO dictionary in DISPATCHED status.

    Raises:
        DomainError: If the PO is unknown or not in DISPATCHED status.
    """
    po = require_po(state, po_id)
    if po["status"] != DISPATCHED_STATUS:
        raise DomainError(
            "INVALID_STATUS",
            f"po {po_id} cannot receive discrepancies from status {po['status']}.",
        )
    return po


def _line_quantity(po: dict[str, Any], sku_id: str) -> int:
    """Read the shipped EACH quantity of one PO line.

    Args:
        po (dict[str, Any]): Stored purchase order dictionary.
        sku_id (str): SKU identifier whose line is required.

    Returns:
        int: Shipped quantity of the matching line in EACH.

    Raises:
        DomainError: If the PO holds no line for the SKU.
    """
    for line in po["lines"]:
        if line["sku_id"] == sku_id:
            return line["quantity_each"]
    raise DomainError("NOT_FOUND", f"po {po['po_id']} has no line for sku {sku_id}.")


def _apply_receipt(state: SystemState, receipt: DiscrepancyReceipt) -> None:
    """Post the conserved ledger legs and close the purchase order.

    Args:
        state (SystemState): Owning system state.
        receipt (DiscrepancyReceipt): Validated receipt to apply.

    Returns:
        None.

    Raises:
        DomainError: If the in-transit balance cannot cover the shipped units.
    """
    state.ledger.require_balance(BucketStock(IN_TRANSIT, receipt.sku_id), receipt.shipped_each)
    _post_legs(state, receipt)
    state.set_po_status(receipt.po["po_id"], receipt.status())


def _post_legs(state: SystemState, receipt: DiscrepancyReceipt) -> None:
    """Post one IN_TRANSIT movement per non-zero receipt leg.

    Args:
        state (SystemState): Owning system state.
        receipt (DiscrepancyReceipt): Validated receipt to apply.

    Returns:
        None.

    Raises:
        None.
    """
    for to_bucket, quantity_each in _legs(receipt):
        state.ledger.post_transfer(
            Transfer(
                base_id=f"RCPT:{receipt.receipt_id}:{to_bucket}",
                from_bucket=IN_TRANSIT,
                to_bucket=to_bucket,
                sku_id=receipt.sku_id,
                quantity_each=quantity_each,
            )
        )


def _legs(receipt: DiscrepancyReceipt) -> tuple[tuple[str, int], ...]:
    """Build the non-zero ``(to_bucket, quantity_each)`` receipt legs.

    Args:
        receipt (DiscrepancyReceipt): Validated receipt to apply.

    Returns:
        tuple[tuple[str, int], ...]: Destination bucket and quantity pairs,
        omitting legs whose quantity is zero.

    Raises:
        None.
    """
    legs: list[tuple[str, int]] = []
    if receipt.good_each > 0:
        legs.append((store_on_hand_bucket(receipt.po["store_id"]), receipt.good_each))
    if receipt.loss_each() > 0:
        legs.append((LOSS_UNSELLABLE, receipt.loss_each()))
    return tuple(legs)
