"""Per-`(store_id, supplier_id)` store credit limits and consumption.

`CreditRegistry` is the single owner of both the credit policy (an effective
limit per bucket, defaulting to the store's registered `credit_limit`) and the
consumption state (how much credit each bucket currently uses). Reservation
paths charge a bucket, refund paths reverse the exact bucket(s) they charged.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Mapping

from .contract import ERROR_INSUFFICIENT_CREDIT, DomainError, Handler, Request
from .master_data import MasterData
from .validation import require_non_negative_int, require_text


@dataclass(frozen=True)
class SupplierCredit:
    """Effective credit position of one `(store_id, supplier_id)` bucket."""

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


class CreditRegistry:
    """Per-`(store_id, supplier_id)` credit limits and credit consumption."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._limit_overrides: dict[tuple[str, str], int] = {}
        self._credit_used: dict[tuple[str, str], int] = {}

    # --- policy -----------------------------------------------------------

    def set_limit(
        self, *, store_id: str, supplier_id: str, credit_limit: int
    ) -> SupplierCredit:
        """Override one bucket's limit without touching usage or other buckets."""
        self._require_registered(store_id, supplier_id)
        self._limit_overrides[(store_id, supplier_id)] = credit_limit
        return self.credit_for(store_id, supplier_id)

    def credit_for(self, store_id: str, supplier_id: str) -> SupplierCredit:
        """Effective limit, current usage, and headroom of one bucket."""
        self._require_registered(store_id, supplier_id)
        credit_limit = self.limit_for(store_id, supplier_id)
        credit_used = self.used_for(store_id, supplier_id)
        return SupplierCredit(
            store_id=store_id,
            supplier_id=supplier_id,
            credit_limit=credit_limit,
            credit_used=credit_used,
            available_credit=credit_limit - credit_used,
        )

    def limit_for(self, store_id: str, supplier_id: str) -> int:
        """The bucket's override, else the store's registered `credit_limit`."""
        override = self._limit_overrides.get((store_id, supplier_id))
        if override is not None:
            return override
        return self._master.require_store(store_id).credit_limit

    def used_for(self, store_id: str, supplier_id: str) -> int:
        """Credit currently consumed by one bucket."""
        return self._credit_used.get((store_id, supplier_id), 0)

    def store_used(self, store_id: str) -> int:
        """Credit consumed by a store across all of its supplier buckets."""
        return sum(
            used
            for (owner_store_id, _), used in self._credit_used.items()
            if owner_store_id == store_id
        )

    def used_entries(self) -> tuple[tuple[str, str, int], ...]:
        """Every `(store_id, supplier_id, credit_used)` with a non-zero usage."""
        return tuple(
            (store_id, supplier_id, used)
            for (store_id, supplier_id), used in self._credit_used.items()
            if used != 0
        )

    # --- charges and refunds ---------------------------------------------

    def require_available(self, store_id: str, supplier_id: str, amount: int) -> None:
        """Single credit invariant: `credit_used + amount <= credit_limit`."""
        credit_limit = self.limit_for(store_id, supplier_id)
        credit_used = self.used_for(store_id, supplier_id)
        if credit_used + amount > credit_limit:
            raise DomainError(
                ERROR_INSUFFICIENT_CREDIT,
                f"Store '{store_id}' would exceed its credit limit of {credit_limit} "
                f"with supplier '{supplier_id}'.",
            )

    def require_available_for(self, store_id: str, charges: Mapping[str, int]) -> None:
        """Check every touched supplier bucket before any bucket is charged."""
        for supplier_id, amount in charges.items():
            self.require_available(store_id, supplier_id, amount)

    def charge(self, store_id: str, supplier_id: str, amount: int) -> None:
        """Consume `amount` of one bucket (callers pre-check availability)."""
        key = (store_id, supplier_id)
        self._credit_used[key] = self._credit_used.get(key, 0) + amount

    def charge_for(self, store_id: str, charges: Mapping[str, int]) -> None:
        """Charge each supplier bucket of one store."""
        for supplier_id, amount in charges.items():
            self.charge(store_id, supplier_id, amount)

    def reverse(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Release up to `amount` of one bucket; returns its remaining usage."""
        remaining = max(0, self.used_for(store_id, supplier_id) - amount)
        self._credit_used[(store_id, supplier_id)] = remaining
        return remaining

    def reverse_for(self, store_id: str, refunds: Mapping[str, int]) -> None:
        """Refund each supplier bucket of one store, floored at zero."""
        for supplier_id, amount in refunds.items():
            self.reverse(store_id, supplier_id, amount)

    def _require_registered(self, store_id: str, supplier_id: str) -> None:
        self._master.require_store(store_id)
        self._master.require_supplier(supplier_id)

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of the credit-limit overrides and all consumption."""
        return copy.deepcopy(
            {
                "limit_overrides": self._limit_overrides,
                "credit_used": self._credit_used,
            }
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace the overrides and all consumption with a fresh deep copy."""
        state = copy.deepcopy(snapshot)
        self._limit_overrides = state["limit_overrides"]
        self._credit_used = state["credit_used"]


# --- operation handlers ---------------------------------------------------


def _set_supplier_credit(service: CreditRegistry, request: Request) -> dict[str, Any]:
    credit = service.set_limit(
        store_id=require_text(request.get("store_id"), "store_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        credit_limit=require_non_negative_int(
            request.get("credit_limit"), "credit_limit"
        ),
    )
    return {
        "store_id": credit.store_id,
        "supplier_id": credit.supplier_id,
        "credit_limit": credit.credit_limit,
    }


def _get_supplier_credit(service: CreditRegistry, request: Request) -> dict[str, Any]:
    return service.credit_for(
        require_text(request.get("store_id"), "store_id"),
        require_text(request.get("supplier_id"), "supplier_id"),
    ).to_dict()


def handlers(service: CreditRegistry) -> dict[str, Handler]:
    return {
        "set_supplier_credit": lambda request: _set_supplier_credit(service, request),
        "get_supplier_credit": lambda request: _get_supplier_credit(service, request),
    }
