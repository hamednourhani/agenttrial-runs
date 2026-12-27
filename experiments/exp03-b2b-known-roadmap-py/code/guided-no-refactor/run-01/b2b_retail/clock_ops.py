"""Business clock operations: set/get the clock and expire due reservations on advance."""

from __future__ import annotations

from typing import Any

from .clock import CLOCK_NOT_SET, BusinessClock
from .contract import DomainError
from .fair_share import FairShareService
from .outbox import PO_EXPIRED, EventOutbox
from .purchase_orders import STATUS_EXPIRED, PurchaseOrder, PurchaseOrderBook
from .releases import ReleaseOutcome, ReleaseService
from .validation import INVALID_ARGUMENT, require_iso_date

_KIND_PO = "po"
_KIND_ALLOCATION = "allocation"


class ClockService:
    """Owns `set_clock`, `get_clock`, and `advance_clock` (auto-expiring due reservations)."""

    def __init__(
        self,
        clock: BusinessClock,
        orders: PurchaseOrderBook,
        releases: ReleaseService,
        fair_share: FairShareService,
        outbox: EventOutbox,
    ) -> None:
        self._clock = clock
        self._orders = orders
        self._releases = releases
        self._fair_share = fair_share
        self._outbox = outbox

    def set_clock(self, request: dict[str, Any]) -> dict[str, Any]:
        """Set the initial business date or move it forward (without triggering expiry)."""
        return {"now": self._clock.set(require_iso_date(request, "now"))}

    def get_clock(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"now": self._clock.now()}

    def advance_clock(self, request: dict[str, Any]) -> dict[str, Any]:
        """Move the clock forward and expire every reservation due on or before `to`."""
        target = require_iso_date(request, "to")
        current = self._clock.now()
        if current is None:
            raise DomainError(
                CLOCK_NOT_SET, "The business clock must be set before it can advance."
            )
        if target < current:
            raise DomainError(
                INVALID_ARGUMENT,
                f"'to' ({target}) must not be earlier than the current clock ({current}).",
            )

        due = self._due_reservations(target)
        self._require_releasable(due)
        self._clock.set(target)

        expired_ids: list[str] = []
        expired_orders: list[tuple[PurchaseOrder, ReleaseOutcome]] = []
        released_each = 0
        refunded_credit = 0
        for _, entity_id, kind in due:
            if kind == _KIND_PO:
                order = self._orders.get(entity_id)
                outcome = self._releases.release_full(
                    order, STATUS_EXPIRED, f"EXPIRE:{entity_id}"
                )
                self._orders.rollup_parent_status(entity_id)
                expired_orders.append((order, outcome))
                released_each += outcome.released_each
                refunded_credit += outcome.refunded_credit
            else:
                released_each += self._fair_share.expire_allocation(entity_id)
            expired_ids.append(entity_id)
        for order, outcome in expired_orders:
            self._outbox.append_for_po(
                PO_EXPIRED,
                order,
                quantity_each=outcome.released_each,
                amount=outcome.refunded_credit,
            )
        return {
            "now": target,
            "expired_ids": expired_ids,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    # --- helpers ---------------------------------------------------------

    def _due_reservations(self, target: str) -> list[tuple[str, str, str]]:
        """Every reservation due on or before `target`, ordered by `(expires_at, id)`."""
        due: list[tuple[str, str, str]] = []
        for order in self._orders.reserved_reservations():
            if order.expires_at is not None and order.expires_at <= target:
                due.append((order.expires_at, order.po_id, _KIND_PO))
        for allocation in self._fair_share.active_allocations():
            if allocation.expires_at is not None and allocation.expires_at <= target:
                due.append((allocation.expires_at, allocation.allocation_id, _KIND_ALLOCATION))
        due.sort(key=lambda entry: (entry[0], entry[1]))
        return due

    def _require_releasable(self, due: list[tuple[str, str, str]]) -> None:
        """Reject the whole advance before any effect when a due release cannot be posted."""
        for _, entity_id, kind in due:
            if kind == _KIND_PO:
                self._releases.require_releasable(self._orders.get(entity_id))
            else:
                self._fair_share.require_releasable(entity_id)
