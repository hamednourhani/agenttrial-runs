"""Per-``(store, supplier)`` committed store credit for one system instance.

Every store holds one credit bucket per supplier. A bucket's credit limit is
the supplier's explicit override (set with ``set_supplier_credit``) when it has
one, and the store's registered ``credit_limit`` otherwise. This module owns the
only limit checks (``assert_can_charge`` / ``assert_can_charge_all``), the only
way to commit credit (``charge`` / ``charge_all``) and the only way to give it
back (``release``, floored at zero, plus ``refund`` / ``refund_all``, which
report what was actually given back).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .errors import DomainError
from .master_data import MasterDataCatalog
from .models import Store
from .validation import require_int, require_non_empty_str

#: Key of one credit bucket: ``(store_id, supplier_id)``.
CreditKey = tuple[str, str]


@dataclass(frozen=True)
class CreditCharge:
    """One supplier's share of a credit charge (or of a credit refund)."""

    supplier_id: str
    amount: int


def merge_charges(*groups: Iterable[CreditCharge]) -> tuple[CreditCharge, ...]:
    """Sum every group of charges per supplier, in first-seen order.

    Zero-amount entries are dropped: they neither change a bucket nor have any
    headroom to check.
    """
    totals: dict[str, int] = {}
    for group in groups:
        for charge in group:
            totals[charge.supplier_id] = (
                totals.get(charge.supplier_id, 0) + charge.amount
            )
    return tuple(
        CreditCharge(supplier_id=supplier_id, amount=amount)
        for supplier_id, amount in totals.items()
        if amount != 0
    )


def charge_delta(
    charged: Iterable[CreditCharge], remaining: Iterable[CreditCharge]
) -> tuple[CreditCharge, ...]:
    """Return the per-supplier difference between what was charged and what remains."""
    kept = {charge.supplier_id: charge.amount for charge in remaining}
    return merge_charges(
        CreditCharge(
            supplier_id=charge.supplier_id,
            amount=charge.amount - kept.get(charge.supplier_id, 0),
        )
        for charge in charged
    )


class CreditBook:
    """Tracks committed credit per ``(store, supplier)`` bucket."""

    def __init__(self) -> None:
        self._used: dict[CreditKey, int] = {}
        self._limits: dict[CreditKey, int] = {}

    # -- limits ---------------------------------------------------------

    def set_limit(self, store_id: str, supplier_id: str, credit_limit: int) -> None:
        """Override the credit limit of one ``(store_id, supplier_id)`` bucket."""
        self._limits[(store_id, supplier_id)] = credit_limit

    def limit_for(self, store: Store, supplier_id: str) -> int:
        """Return one bucket's effective limit: its override, else the store default."""
        override = self._limits.get((store.store_id, supplier_id))
        return store.credit_limit if override is None else override

    # -- committed balances ---------------------------------------------

    def used(self, store_id: str, supplier_id: str) -> int:
        """Return the committed credit of one bucket; 0 when untouched."""
        return self._used.get((store_id, supplier_id), 0)

    def used_total(self, store_id: str) -> int:
        """Return the committed credit of ``store_id`` summed across every supplier."""
        return sum(
            amount
            for (bucket_store_id, _), amount in self._used.items()
            if bucket_store_id == store_id
        )

    def used_balances(self) -> dict[str, int]:
        """Return every non-zero committed credit as ``"<store_id>|<supplier_id>"`` → amount.

        Amounts are in the base currency, zero buckets are omitted and the keys
        are sorted, so the mapping is deterministic and directly comparable
        across instances, checkpoints and replays.
        """
        entries = sorted(
            (f"{store_id}|{supplier_id}", amount)
            for (store_id, supplier_id), amount in self._used.items()
            if amount != 0
        )
        return {key: amount for key, amount in entries}

    # -- charging -------------------------------------------------------

    def assert_can_charge(self, store: Store, supplier_id: str, amount: int) -> None:
        """Reject ``amount`` when it would push one bucket past its credit limit."""
        self.assert_can_charge_all(
            store, (CreditCharge(supplier_id=supplier_id, amount=amount),)
        )

    def assert_can_charge_all(
        self, store: Store, charges: Iterable[CreditCharge]
    ) -> None:
        """Reject unless every supplier bucket can absorb its own charge."""
        for charge in merge_charges(charges):
            used = self.used(store.store_id, charge.supplier_id)
            limit = self.limit_for(store, charge.supplier_id)
            if used + charge.amount > limit:
                raise DomainError(
                    "INSUFFICIENT_CREDIT",
                    f"Store '{store.store_id}' cannot charge {charge.amount} to "
                    f"supplier '{charge.supplier_id}': credit limit {limit} with "
                    f"{used} already used.",
                )

    def charge(self, store: Store, supplier_id: str, amount: int) -> None:
        """Commit ``amount`` to one bucket, enforcing its credit limit."""
        self.charge_all(
            store, (CreditCharge(supplier_id=supplier_id, amount=amount),)
        )

    def charge_all(self, store: Store, charges: Iterable[CreditCharge]) -> None:
        """Commit every supplier's charge, enforcing all limits before any charge."""
        merged = merge_charges(charges)
        self.assert_can_charge_all(store, merged)
        for charge in merged:
            key = (store.store_id, charge.supplier_id)
            self._used[key] = self._used.get(key, 0) + charge.amount

    # -- releasing ------------------------------------------------------

    def release(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Reduce one bucket by ``amount``, floored at zero.

        Returns the committed credit still in use after the release.
        """
        remaining = max(0, self.used(store_id, supplier_id) - amount)
        self._used[(store_id, supplier_id)] = remaining
        return remaining

    def refund(self, store_id: str, supplier_id: str, amount: int) -> int:
        """Release up to ``amount`` of one bucket's credit.

        Returns the amount actually refunded, which is capped by the credit
        still in use (the release floors the remaining commitment at zero).
        """
        if amount <= 0:
            return 0
        used_before = self.used(store_id, supplier_id)
        remaining = self.release(store_id, supplier_id, amount)
        return used_before - remaining

    def refund_all(self, store_id: str, charges: Iterable[CreditCharge]) -> int:
        """Refund every supplier bucket in ``charges``; return the total refunded."""
        return sum(
            self.refund(store_id, charge.supplier_id, charge.amount)
            for charge in merge_charges(charges)
        )


@dataclass(frozen=True)
class SupplierCreditPolicy:
    """Validated ``set_supplier_credit`` request fields."""

    store_id: str
    supplier_id: str
    credit_limit: int


@dataclass(frozen=True)
class SupplierCreditTarget:
    """Validated ``get_supplier_credit`` request fields."""

    store_id: str
    supplier_id: str


@dataclass(frozen=True)
class SupplierCreditAssignment:
    """Outcome of one succeeded ``set_supplier_credit``."""

    store_id: str
    supplier_id: str
    credit_limit: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "supplier_id": self.supplier_id,
            "credit_limit": self.credit_limit,
        }


@dataclass(frozen=True)
class SupplierCreditSnapshot:
    """Effective limit, usage and headroom of one ``(store, supplier)`` bucket."""

    store_id: str
    supplier_id: str
    credit_limit: int
    credit_used: int
    available_credit: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "store_id": self.store_id,
            "supplier_id": self.supplier_id,
            "credit_limit": self.credit_limit,
            "credit_used": self.credit_used,
            "available_credit": self.available_credit,
        }


def parse_supplier_credit_policy(
    request: dict[str, Any],
) -> SupplierCreditPolicy:
    """Validate the field shapes of a ``set_supplier_credit`` request."""
    return SupplierCreditPolicy(
        store_id=require_non_empty_str(request, "store_id"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
        credit_limit=require_int(request, "credit_limit", minimum=0),
    )


def parse_supplier_credit_target(
    request: dict[str, Any],
) -> SupplierCreditTarget:
    """Validate the field shapes of a ``get_supplier_credit`` request."""
    return SupplierCreditTarget(
        store_id=require_non_empty_str(request, "store_id"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
    )


class SupplierCreditService:
    """Applies and reports per-``(store, supplier)`` credit limits."""

    def __init__(
        self, *, catalog: MasterDataCatalog, credit: CreditBook
    ) -> None:
        self._catalog = catalog
        self._credit = credit

    def set_limit(
        self, policy: SupplierCreditPolicy
    ) -> SupplierCreditAssignment:
        """Override one supplier's credit limit for a store, keeping usage intact."""
        store = self._catalog.get_store(policy.store_id)
        self._catalog.get_supplier(policy.supplier_id)
        self._credit.set_limit(
            store.store_id, policy.supplier_id, policy.credit_limit
        )
        return SupplierCreditAssignment(
            store_id=store.store_id,
            supplier_id=policy.supplier_id,
            credit_limit=policy.credit_limit,
        )

    def get(self, target: SupplierCreditTarget) -> SupplierCreditSnapshot:
        """Report one bucket's effective limit, committed credit and headroom."""
        store = self._catalog.get_store(target.store_id)
        self._catalog.get_supplier(target.supplier_id)
        limit = self._credit.limit_for(store, target.supplier_id)
        used = self._credit.used(store.store_id, target.supplier_id)
        return SupplierCreditSnapshot(
            store_id=store.store_id,
            supplier_id=target.supplier_id,
            credit_limit=limit,
            credit_used=used,
            available_credit=limit - used,
        )
