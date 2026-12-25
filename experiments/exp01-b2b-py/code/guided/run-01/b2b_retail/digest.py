"""Canonical state digest: one deterministic summary of a system's state.

Every figure comes straight from the book that owns it \u2014 the ledger's balance
projection and movement count, the credit book's usage buckets, the PO book's
statuses and the outbox's event count \u2014 and every mapping is reported in sorted
key order, so two systems that reached the same state (by replay, from a
checkpoint or through a permuted event order) report the very same digest.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.credit import CreditBook
from b2b_retail.ledger import StockLedger, is_internal_bucket
from b2b_retail.outbox import EventOutbox
from b2b_retail.replenishment import PurchaseOrderBook

DIGEST_KEY_SEPARATOR = "|"


def digest_key(*parts: str) -> str:
    """Join the parts of one digest mapping key (`<bucket>|<sku_id>` etc.)."""
    return DIGEST_KEY_SEPARATOR.join(parts)


@dataclass(frozen=True)
class StateDigest:
    """A deterministic snapshot of the observable financial, inventory and lifecycle state."""

    balances: tuple[tuple[str, int], ...]
    credit_used: tuple[tuple[str, int], ...]
    po_statuses: tuple[tuple[str, str], ...]
    outbox_count: int
    movement_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "balances": dict(self.balances),
            "credit_used": dict(self.credit_used),
            "po_statuses": dict(self.po_statuses),
            "outbox_count": self.outbox_count,
            "movement_count": self.movement_count,
        }


class StateDigestService:
    """Builds the canonical digest from the books that own each figure."""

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

    def get(self) -> StateDigest:
        """Report the sorted non-zero internal balances, credit usage, PO statuses and counts."""
        return StateDigest(
            balances=tuple(
                sorted(
                    (digest_key(bucket, sku_id), quantity)
                    for bucket, sku_id, quantity in self._ledger.non_zero_balances()
                    if is_internal_bucket(bucket)
                )
            ),
            credit_used=tuple(
                sorted(
                    (digest_key(store_id, supplier_id), amount)
                    for store_id, supplier_id, amount in self._credit.non_zero_used()
                )
            ),
            po_statuses=tuple(
                sorted(
                    (order.po_id, order.status)
                    for order in self._orders.all_orders()
                )
            ),
            outbox_count=self._outbox.count(),
            movement_count=self._ledger.movement_count(),
        )
