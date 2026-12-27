"""Cross-dock policy: target PO matching, staged children, and remainder math.

Cross-docking fulfils a ``BACKORDERED`` store PO straight from a supplier
delivery, so this module owns the pure rules that decide which backordered line
is fulfilled, how the staged child PO is identified, and what the target PO
keeps owing. Operations only validate requests and apply the resulting plan.

Module Attributes:
    BACKORDERED_STATUS (str): Status of a store PO still owed to the store.
    STAGED_STATUS (str): Status of a store PO committed to a dock position.
    STAGED_CHILD_INFIX (str): Marker between a target PO id and its child index.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from b2b_retail.po import LineQuantity, PoDraft
from b2b_retail.responses import DomainError

BACKORDERED_STATUS = "BACKORDERED"
STAGED_STATUS = "STAGED"
STAGED_CHILD_INFIX = "-CD-"


@dataclass(frozen=True)
class CrossDockTarget:
    """Immutable outcome of matching a target PO against a supplier receipt."""

    target_po_id: str
    store_id: str
    dc_id: str
    sku_id: str
    line_each: int
    previous_total_cost: int
    unit_price: int
    lines: tuple[dict[str, Any], ...]

    def remaining_each(self, quantity_each: int) -> int:
        """Report the backordered quantity left on the target PO.

        Args:
            quantity_each (int): Validated quantity being cross-docked.

        Returns:
            int: Integral quantity still owed to the store.

        Raises:
            None.
        """
        return self.line_each - quantity_each

    def staged_cost(self, quantity_each: int) -> int:
        """Compute the integral cost charged for a staged quantity.

        Args:
            quantity_each (int): Validated quantity being cross-docked.

        Returns:
            int: ``quantity_each * unit_price``.

        Raises:
            None.
        """
        return quantity_each * self.unit_price

    def remaining_total_cost(self, quantity_each: int) -> int:
        """Compute the total cost the target PO keeps after the cross-dock.

        A backordered PO that never carried a cost stays at zero; a PO that
        already exposed a cost keeps reporting the remaining backorder value.

        Args:
            quantity_each (int): Validated quantity being cross-docked.

        Returns:
            int: Integral total cost of the target PO after the cross-dock.

        Raises:
            None.
        """
        if self.previous_total_cost <= 0:
            return 0
        return self.remaining_each(quantity_each) * self.unit_price


def require_backordered_po(po: dict[str, Any]) -> None:
    """Reject a target PO that is not awaiting backordered fulfilment.

    Args:
        po (dict[str, Any]): Stored replenishment PO dictionary.

    Returns:
        None.

    Raises:
        DomainError: If the PO status is not ``BACKORDERED``.
    """
    if po["status"] != BACKORDERED_STATUS:
        raise DomainError(
            "INVALID_STATUS",
            f"po {po['po_id']} cannot be cross-docked from status {po['status']}.",
        )


def require_single_matching_line(po: dict[str, Any], dc_id: str, sku_id: str) -> int:
    """Return the backordered quantity of the one line matching a position.

    Args:
        po (dict[str, Any]): Stored replenishment PO dictionary.
        dc_id (str): Distribution center of the supplier receipt.
        sku_id (str): SKU of the supplier receipt.

    Returns:
        int: Integral quantity of the single matching backordered line.

    Raises:
        DomainError: If the PO belongs to another DC or holds no unique line.
    """
    if po["dc_id"] != dc_id:
        raise DomainError(
            "DC_MISMATCH",
            f"po {po['po_id']} belongs to {po['dc_id']}, not {dc_id}.",
        )
    matching = [line for line in po["lines"] if line["sku_id"] == sku_id]
    if len(matching) != 1:
        raise DomainError(
            "LINE_MISMATCH",
            f"po {po['po_id']} holds {len(matching)} lines for {sku_id}, expected one.",
        )
    return matching[0]["quantity_each"]


def require_quantity_within_backorder(quantity_each: int, target: CrossDockTarget) -> None:
    """Reject a quantity that exceeds the matched backordered line.

    Args:
        quantity_each (int): Validated quantity being cross-docked.
        target (CrossDockTarget): Matched target PO facts.

    Returns:
        None.

    Raises:
        DomainError: If the quantity is larger than the backordered line.
    """
    if quantity_each > target.line_each:
        raise DomainError(
            "EXCEEDS_BACKORDER",
            f"po {target.target_po_id} backorders {target.line_each} each for "
            f"{target.sku_id}, got {quantity_each}.",
        )


def next_staged_po_id(target_po_id: str, existing_po_ids: Iterable[str]) -> str:
    """Derive the next free staged child PO identifier of a target PO.

    Args:
        target_po_id (str): PO identifier being cross-docked.
        existing_po_ids (Iterable[str]): Every identifier already stored.

    Returns:
        str: Identifier formatted as ``<target_po_id>-CD-<n>`` with ``n >= 1``.

    Raises:
        None.
    """
    taken = set(existing_po_ids)
    index = 1
    while f"{target_po_id}{STAGED_CHILD_INFIX}{index}" in taken:
        index += 1
    return f"{target_po_id}{STAGED_CHILD_INFIX}{index}"


def staged_child_draft(target: CrossDockTarget, quantity_each: int, po_id: str) -> PoDraft:
    """Build the ``STAGED`` child PO draft carrying the cross-docked units.

    Args:
        target (CrossDockTarget): Matched target PO facts.
        quantity_each (int): Validated quantity being cross-docked.
        po_id (str): Identifier of the staged child PO.

    Returns:
        PoDraft: Immutable STAGED child draft ready to be stored.

    Raises:
        None.
    """
    return PoDraft(
        po_id=po_id,
        store_id=target.store_id,
        dc_id=target.dc_id,
        status=STAGED_STATUS,
        total_cost=target.staged_cost(quantity_each),
        lines=(LineQuantity(target.sku_id, quantity_each),),
    )


def reduced_lines(
    lines: tuple[dict[str, Any], ...],
    sku_id: str,
    quantity_each: int,
) -> list[dict[str, Any]]:
    """Reduce one backordered line of a PO by a cross-docked quantity.

    Args:
        lines (tuple[dict[str, Any], ...]): PO lines to reduce.
        sku_id (str): SKU of the reduced line.
        quantity_each (int): Integral quantity removed from the line.

    Returns:
        list[dict[str, Any]]: Line dictionaries with the matching line reduced.

    Raises:
        None.
    """
    return [
        {
            "sku_id": line["sku_id"],
            "quantity_each": line["quantity_each"] - quantity_each
            if line["sku_id"] == sku_id
            else line["quantity_each"],
        }
        for line in lines
    ]


def staged_po_id_for(
    target: CrossDockTarget,
    quantity_each: int,
    existing_po_ids: Iterable[str],
) -> str:
    """Return the purchase order that carries the staged units.

    A cross-dock that fulfils the whole backordered line stages the target PO
    itself; a partial one creates the next free staged child PO.

    Args:
        target (CrossDockTarget): Matched target PO facts.
        quantity_each (int): Validated quantity being cross-docked.
        existing_po_ids (Iterable[str]): Every identifier already stored.

    Returns:
        str: Identifier of the staged purchase order.

    Raises:
        None.
    """
    if quantity_each == target.line_each:
        return target.target_po_id
    return next_staged_po_id(target.target_po_id, existing_po_ids)
