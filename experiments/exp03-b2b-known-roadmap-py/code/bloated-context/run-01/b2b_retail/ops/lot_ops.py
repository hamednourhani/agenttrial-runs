"""Lot-tracked DC inventory receipts and expired-lot quarantine operations.

``receive_lot`` creates a lot position and credits DC available stock from the
external vendor; ``quarantine_expired_lots`` moves the remaining available
stock of expired lots into ``LOSS:EXPIRED``. The shared position validation
lives here so the FEFO reservation operation reuses the same guards.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.clock import resolve_as_of_date
from b2b_retail.ledger import EXTERNAL_VENDOR, Transfer, dc_available_bucket
from b2b_retail.lookups import require_entity, require_unfrozen_position
from b2b_retail.lots import LOSS_EXPIRED_BUCKET, LotSeed, LotTarget, LotView
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_iso_date, require_non_empty_str
from b2b_retail.vendor_packs import convert_quantity, optional_supplier_id


def require_position(
    state: SystemState,
    request: dict[str, Any],
) -> tuple[LotTarget, dict[str, Any]]:
    """Validate the DC and SKU of a lot request and load the SKU entity.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request carrying dc_id and sku_id.

    Returns:
        tuple[LotTarget, dict[str, Any]]: Registered position target plus the
        SKU entity holding the unit packing factors.

    Raises:
        DomainError: If either identifier is invalid or unknown.
    """
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    return LotTarget(dc_id=dc["dc_id"], sku_id=sku["sku_id"]), sku


def receive_lot(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Record a lot receipt into DC available stock.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with lot, DC, SKU, quantity, unit,
            optional vendor ``supplier_id`` pack override, and expiry date.

    Returns:
        dict[str, Any]: The new lot position dictionary.

    Raises:
        DomainError: If a field is invalid, the lot id repeats, the supplier
            pack is unknown, or the position is frozen.
    """
    lot_id = require_non_empty_str(request.get("lot_id"), "lot_id")
    _reject_existing_lot(state, lot_id)
    target, sku = require_position(state, request)
    require_unfrozen_position(state, target.dc_id, target.sku_id)
    quantity_each = convert_quantity(
        state,
        sku,
        optional_supplier_id(request),
        request,
    )
    expiry_date = require_iso_date(request.get("expiry_date"), "expiry_date")
    seed = LotSeed(
        lot_id=lot_id,
        dc_id=target.dc_id,
        sku_id=target.sku_id,
        expiry_date=expiry_date,
        available_each=quantity_each,
    )
    view = state.lots.register(seed)
    _post_receipt(state, target, view)
    return view.to_dict()


def quarantine_expired_lots(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Move the remaining available stock of expired lots to ``LOSS:EXPIRED``.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with dc_id, sku_id, and the optional
            as_of_date (defaults to the business clock).

    Returns:
        dict[str, Any]: Quarantine summary with one entry per expired lot that
        still held available stock, ordered by lot id.

    Raises:
        DomainError: If the DC or SKU is unknown, the date is invalid, or
            neither as_of_date nor the business clock is set.
    """
    target, _sku = require_position(state, request)
    as_of_date = resolve_as_of_date(state.clock, request, True)
    expired = [
        view
        for view in state.lots.views_at(target.dc_id, target.sku_id)
        if view.is_expired_on(as_of_date) and view.available_each > 0
    ]
    entries = sorted(
        (_quarantine_lot(state, target, view) for view in expired),
        key=lambda entry: entry["lot_id"],
    )
    return {
        "dc_id": target.dc_id,
        "sku_id": target.sku_id,
        "as_of_date": as_of_date,
        "quarantined_each": sum(entry["quarantined_each"] for entry in entries),
        "lots": entries,
    }


def _reject_existing_lot(state: SystemState, lot_id: str) -> None:
    """Reject a lot identifier that is already stored.

    Args:
        state (SystemState): Owning system state.
        lot_id (str): Lot identifier required to be unused.

    Returns:
        None.

    Raises:
        DomainError: If the lot identifier already exists.
    """
    if state.lots.exists(lot_id):
        raise DomainError("DUPLICATE_ID", f"lot already exists: {lot_id}")


def _post_receipt(state: SystemState, target: LotTarget, view: LotView) -> None:
    """Credit DC available stock for a validated lot receipt.

    Args:
        state (SystemState): Owning system state.
        target (LotTarget): Position receiving the lot stock.
        view (LotView): Snapshot of the lot just registered, holding its EACH.

    Returns:
        None.

    Raises:
        None.
    """
    state.ledger.post_transfer(
        Transfer(
            base_id=f"LOT:{view.lot_id}",
            from_bucket=EXTERNAL_VENDOR,
            to_bucket=dc_available_bucket(target.dc_id),
            sku_id=target.sku_id,
            quantity_each=view.available_each,
        )
    )


def _quarantine_lot(
    state: SystemState,
    target: LotTarget,
    view: LotView,
) -> dict[str, Any]:
    """Quarantine one expired lot and record its loss movement.

    Args:
        state (SystemState): Owning system state.
        target (LotTarget): Position owning the lot.
        view (LotView): Snapshot of the expired lot with available stock.

    Returns:
        dict[str, Any]: Lot identifier plus the quarantined EACH quantity.

    Raises:
        None.
    """
    moved = state.lots.quarantine(view.lot_id)
    state.ledger.post_transfer(
        Transfer(
            base_id=f"QUARANTINE:{view.lot_id}",
            from_bucket=dc_available_bucket(target.dc_id),
            to_bucket=LOSS_EXPIRED_BUCKET,
            sku_id=target.sku_id,
            quantity_each=moved,
        )
    )
    return {"lot_id": view.lot_id, "quarantined_each": moved}
