"""Store replenishment purchase order submission and lookup.

Owns request intake, DC routing (explicit or affinity driven), the
reconciliation freeze guard, and lookup. All stock and credit effects are
delegated to ``po_fulfillment`` so rejections stay free of side effects.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.clock import resolve_ttl_expiry
from b2b_retail.dc_routing import is_blocked, select_full_dc, select_split_dc
from b2b_retail.lookups import require_entity, require_po
from b2b_retail.po import AggregatedLines, PoInput
from b2b_retail.po_fulfillment import (
    fulfil_all_or_nothing,
    fulfil_with_split,
    reject_existing_ids,
)
from b2b_retail.po_lines import ParsedLines, parse_ordered_lines
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_bool, require_int, require_non_empty_str


def submit_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Validate and submit a replenishment PO against one distribution center.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): PO request with store, price, lines, and the
            optional ``dc_id``, ``allow_split``, and ``ttl_days`` fields.

    Returns:
        dict[str, Any]: The stored root PO dictionary.

    Raises:
        DomainError: If validation, freeze, credit, or availability checks fail.
    """
    po_input = _parse_input(state, request)
    dc_id = _resolve_dc(state, po_input)
    _reject_frozen(state, dc_id, po_input.lines)
    if not po_input.allow_split:
        return fulfil_all_or_nothing(state, po_input, dc_id)
    return fulfil_with_split(state, po_input, dc_id)


def get_po(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Return a previously submitted replenishment PO.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying the po_id.

    Returns:
        dict[str, Any]: Copy of the stored PO dictionary.

    Raises:
        DomainError: If the PO identifier is invalid or unknown.
    """
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    return require_po(state, po_id)


def _parse_input(state: SystemState, request: dict[str, Any]) -> PoInput:
    """Validate every request field into an immutable PO input.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw submit_po request.

    Returns:
        PoInput: Validated PO request fields.

    Raises:
        DomainError: If any field is invalid or the po_id already exists.
    """
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    reject_existing_ids(state, (po_id,))
    store = require_entity(state, request, "store")
    dc_id = _optional_dc_id(state, request)
    unit_price = require_int(request.get("unit_price"), "unit_price", 0)
    parsed = _parse_lines(state, request)
    return PoInput(
        po_id=po_id,
        store_id=store["store_id"],
        unit_price=unit_price,
        lines=parsed.lines,
        dc_id=dc_id,
        allow_split=_optional_allow_split(request),
        expires_at=resolve_ttl_expiry(state.clock, request),
        suppliers=parsed.suppliers,
    )


def _optional_dc_id(state: SystemState, request: dict[str, Any]) -> str | None:
    """Resolve the optional explicit DC identifier of a request.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw submit_po request.

    Returns:
        str | None: Registered DC identifier, or ``None`` when omitted.

    Raises:
        DomainError: If a supplied DC identifier is invalid or unknown.
    """
    raw_dc_id = request.get("dc_id")
    if raw_dc_id is None:
        return None
    return require_entity(state, {"dc_id": raw_dc_id}, "dc")["dc_id"]


def _optional_allow_split(request: dict[str, Any]) -> bool:
    """Read the optional ``allow_split`` flag, defaulting to ``False``.

    Args:
        request (dict[str, Any]): Raw submit_po request.

    Returns:
        bool: Strictly validated flag value.

    Raises:
        DomainError: If the flag is present but not a strict bool.
    """
    if "allow_split" not in request:
        return False
    return require_bool(request.get("allow_split"), "allow_split")


def _parse_lines(state: SystemState, request: dict[str, Any]) -> ParsedLines:
    """Validate PO lines and merge repeated SKUs in first-seen order.

    Each line converts through its optional vendor ``supplier_id`` pack, then
    every aggregated SKU quantity must respect the SKU order multiple.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): PO request carrying the raw lines list.

    Returns:
        ParsedLines: Aggregated quantities plus the supplier charged per SKU.

    Raises:
        DomainError: If the lines list, any line, or an aggregated quantity
            violates a pack or order-multiple rule.
    """
    return parse_ordered_lines(state, request)


def _resolve_dc(state: SystemState, po_input: PoInput) -> str:
    """Choose the DC serving the PO, using affinity routing when needed.

    Args:
        state (SystemState): Owning system state.
        po_input (PoInput): Validated PO request fields.

    Returns:
        str: Selected distribution center identifier.

    Raises:
        DomainError: If no eligible affinity DC exists.
    """
    if po_input.dc_id is not None:
        return po_input.dc_id
    if po_input.allow_split:
        return select_split_dc(state, po_input.store_id, po_input.lines)
    return select_full_dc(state, po_input.store_id, po_input.lines)


def _reject_frozen(state: SystemState, dc_id: str, lines: AggregatedLines) -> None:
    """Reject a PO touching any SKU frozen at the chosen DC.

    Args:
        state (SystemState): Owning system state.
        dc_id (str): Chosen distribution center identifier.
        lines (AggregatedLines): Aggregated requested SKU quantities.

    Returns:
        None.

    Raises:
        DomainError: If any requested SKU is frozen at the DC.
    """
    if is_blocked(state, dc_id, lines):
        raise DomainError("FROZEN_STOCK", f"Reconciliation freeze blocks PO stock at {dc_id}.")
