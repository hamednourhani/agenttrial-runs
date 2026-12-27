"""Automatic expiry of reservations and allocations when the clock advances.

Every active reservation (a ``RESERVED`` PO with an expiry date) and every
active fair-share allocation whose ``expires_at`` is on or before the target
date is released with full release semantics, in deterministic
``(expires_at, id)`` order.

Module Attributes:
    KIND_PO (str): Candidate kind of an expiring purchase order.
    KIND_ALLOCATION (str): Candidate kind of an expiring allocation.
    EXPIRED_STATUS (str): Status written to expired POs and allocations.
"""

from __future__ import annotations

from dataclasses import dataclass

from b2b_retail.lookups import require_po
from b2b_retail.outbox import EventQuantum, PO_EXPIRED, record_po_event
from b2b_retail.po_hierarchy import refresh_root_after_child_change
from b2b_retail.repositories import ALLOCATION_ACTIVE, ALLOCATION_EXPIRED
from b2b_retail.reservation_release import (
    EXPIRED_STATUS,
    RESERVED_STATUS,
    release_allocation_stock,
    release_po,
    require_releasable_allocation,
    require_releasable_po,
)
from b2b_retail.state import SystemState

KIND_PO = "po"
KIND_ALLOCATION = "allocation"


@dataclass(frozen=True)
class ExpiryCandidate:
    """Immutable reservation due to expire.

    Attributes:
        kind (str): ``KIND_PO`` or ``KIND_ALLOCATION``.
        identifier (str): PO or allocation identifier.
        expires_at (str): Expiry ``YYYY-MM-DD`` date of the reservation.
    """

    kind: str
    identifier: str
    expires_at: str


def due(state: SystemState, to_date: str) -> tuple[ExpiryCandidate, ...]:
    """Collect every reservation due on or before a date.

    Args:
        state (SystemState): Owning system state.
        to_date (str): Validated ``YYYY-MM-DD`` date the clock moves to.

    Returns:
        tuple[ExpiryCandidate, ...]: Candidates ordered by
        ``(expires_at, identifier)``.

    Raises:
        None.
    """
    candidates = _due_pos(state, to_date) + _due_allocations(state, to_date)
    return tuple(sorted(candidates, key=lambda candidate: (candidate.expires_at, candidate.identifier)))


def apply(state: SystemState, candidates: tuple[ExpiryCandidate, ...]) -> tuple[list[str], int, int]:
    """Expire every candidate reservation, validating releases first.

    Args:
        state (SystemState): Owning system state.
        candidates (tuple[ExpiryCandidate, ...]): Ordered candidates to expire.

    Returns:
        tuple[list[str], int, int]: Expired identifiers in execution order,
        total released EACH, and total refunded credit.

    Raises:
        DomainError: If a reserved position cannot cover its release.
    """
    _require_releasable(state, candidates)
    expired_ids: list[str] = []
    released = 0
    refunded = 0
    for candidate in candidates:
        if candidate.kind == KIND_PO:
            candidate_released, candidate_refunded = _expire_po(state, candidate.identifier)
        else:
            candidate_released, candidate_refunded = _expire_allocation(state, candidate.identifier)
        expired_ids.append(candidate.identifier)
        released += candidate_released
        refunded += candidate_refunded
    return expired_ids, released, refunded


def _due_pos(state: SystemState, to_date: str) -> list[ExpiryCandidate]:
    """Collect active POs whose reservation expires by a date.

    Args:
        state (SystemState): Owning system state.
        to_date (str): Validated ``YYYY-MM-DD`` target date.

    Returns:
        list[ExpiryCandidate]: Due purchase order candidates.

    Raises:
        None.
    """
    due_pos: list[ExpiryCandidate] = []
    for po in state.list_pos():
        if po["status"] != RESERVED_STATUS:
            continue
        expires_at = state.reservations.expires_at(po["po_id"])
        if expires_at is not None and expires_at <= to_date:
            due_pos.append(ExpiryCandidate(KIND_PO, po["po_id"], expires_at))
    return due_pos


def _due_allocations(state: SystemState, to_date: str) -> list[ExpiryCandidate]:
    """Collect active allocations that expire by a date.

    Args:
        state (SystemState): Owning system state.
        to_date (str): Validated ``YYYY-MM-DD`` target date.

    Returns:
        list[ExpiryCandidate]: Due allocation candidates.

    Raises:
        None.
    """
    due_allocations: list[ExpiryCandidate] = []
    for record in state.allocations.list_all():
        expires_at = record.get("expires_at")
        if record.get("status") != ALLOCATION_ACTIVE or expires_at is None:
            continue
        if expires_at <= to_date:
            due_allocations.append(ExpiryCandidate(KIND_ALLOCATION, record["allocation_id"], expires_at))
    return due_allocations


def _require_releasable(state: SystemState, candidates: tuple[ExpiryCandidate, ...]) -> None:
    """Verify every candidate can release its stock before any mutation.

    Args:
        state (SystemState): Owning system state.
        candidates (tuple[ExpiryCandidate, ...]): Candidates about to expire.

    Returns:
        None.

    Raises:
        DomainError: If a reserved bucket cannot cover a candidate release.
    """
    for candidate in candidates:
        if candidate.kind == KIND_PO:
            require_releasable_po(state, require_po(state, candidate.identifier))
        else:
            require_releasable_allocation(state, state.allocations.get(candidate.identifier))


def _expire_po(state: SystemState, po_id: str) -> tuple[int, int]:
    """Release one expiring PO, mark it expired, and record its event.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier to expire.

    Returns:
        tuple[int, int]: Released EACH quantity and refunded credit amount.

    Raises:
        DomainError: If the purchase order does not exist.
    """
    po = require_po(state, po_id)
    released, refunded = release_po(state, po, "EXPIRE")
    state.set_po_status(po_id, EXPIRED_STATUS)
    refresh_root_after_child_change(state, po_id)
    record_po_event(state, PO_EXPIRED, po, EventQuantum(released, refunded))
    return released, refunded


def _expire_allocation(state: SystemState, allocation_id: str) -> tuple[int, int]:
    """Release one expiring allocation and mark it expired.

    Args:
        state (SystemState): Owning system state.
        allocation_id (str): Allocation identifier to expire.

    Returns:
        tuple[int, int]: Released EACH quantity and zero refunded credit.

    Raises:
        DomainError: If the allocation does not exist.
    """
    record = state.allocations.get(allocation_id)
    released = release_allocation_stock(state, record, "EXPIRE")
    state.allocations.set_status(allocation_id, ALLOCATION_EXPIRED)
    return released, 0
