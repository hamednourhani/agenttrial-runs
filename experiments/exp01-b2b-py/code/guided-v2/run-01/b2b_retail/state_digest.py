"""Canonical state digest: one deterministic snapshot of the observable state.

The digest summarizes the system's internal inventory balances, committed
store credit, purchase-order lifecycle and log positions in one comparable
mapping, so callers can verify that checkpoints, replays and permuted event
execution orders converge on the same state.

It is strictly read-only: every figure comes from its owning book's public
read accessor (``StockLedger.internal_balances``, ``CreditBook.used_balances``,
``PurchaseOrderBook.orders``, ``EventOutbox.last_seq`` and
``StockLedger.movement_count``), so no rule is restated here and no state is
ever mutated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .credit import CreditBook
from .ledger import StockLedger
from .outbox import EventOutbox
from .purchase_orders import PurchaseOrderBook


@dataclass(frozen=True)
class StateDigest:
    """The canonical, key-sorted summary of one system instance's observable state."""

    balances: dict[str, int]
    credit_used: dict[str, int]
    po_statuses: dict[str, str]
    outbox_count: int
    movement_count: int

    def as_dict(self) -> dict[str, Any]:
        """Return a fresh dict in the exact ``get_state_digest`` response schema."""
        return {
            "balances": dict(self.balances),
            "credit_used": dict(self.credit_used),
            "po_statuses": dict(self.po_statuses),
            "outbox_count": self.outbox_count,
            "movement_count": self.movement_count,
        }


def po_statuses(orders: PurchaseOrderBook) -> dict[str, str]:
    """Return every stored order's status keyed by ``po_id``, sorted by key."""
    return {
        order.po_id: order.status
        for order in sorted(orders.orders(), key=lambda order: order.po_id)
    }


class StateDigestService:
    """Read-only snapshot of balances, credit, PO statuses and both log positions."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._outbox = outbox

    def digest(self) -> StateDigest:
        """Return the current canonical state digest."""
        return StateDigest(
            balances=self._ledger.internal_balances(),
            credit_used=self._credit.used_balances(),
            po_statuses=po_statuses(self._orders),
            outbox_count=self._outbox.last_seq,
            movement_count=self._ledger.movement_count,
        )
