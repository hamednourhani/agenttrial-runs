"""Deterministic, monotonic business clock and reservation TTL expiry.

The clock is a strict ISO ``YYYY-MM-DD`` date stored on ``SystemState``. It can
be set once and only ever moved forward. Advancing it auto-expires every
active reservation (``RESERVED`` store PO) and every active fair-share
allocation whose ``expires_at`` has been reached, using the shared release
semantics from :mod:`b2b_retail.release`.
"""

import datetime

from . import outbox, release
from .errors import DomainError
from .validation import get_iso_date, get_optional_iso_date, get_positive_int

PO_STATUS_RESERVED = release.PO_STATUS_RESERVED
PO_STATUS_EXPIRED = release.PO_STATUS_EXPIRED


# --- Cross-cutting field helpers --------------------------------------------
def resolve_expiry(state, request):
    """Return ``expires_at`` for an optional ``ttl_days`` field (or ``None``).

    Absent/``None`` means the reservation never expires. Otherwise the TTL must
    be a strict ``int >= 1`` and the business clock must already be set.
    """
    if "ttl_days" not in request or request["ttl_days"] is None:
        return None
    ttl_days = get_positive_int(request, "ttl_days")
    now = state.business_clock
    if now is None:
        raise DomainError(
            "INVALID_STATE",
            "the business clock must be set before ttl_days can be applied",
        )
    base = datetime.date(
        int(now[0:4]), int(now[5:7]), int(now[8:10])
    )
    return (base + datetime.timedelta(days=ttl_days)).isoformat()


def resolve_as_of_date(state, request, required=True):
    """Resolve an optional ``as_of_date``, defaulting to the business clock.

    An explicit date always wins. When both the field and the clock are unset
    the request is rejected (``required=True``) or ``None`` is returned
    (``required=False``, used by ``get_atp``'s legacy no-expiry-filter mode).
    """
    as_of_date = get_optional_iso_date(request, "as_of_date")
    if as_of_date is not None:
        return as_of_date
    now = state.business_clock
    if now is not None:
        return now
    if required:
        raise DomainError(
            "INVALID_ARGUMENT",
            "as_of_date is required when the business clock is not set",
        )
    return None


# --- Clock operations -------------------------------------------------------
def op_set_clock(state, request):
    now = get_iso_date(request, "now")
    current = state.business_clock
    if current is not None and now < current:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"business clock cannot move backwards: {now} < {current}",
        )
    state.business_clock = now
    return {"now": now}


def op_get_clock(state, request):
    return {"now": state.business_clock}


def _expiring_candidates(state, to):
    """Active reservations/allocation due on or before *to*, deterministically."""
    candidates = []
    for po_id, po in state.pos.items():
        if po["status"] != PO_STATUS_RESERVED:
            continue
        expires_at = state.po_expiry.get(po_id)
        if expires_at is None or expires_at > to:
            continue
        candidates.append((expires_at, po_id, "po"))
    for allocation_id, allocation in state.allocations.items():
        if allocation.get("status") != release.ALLOCATION_ACTIVE:
            continue
        expires_at = allocation.get("expires_at")
        if expires_at is None or expires_at > to:
            continue
        candidates.append((expires_at, allocation_id, "allocation"))
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates


def op_advance_clock(state, request):
    to = get_iso_date(request, "to")
    current = state.business_clock
    if current is None:
        raise DomainError(
            "INVALID_STATE",
            "the business clock is not set; call set_clock first",
        )
    if to < current:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"business clock cannot move backwards: {to} < {current}",
        )
    state.business_clock = to

    expired_ids = []
    released_each = 0
    refunded_credit = 0
    for expires_at, identifier, kind in _expiring_candidates(state, to):
        if kind == "po":
            po = state.pos.get(identifier)
            if po is None or po["status"] != PO_STATUS_RESERVED:
                continue
            released, refunded = release.release_po(state, po, "EXPIRE")
            po["status"] = PO_STATUS_EXPIRED
            release.sync_root_after_expiry(state, identifier)
            outbox.emit_po_event(
                state, outbox.EVENT_PO_EXPIRED, identifier, po, released, refunded
            )
        else:
            allocation = state.allocations.get(identifier)
            if allocation is None:
                continue
            if allocation.get("status") != release.ALLOCATION_ACTIVE:
                continue
            released = release.release_allocation(state, allocation, "EXPIRE")
            refunded = 0
            allocation["status"] = release.ALLOCATION_EXPIRED
        expired_ids.append(identifier)
        released_each += released
        refunded_credit += refunded

    return {
        "now": to,
        "expired_ids": expired_ids,
        "released_each": released_each,
        "refunded_credit": refunded_credit,
    }
