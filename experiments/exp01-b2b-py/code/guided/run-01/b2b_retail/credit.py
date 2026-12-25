"""Per-`(store, supplier)` credit limits and cumulative credit consumption.

Every store holds one credit bucket per supplier: the effective limit of a pair
is the store's registered `credit_limit` until `set_supplier_credit` overrides
it, and consumption is tracked separately per pair so one supplier's exposure
never eats another's headroom.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from b2b_retail.errors import insufficient_credit
from b2b_retail.master_data import MasterData, Store

CreditKey = tuple[str, str]


@dataclass(frozen=True)
class CreditCharge:
    """One supplier's share of a PO's credit charge."""

    supplier_id: str
    amount: int


@dataclass(frozen=True)
class SupplierCreditLimit:
    """The overridden credit limit of one `(store, supplier)` pair."""

    store_id: str
    supplier_id: str
    credit_limit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "supplier_id": self.supplier_id,
            "credit_limit": self.credit_limit,
        }


@dataclass(frozen=True)
class SupplierCredit:
    """One `(store, supplier)` bucket: effective limit, usage and headroom."""

    store_id: str
    supplier_id: str
    credit_limit: int
    credit_used: int
    available_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "supplier_id": self.supplier_id,
            "credit_limit": self.credit_limit,
            "credit_used": self.credit_used,
            "available_credit": self.available_credit,
        }


class CreditBook:
    """Tracks credit consumed per `(store_id, supplier_id)`; one per system."""

    def __init__(self) -> None:
        self._used: dict[CreditKey, int] = {}
        self._limits: dict[CreditKey, int] = {}

    # -- limits ------------------------------------------------------------
    def limit_for(self, store: Store, supplier_id: str) -> int:
        """Return the effective limit: the pair's override, else the store default."""
        return self._limits.get((store.store_id, supplier_id), store.credit_limit)

    def set_limit(self, store: Store, supplier_id: str, credit_limit: int) -> int:
        """Override one pair's limit, leaving every other pair and usage intact."""
        self._limits[(store.store_id, supplier_id)] = credit_limit
        return credit_limit

    # -- usage -------------------------------------------------------------
    def used(self, store_id: str, supplier_id: str) -> int:
        """Return how much one `(store, supplier)` bucket has consumed so far."""
        return self._used.get((store_id, supplier_id), 0)

    def total_used(self, store_id: str) -> int:
        """Sum consumption across every supplier bucket of one store."""
        return sum(
            amount
            for (bucket_store_id, _), amount in self._used.items()
            if bucket_store_id == store_id
        )

    def non_zero_used(self) -> tuple[tuple[str, str, int], ...]:
        """Return every non-zero `(store_id, supplier_id, amount)` usage bucket.

        Buckets that have been refunded back to zero are omitted, so a caller
        reading the whole exposure never has to filter settled buckets itself.
        """
        return tuple(
            (store_id, supplier_id, amount)
            for (store_id, supplier_id), amount in self._used.items()
            if amount != 0
        )

    def require_capacity(self, store: Store, supplier_id: str, amount: int) -> None:
        """Fail unless `used + amount` fits in one bucket's effective limit."""
        used = self.used(store.store_id, supplier_id)
        limit = self.limit_for(store, supplier_id)
        if used + amount > limit:
            raise insufficient_credit(
                store.store_id, supplier_id, limit, used, amount
            )

    def require_charges(self, store: Store, charges: Sequence[CreditCharge]) -> None:
        """Check every touched bucket before any of them is charged."""
        for supplier_id, amount in _aggregate(charges):
            self.require_capacity(store, supplier_id, amount)

    def charge(self, store_id: str, supplier_id: str, amount: int) -> None:
        """Consume `amount` of one already validated bucket."""
        self._used[(store_id, supplier_id)] = (
            self.used(store_id, supplier_id) + amount
        )

    def charge_all(self, store_id: str, charges: Sequence[CreditCharge]) -> None:
        """Consume every supplier bucket of one multi-supplier PO charge."""
        for charge in charges:
            self.charge(store_id, charge.supplier_id, charge.amount)

    def release(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Reverse `amount` of one bucket's consumption, floored at zero.

        Returns that bucket's remaining consumption, so callers report the
        authoritative figure rather than recomputing the floor themselves.
        """
        remaining = max(0, self.used(store_id, supplier_id) - amount)
        self._used[(store_id, supplier_id)] = remaining
        return remaining

    def refund(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Reverse up to `amount` of one bucket and return what was reversed.

        `release` owns the floor at zero; this reports the actual reduction of
        `used`, which is what a cancellation or amendment refunds.
        """
        before = self.used(store_id, supplier_id)
        self.release(store_id, supplier_id, amount)
        return before - self.used(store_id, supplier_id)

    def refund_all(self, store_id: str, charges: Sequence[CreditCharge]) -> int:
        """Refund every bucket of one PO charge; return the total reversed."""
        return sum(
            self.refund(store_id, charge.supplier_id, charge.amount)
            for charge in charges
        )


class CreditService:
    """Owns the credit-policy operations over the buckets of `CreditBook`."""

    def __init__(self, master_data: MasterData, credit: CreditBook) -> None:
        self._master_data = master_data
        self._credit = credit

    def set_limit(
        self, store_id: str, supplier_id: str, credit_limit: int
    ) -> SupplierCreditLimit:
        """Override one pair's limit once both parties are registered."""
        store = self._master_data.require_store(store_id)
        supplier = self._master_data.require_supplier(supplier_id)
        limit = self._credit.set_limit(store, supplier.supplier_id, credit_limit)
        return SupplierCreditLimit(
            store_id=store.store_id,
            supplier_id=supplier.supplier_id,
            credit_limit=limit,
        )

    def get(self, store_id: str, supplier_id: str) -> SupplierCredit:
        """Report one pair's effective limit, usage and available credit."""
        store = self._master_data.require_store(store_id)
        supplier = self._master_data.require_supplier(supplier_id)
        limit = self._credit.limit_for(store, supplier.supplier_id)
        used = self._credit.used(store.store_id, supplier.supplier_id)
        return SupplierCredit(
            store_id=store.store_id,
            supplier_id=supplier.supplier_id,
            credit_limit=limit,
            credit_used=used,
            available_credit=limit - used,
        )


def _aggregate(
    charges: Sequence[CreditCharge],
) -> tuple[tuple[str, int], ...]:
    """Sum repeated supplier entries of one charge list, in first-seen order."""
    totals: dict[str, int] = {}
    for charge in charges:
        totals[charge.supplier_id] = (
            totals.get(charge.supplier_id, 0) + charge.amount
        )
    return tuple(totals.items())
