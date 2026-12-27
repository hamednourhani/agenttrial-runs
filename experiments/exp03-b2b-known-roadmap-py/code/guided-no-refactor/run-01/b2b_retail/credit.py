"""Per-`(store_id, supplier_id)` store credit: limits, usage, and the credit operations.

A supplier bucket defaults to the store's registered `credit_limit` until an explicit
override is set with `set_supplier_credit`; every reservation charges exactly one
bucket and every release refunds the bucket(s) that were actually charged.
"""

from __future__ import annotations

from typing import Any

from .contract import DomainError
from .master_data import MasterData
from .validation import require_non_empty_text, require_strict_int

CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"


class CreditBook:
    """Owns per-`(store_id, supplier_id)` credit limit overrides and usage for one system."""

    def __init__(self) -> None:
        self._limit_overrides: dict[tuple[str, str], int] = {}
        self._used: dict[tuple[str, str], int] = {}

    def set_limit(self, store_id: str, supplier_id: str, credit_limit: int) -> None:
        self._limit_overrides[(store_id, supplier_id)] = credit_limit

    def limit_override(self, store_id: str, supplier_id: str) -> int | None:
        return self._limit_overrides.get((store_id, supplier_id))

    def used(self, store_id: str, supplier_id: str) -> int:
        return self._used.get((store_id, supplier_id), 0)

    def total_used(self, store_id: str) -> int:
        """Sum of `credit_used` across every supplier bucket of a store."""
        return sum(
            amount
            for (bucket_store_id, _), amount in self._used.items()
            if bucket_store_id == store_id
        )

    def charge(self, store_id: str, supplier_id: str, amount: int) -> int:
        key = (store_id, supplier_id)
        updated = self._used.get(key, 0) + amount
        self._used[key] = updated
        return updated

    def refund(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Reverse usage for one bucket (floored at zero); return the amount applied."""
        if amount <= 0:
            return 0
        key = (store_id, supplier_id)
        used_before = self._used.get(key, 0)
        applied = min(amount, used_before)
        self._used[key] = used_before - applied
        return applied


class CreditService:
    """Credit policy facade: effective limits, headroom checks, charges, refunds, ops."""

    def __init__(self, master: MasterData, book: CreditBook) -> None:
        self._master = master
        self._book = book

    # --- operations ------------------------------------------------------

    def set_supplier_credit(self, request: dict[str, Any]) -> dict[str, Any]:
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        supplier_id = require_non_empty_text(request, "supplier_id")
        self._master.require_supplier(supplier_id)
        credit_limit = require_strict_int(request, "credit_limit", min_value=0)
        self._book.set_limit(store_id, supplier_id, credit_limit)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def get_supplier_credit(self, request: dict[str, Any]) -> dict[str, Any]:
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        supplier_id = require_non_empty_text(request, "supplier_id")
        self._master.require_supplier(supplier_id)
        credit_limit = self.credit_limit(store_id, supplier_id)
        credit_used = self.credit_used(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }

    # --- policy used by reservation / release paths ----------------------

    def credit_limit(self, store_id: str, supplier_id: str) -> int:
        """Effective limit for a bucket: explicit override, else the store default."""
        override = self._book.limit_override(store_id, supplier_id)
        if override is not None:
            return override
        return self._master.default_credit_limit(store_id)

    def credit_used(self, store_id: str, supplier_id: str) -> int:
        return self._book.used(store_id, supplier_id)

    def total_credit_used(self, store_id: str) -> int:
        """Sum of `credit_used` across every supplier bucket of a store."""
        return self._book.total_used(store_id)

    def require_headroom(self, store_id: str, supplier_id: str, cost: int) -> None:
        """Reject when charging `cost` to one bucket would exceed its effective limit."""
        used = self.credit_used(store_id, supplier_id)
        if used + cost > self.credit_limit(store_id, supplier_id):
            raise DomainError(
                CREDIT_LIMIT_EXCEEDED,
                f"Store '{store_id}' credit limit for supplier '{supplier_id}' "
                "would be exceeded.",
            )

    def charge(self, store_id: str, supplier_id: str, amount: int) -> int:
        return self._book.charge(store_id, supplier_id, amount)

    def refund(self, store_id: str, supplier_id: str, amount: int) -> int:
        return self._book.refund(store_id, supplier_id, amount)
