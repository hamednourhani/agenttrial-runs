"""Ledger reconciliation: drift simulation, detection/freeze, and projection rebuild."""

from .errors import DomainError
from .master_data import require_dc, require_sku
from .validation import (
    dc_available_bucket,
    dc_reserved_bucket,
    get_nonempty_str,
    get_strict_int,
)


# --- Freeze registry helpers (used by replenishment routing) ----------------
def is_frozen(state, dc_id, sku_id):
    """True when ``(dc_id, sku_id)`` is frozen pending reconciliation."""
    return (dc_id, sku_id) in state.frozen


def freeze(state, dc_id, sku_id):
    state.frozen.add((dc_id, sku_id))


def unfreeze(state, dc_id, sku_id):
    state.frozen.discard((dc_id, sku_id))


# --- Operations -------------------------------------------------------------
def _require_drift_delta(request):
    delta = get_strict_int(request, "delta_each")
    if delta == 0:
        raise DomainError("INVALID_ARGUMENT", "delta_each must be a non-zero integer")
    return delta


def op_inject_balance_drift(state, request):
    bucket = get_nonempty_str(request, "bucket")
    sku_id = get_nonempty_str(request, "sku_id")
    require_sku(state, sku_id)
    delta = _require_drift_delta(request)
    materialized = state.ledger.adjust_materialized(bucket, sku_id, delta)
    return {"bucket": bucket, "sku_id": sku_id, "materialized_each": materialized}


def op_reconcile_sku(state, request):
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    require_dc(state, dc_id)
    require_sku(state, sku_id)

    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)

    available_materialized = state.ledger.balance(available_bucket, sku_id)
    available_replayed = state.ledger.replayed_balance(available_bucket, sku_id)
    reserved_materialized = state.ledger.balance(reserved_bucket, sku_id)
    reserved_replayed = state.ledger.replayed_balance(reserved_bucket, sku_id)

    drift_detected = (
        available_materialized != available_replayed
        or reserved_materialized != reserved_replayed
    )
    if drift_detected:
        freeze(state, dc_id, sku_id)
    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "drift_detected": drift_detected,
        "frozen": is_frozen(state, dc_id, sku_id),
        "available_materialized": available_materialized,
        "available_replayed": available_replayed,
        "reserved_materialized": reserved_materialized,
        "reserved_replayed": reserved_replayed,
    }


def op_rebuild_projection(state, request):
    dc_id = get_nonempty_str(request, "dc_id")
    sku_id = get_nonempty_str(request, "sku_id")
    require_dc(state, dc_id)
    require_sku(state, sku_id)

    available_bucket = dc_available_bucket(dc_id)
    reserved_bucket = dc_reserved_bucket(dc_id)
    available_each = state.ledger.replayed_balance(available_bucket, sku_id)
    reserved_each = state.ledger.replayed_balance(reserved_bucket, sku_id)
    state.ledger.set_materialized(available_bucket, sku_id, available_each)
    state.ledger.set_materialized(reserved_bucket, sku_id, reserved_each)
    unfreeze(state, dc_id, sku_id)
    return {
        "dc_id": dc_id,
        "sku_id": sku_id,
        "frozen": False,
        "available_each": available_each,
        "reserved_each": reserved_each,
    }
