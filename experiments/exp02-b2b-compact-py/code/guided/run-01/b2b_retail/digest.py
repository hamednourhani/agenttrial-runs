"""Deterministic state digest for convergence checks.

`DigestService` is a read-only projection: it re-keys the owning registries'
state into sorted, zero-free dictionaries so two systems (or one system before
and after a checkpoint restore, a replay, or a permuted batch order) compare
equal exactly when their observable financial, inventory, and lifecycle state
agrees.
"""

from __future__ import annotations

from typing import Any

from .contract import Handler, Request
from .credit import CreditRegistry
from .ledger import StockLedger
from .outbox import EventOutbox
from .replenishment import ReplenishmentService

# Bucket prefixes that count as internal stock positions of the digest.
INTERNAL_BUCKET_PREFIXES: tuple[str, ...] = ("DC:", "IN_TRANSIT", "STORE:")


def is_internal_bucket(bucket: str) -> bool:
    """Whether `bucket` is an internal stock position (not an external/loss one)."""
    return bucket.startswith(INTERNAL_BUCKET_PREFIXES)


def _pair_key(first: str, second: str) -> str:
    """One composite digest key: `"<first>|<second>"`."""
    return f"{first}|{second}"


class DigestService:
    """Read-only deterministic summary of balances, credit, POs, and log counts."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        credit: CreditRegistry,
        replenishment: ReplenishmentService,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._credit = credit
        self._replenishment = replenishment
        self._outbox = outbox

    def state_digest(self) -> dict[str, Any]:
        """The canonical summary snapshot: every map sorted, every zero omitted."""
        return {
            "balances": self._balances(),
            "credit_used": self._credit_used(),
            "po_statuses": self._po_statuses(),
            "outbox_count": self._outbox.count,
            "movement_count": self._ledger.movement_count,
        }

    def _balances(self) -> dict[str, int]:
        """Materialized internal-bucket balances, keyed `"<bucket>|<sku_id>"`."""
        entries = {
            _pair_key(bucket, sku_id): quantity_each
            for bucket, sku_id, quantity_each in self._ledger.balance_entries()
            if quantity_each != 0 and is_internal_bucket(bucket)
        }
        return {key: entries[key] for key in sorted(entries)}

    def _credit_used(self) -> dict[str, int]:
        """Non-zero store credit consumption, keyed `"<store_id>|<supplier_id>"`."""
        entries = {
            _pair_key(store_id, supplier_id): amount
            for store_id, supplier_id, amount in self._credit.used_entries()
            if amount != 0
        }
        return {key: entries[key] for key in sorted(entries)}

    def _po_statuses(self) -> dict[str, str]:
        """Every stored PO's status, ordered by `po_id`."""
        return {
            order.po_id: order.status for order in self._replenishment.orders()
        }


# --- operation handlers ---------------------------------------------------


def _get_state_digest(service: DigestService, request: Request) -> dict[str, Any]:
    return service.state_digest()


def handlers(service: DigestService) -> dict[str, Handler]:
    return {"get_state_digest": lambda request: _get_state_digest(service, request)}
