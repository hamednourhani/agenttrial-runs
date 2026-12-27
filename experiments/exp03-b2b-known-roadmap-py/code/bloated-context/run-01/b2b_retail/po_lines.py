"""Shared validation and aggregation of purchase order request lines.

``submit_po`` and ``amend_po`` accept the same line payload, so the parsing,
vendor-pack conversion, first-seen SKU aggregation, and supplier attribution
live here once.

Module Attributes:
    AggregatedLines (type): Re-export of the ordered ``(sku_id, quantity_each)``
        pair tuple used by PO operations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.credit import resolve_supplier_id
from b2b_retail.lookups import require_entity
from b2b_retail.ordering import require_order_multiple
from b2b_retail.po import AggregatedLines
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.vendor_packs import convert_quantity, optional_supplier_id


@dataclass(frozen=True)
class ParsedLines:
    """Aggregated PO lines plus the supplier charged for each SKU.

    Attributes:
        lines (AggregatedLines): Aggregated ``(sku_id, quantity_each)`` pairs.
        suppliers (tuple[tuple[str, str], ...]): First-seen ``(sku_id,
            supplier_id)`` pairs, one per aggregated SKU.
    """

    lines: AggregatedLines
    suppliers: tuple[tuple[str, str], ...]


def parse_lines(state: SystemState, request: dict[str, Any]) -> ParsedLines:
    """Validate PO lines and merge repeated SKUs in first-seen order.

    Each line converts through its optional vendor ``supplier_id`` pack, and the
    supplier charged for a SKU is the ``supplier_id`` of its first occurrence
    when provided, otherwise the SKU default supplier.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the raw ``lines`` list.

    Returns:
        ParsedLines: Aggregated SKU quantities and their charged suppliers.

    Raises:
        DomainError: If the lines list or any line is malformed, a SKU is
            unknown, or a line quantity/unit fails validation.
    """
    raw_lines = request.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise DomainError("VALIDATION_ERROR", "lines must be a non-empty list.")
    aggregated: dict[str, int] = {}
    suppliers: dict[str, str] = {}
    for raw_line in raw_lines:
        sku, quantity_each, supplier_id = _parse_line(state, raw_line)
        sku_id = sku["sku_id"]
        aggregated[sku_id] = aggregated.get(sku_id, 0) + quantity_each
        suppliers.setdefault(sku_id, supplier_id)
    return ParsedLines(tuple(aggregated.items()), tuple(suppliers.items()))


def parse_ordered_lines(state: SystemState, request: dict[str, Any]) -> ParsedLines:
    """Aggregate request lines and enforce the SKU order multiple per line.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the raw ``lines`` list.

    Returns:
        ParsedLines: Aggregated SKU quantities and their charged suppliers.

    Raises:
        DomainError: If line parsing fails or an aggregated quantity violates
            the configured SKU order multiple.
    """
    parsed = parse_lines(state, request)
    for sku_id, quantity_each in parsed.lines:
        require_order_multiple(state, sku_id, quantity_each)
    return parsed


def _parse_line(
    state: SystemState,
    raw_line: Any,
) -> tuple[dict[str, Any], int, str]:
    """Validate one raw PO line into its SKU, quantity, and charged supplier.

    Args:
        state (SystemState): Owning system state.
        raw_line (Any): Raw line entry of the request.

    Returns:
        tuple[dict[str, Any], int, str]: Registered SKU entity, integral
        quantity in EACH, and supplier charged for the line.

    Raises:
        DomainError: If the line is not a dict, its SKU is unknown, or its
            quantity/unit fails validation.
    """
    if not isinstance(raw_line, dict):
        raise DomainError("VALIDATION_ERROR", "each line must be a dict.")
    sku = require_entity(state, raw_line, "sku")
    explicit_supplier_id = optional_supplier_id(raw_line)
    quantity_each = convert_quantity(state, sku, explicit_supplier_id, raw_line)
    return sku, quantity_each, resolve_supplier_id(sku, explicit_supplier_id)
