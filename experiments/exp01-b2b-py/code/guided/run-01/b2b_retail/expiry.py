"""Clock-driven reservation expiry: due reservations and grants are released.

A reservation (a `RESERVED` store PO) and a fair-share allocation may each carry
an `expires_at` date. When the business clock moves past that date, both are
released with full release semantics through the services that own them, so
expiry can never diverge from cancellation.
"""

from __future__ import annotations

from dataclasses import dataclass

from b2b_retail.allocation import FairShareService
from b2b_retail.ledger import MovementStamp
from b2b_retail.po_changes import PoChangeService
from b2b_retail.replenishment import PurchaseOrderBook

KIND_PO = "PO"
KIND_ALLOCATION = "ALLOCATION"


@dataclass(frozen=True)
class ExpirySweep:
    """What one expiry sweep expired and released, in expiry order."""

    expired_ids: tuple[str, ...]
    released_each: int
    refunded_credit: int


class ReservationExpiry:
    """Expires every active reservation and allocation already due on a date."""

    def __init__(
        self,
        orders: PurchaseOrderBook,
        po_changes: PoChangeService,
        allocations: FairShareService,
    ) -> None:
        self._orders = orders
        self._po_changes = po_changes
        self._allocations = allocations

    def expire_due(self, as_of_date: str, *, stamp: MovementStamp) -> ExpirySweep:
        """Expire everything due on or before `as_of_date`, in `(expires_at, id)` order.

        Each due item is released by the service that owns it, so an expired PO
        releases like a cancelled one (stock back to AVAILABLE, FEFO lots
        restored, credit refunded) and an expired allocation releases like a
        released one. Every released movement carries the advancing request's
        `stamp`, so an expiry is always traced back to the clock advance.
        """
        expired_ids: list[str] = []
        released_each = 0
        refunded_credit = 0
        for kind, item_id in self._due_items(as_of_date):
            if kind == KIND_PO:
                released, refunded = self._po_changes.expire(item_id, stamp=stamp)
            else:
                released, refunded = self._allocations.expire(item_id, stamp=stamp), 0
            expired_ids.append(item_id)
            released_each += released
            refunded_credit += refunded
        return ExpirySweep(
            expired_ids=tuple(expired_ids),
            released_each=released_each,
            refunded_credit=refunded_credit,
        )

    def _due_items(self, as_of_date: str) -> tuple[tuple[str, str], ...]:
        """List the due `(kind, id)` pairs, ordered by `(expires_at, id)`."""
        entries = [
            (expires_at, item_id, KIND_PO)
            for expires_at, item_id in self._orders.due_for_expiry(as_of_date)
        ]
        entries.extend(
            (expires_at, allocation_id, KIND_ALLOCATION)
            for expires_at, allocation_id in self._allocations.due_for_expiry(
                as_of_date
            )
        )
        return tuple(
            (kind, item_id)
            for _, item_id, kind in sorted(
                entries, key=lambda entry: (entry[0], entry[1], entry[2])
            )
        )
