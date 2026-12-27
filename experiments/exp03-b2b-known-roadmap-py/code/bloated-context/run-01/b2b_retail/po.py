"""Purchase order value objects plus pure allocation planning.

Keeps the quantity math for order splitting in one place so the replenishment
operation only orchestrates validation, routing, and persistence.

Module Attributes:
    AggregatedLines (type): First-seen ordered ``(sku_id, quantity_each)`` pairs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from b2b_retail.ordering import immediate_each

AggregatedLines = tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class LineQuantity:
    """Immutable SKU identifier and integral EACH quantity pair."""

    sku_id: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        """Render the pair as the public PO line dictionary shape.

        Args:
            None.

        Returns:
            dict[str, Any]: Public line dictionary.

        Raises:
            None.
        """
        return {"sku_id": self.sku_id, "quantity_each": self.quantity_each}


@dataclass(frozen=True)
class PoAllocation:
    """Immutable split of requested quantities into immediate and backorder."""

    immediate: tuple[LineQuantity, ...]
    backorder: tuple[LineQuantity, ...]

    def immediate_each(self) -> int:
        """Total quantity reservable immediately.

        Args:
            None.

        Returns:
            int: Sum of the immediate line quantities in EACH.

        Raises:
            None.
        """
        return sum(line.quantity_each for line in self.immediate)

    def backorder_each(self) -> int:
        """Total quantity that must be backordered.

        Args:
            None.

        Returns:
            int: Sum of the backordered line quantities in EACH.

        Raises:
            None.
        """
        return sum(line.quantity_each for line in self.backorder)


@dataclass(frozen=True)
class PoInput:
    """Validated ``submit_po`` request fields.

    ``expires_at`` carries the optional reservation expiry derived from the
    requested ``ttl_days``; ``None`` means the reservation never expires.
    ``suppliers`` maps every aggregated SKU to the supplier bucket its credit
    is charged to, in first-seen order.
    """

    po_id: str
    store_id: str
    unit_price: int
    lines: AggregatedLines
    dc_id: str | None
    allow_split: bool
    expires_at: str | None = None
    suppliers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class PoDraft:
    """Immutable purchase order record ready to be stored and returned.

    ``expires_at`` is reservation metadata kept outside the public PO
    dictionary, so ``to_dict`` keeps the documented payload shape.
    """

    po_id: str
    store_id: str
    dc_id: str
    status: str
    total_cost: int
    lines: tuple[LineQuantity, ...]
    children: tuple[str, ...] = ()
    expires_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Render the draft as the public PO dictionary.

        Args:
            None.

        Returns:
            dict[str, Any]: Public PO dictionary, including ``children`` when
            the PO is a split root.

        Raises:
            None.
        """
        record: dict[str, Any] = {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "lines": [line.to_dict() for line in self.lines],
        }
        if self.children:
            record["children"] = list(self.children)
        return record


@dataclass(frozen=True)
class DraftSpec:
    """Immutable description of the purchase order record to build."""

    status: str
    lines: tuple[LineQuantity, ...]
    total_cost: int
    po_id: str = ""
    children: tuple[str, ...] = ()
    expires_at: str | None = None


def build_draft(po_input: PoInput, dc_id: str, spec: DraftSpec) -> PoDraft:
    """Combine PO input, chosen DC, and a spec into an immutable draft.

    Args:
        po_input (PoInput): Validated PO request fields.
        dc_id (str): Chosen distribution center identifier.
        spec (DraftSpec): Status, lines, cost, and identifiers of the record.

    Returns:
        PoDraft: Immutable PO draft ready to be reserved and stored.

    Raises:
        None.
    """
    return PoDraft(
        po_id=spec.po_id or po_input.po_id,
        store_id=po_input.store_id,
        dc_id=dc_id,
        status=spec.status,
        total_cost=spec.total_cost,
        lines=spec.lines,
        children=spec.children,
        expires_at=spec.expires_at,
    )


def plan_allocation(
    lines: AggregatedLines,
    available_of: Callable[[str], int],
    multiple_of: Callable[[str], int],
) -> PoAllocation:
    """Split each requested line into immediately reservable and backorder.

    The immediate quantity of each line is floored to a whole multiple of the
    SKU order multiple; the remainder is backordered.

    Args:
        lines (AggregatedLines): Requested quantities in first-seen order.
        available_of (Callable[[str], int]): Lookup of currently available EACH.
        multiple_of (Callable[[str], int]): Lookup of the SKU order multiple.

    Returns:
        PoAllocation: Immediate and backorder lines in first-seen order.

    Raises:
        None.
    """
    immediate: list[LineQuantity] = []
    backorder: list[LineQuantity] = []
    for sku_id, requested in lines:
        taken = immediate_each(available_of(sku_id), requested, multiple_of(sku_id))
        if taken > 0:
            immediate.append(LineQuantity(sku_id, taken))
        if requested - taken > 0:
            backorder.append(LineQuantity(sku_id, requested - taken))
    return PoAllocation(tuple(immediate), tuple(backorder))


def requested_each(lines: AggregatedLines) -> int:
    """Total requested quantity across aggregated lines.

    Args:
        lines (AggregatedLines): Aggregated requested SKU quantities.

    Returns:
        int: Sum of the requested quantities in EACH.

    Raises:
        None.
    """
    return sum(quantity for _, quantity in lines)


def as_line_quantities(lines: AggregatedLines) -> tuple[LineQuantity, ...]:
    """Convert aggregated pairs into immutable line value objects.

    Args:
        lines (AggregatedLines): Aggregated ``(sku_id, quantity_each)`` pairs.

    Returns:
        tuple[LineQuantity, ...]: Equivalent immutable line objects.

    Raises:
        None.
    """
    return tuple(LineQuantity(sku_id, quantity) for sku_id, quantity in lines)
