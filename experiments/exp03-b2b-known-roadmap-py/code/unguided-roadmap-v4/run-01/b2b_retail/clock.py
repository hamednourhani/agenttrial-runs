"""Deterministic, monotonic business clock and reservation TTL expiry.

The clock is a plain ``YYYY-MM-DD`` date that only ever moves forward.
``advance_clock`` is the only operation that triggers expiry: every active
(``RESERVED``) purchase order and every active fair-share allocation whose
``expires_at`` has been reached is released with full stock, lot and credit
restoration in deterministic ``(expires_at, id)`` order.
"""

from .allocation import ACTIVE as ALLOCATION_ACTIVE
from .errors import DomainError
from .orders import RESERVED
from .validation import require_date


class BusinessClock:
    """Mutable holder for the current business date (``None`` when unset)."""

    def __init__(self):
        self.now = None


class ClockService:
    """Business-clock operations plus TTL expiry of reservations."""

    def __init__(self, master, ledger, orders, allocation, lifecycle, clock):
        self.master = master
        self.ledger = ledger
        self.orders = orders
        self.allocation = allocation
        self.lifecycle = lifecycle
        self.clock = clock

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def set_clock(self, request):
        now = require_date(request, "now")
        if self.clock.now is not None and now < self.clock.now:
            raise DomainError(
                "VALIDATION_ERROR",
                f"clock cannot move backwards from {self.clock.now} to {now}",
            )
        self.clock.now = now
        return {"now": now}

    def get_clock(self, request):
        return {"now": self.clock.now}

    def advance_clock(self, request):
        to = require_date(request, "to")
        if self.clock.now is None:
            raise DomainError(
                "CLOCK_NOT_SET", "business clock must be set before advancing"
            )
        if to < self.clock.now:
            raise DomainError(
                "VALIDATION_ERROR",
                f"clock cannot move backwards from {self.clock.now} to {to}",
            )
        self.clock.now = to

        # Collect every active TTL candidate, then expire deterministically.
        candidates = []
        for po_id, po in self.orders.pos.items():
            if po["status"] != RESERVED:
                continue
            expires_at = po.get("expires_at")
            if expires_at is not None and expires_at <= to:
                candidates.append((expires_at, po_id, "po"))
        for allocation_id, allocation in self.allocation.allocations.items():
            if allocation.get("status") != ALLOCATION_ACTIVE:
                continue
            expires_at = allocation.get("expires_at")
            if expires_at is not None and expires_at <= to:
                candidates.append((expires_at, allocation_id, "allocation"))
        candidates.sort(key=lambda item: (item[0], item[1]))

        expired_ids = []
        released_total = 0
        refunded_total = 0
        for _expires_at, ident, kind in candidates:
            if kind == "po":
                released, refunded = self.lifecycle.expire_po(ident)
            else:
                released = self.allocation.expire_allocation(ident)
                refunded = 0
            expired_ids.append(ident)
            released_total += released
            refunded_total += refunded

        return {
            "now": to,
            "expired_ids": expired_ids,
            "released_each": released_total,
            "refunded_credit": refunded_total,
        }
