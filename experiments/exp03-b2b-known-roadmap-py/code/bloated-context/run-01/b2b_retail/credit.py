"""Per ``(store_id, supplier_id)`` store credit buckets and their policy.

Store credit is enforced independently for every store and supplier pair. The
effective limit of a bucket is the store's registered ``credit_limit`` until
``set_supplier_credit`` overrides it, every reservation charges the buckets its
lines are attributed to (``line.supplier_id`` when provided, otherwise the SKU
default supplier), and every release refunds exactly the buckets a PO was
charged, each floored at zero.

Module Attributes:
    CREDIT_LIMIT_EXCEEDED (str): Error code raised when a bucket lacks headroom.
    CreditKey (type): ``(store_id, supplier_id)`` bucket key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, Mapping

from b2b_retail.responses import DomainError

if TYPE_CHECKING:  # pragma: no cover - typing only, keeps the import graph acyclic
    from b2b_retail.state import SystemState

CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"

CreditKey = tuple[str, str]


@dataclass(frozen=True)
class CreditBucket:
    """Immutable snapshot of one store and supplier credit bucket.

    Attributes:
        store_id (str): Store owning the bucket.
        supplier_id (str): Supplier the bucket is scoped to.
        credit_limit (int): Effective integral limit of the bucket.
        credit_used (int): Integral credit currently committed to the bucket.
    """

    store_id: str
    supplier_id: str
    credit_limit: int
    credit_used: int

    def available_credit(self) -> int:
        """Compute the headroom left in the bucket.

        Args:
            None.

        Returns:
            int: ``credit_limit - credit_used``, negative when the limit was
            lowered below the committed credit.

        Raises:
            None.
        """
        return self.credit_limit - self.credit_used

    def to_dict(self) -> dict[str, Any]:
        """Render the bucket as the public credit payload.

        Args:
            None.

        Returns:
            dict[str, Any]: Public bucket fields in API order.

        Raises:
            None.
        """
        return {
            "store_id": self.store_id,
            "supplier_id": self.supplier_id,
            "credit_limit": self.credit_limit,
            "credit_used": self.credit_used,
            "available_credit": self.available_credit(),
        }


@dataclass(frozen=True)
class CreditTerms:
    """Credit terms of one charged line: its supplier bucket and its cost.

    Attributes:
        supplier_id (str): Supplier bucket charged for the line.
        sku_id (str): SKU the line orders.
        quantity_each (int): Integral quantity of the line in EACH.
        unit_price (int): Integral unit price of the line.
    """

    supplier_id: str
    sku_id: str
    quantity_each: int
    unit_price: int

    def cost(self) -> int:
        """Compute the integral cost of the line.

        Args:
            None.

        Returns:
            int: ``quantity_each * unit_price``.

        Raises:
            None.
        """
        return self.quantity_each * self.unit_price


class CreditBuckets:
    """Per-system credit buckets keyed by ``(store_id, supplier_id)``.

    Holds the limit overrides, the committed credit of every bucket, and the
    per-PO charge record (charged supplier per SKU plus the amount still
    committed per supplier) that makes every refund exact.
    """

    def __init__(self) -> None:
        """Create empty limit, usage, and PO charge registries.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._limits: dict[CreditKey, int] = {}
        self._used: dict[CreditKey, int] = {}
        self._charges: dict[str, dict[str, int]] = {}
        self._line_suppliers: dict[str, dict[str, str]] = {}

    def set_limit(self, store_id: str, supplier_id: str, credit_limit: int) -> None:
        """Override the credit limit of one store and supplier bucket.

        Args:
            store_id (str): Store identifier.
            supplier_id (str): Supplier identifier.
            credit_limit (int): Integral limit to apply to the bucket.

        Returns:
            None.

        Raises:
            None.
        """
        self._limits[(store_id, supplier_id)] = credit_limit

    def limit_override(self, store_id: str, supplier_id: str) -> int | None:
        """Read the limit override of one bucket.

        Args:
            store_id (str): Store identifier.
            supplier_id (str): Supplier identifier.

        Returns:
            int | None: Overridden limit, or ``None`` when the store default
            still applies.

        Raises:
            None.
        """
        return self._limits.get((store_id, supplier_id))

    def used(self, store_id: str, supplier_id: str) -> int:
        """Read the credit committed to one bucket.

        Args:
            store_id (str): Store identifier.
            supplier_id (str): Supplier identifier.

        Returns:
            int: Committed credit of the bucket.

        Raises:
            None.
        """
        return self._used.get((store_id, supplier_id), 0)

    def store_used(self, store_id: str) -> int:
        """Sum the committed credit of every supplier bucket of one store.

        Args:
            store_id (str): Store identifier.

        Returns:
            int: Committed credit across all suppliers of the store.

        Raises:
            None.
        """
        return sum(
            amount
            for (bucket_store_id, _supplier_id), amount in self._used.items()
            if bucket_store_id == store_id
        )

    def charge(
        self,
        po_id: str,
        store_id: str,
        costs: Mapping[str, int],
        suppliers: Mapping[str, str],
    ) -> None:
        """Charge per-supplier costs to their buckets and record the PO charge.

        Args:
            po_id (str): Purchase order the charge belongs to.
            store_id (str): Store committing the cost.
            costs (Mapping[str, int]): ``supplier_id -> cost`` to charge.
            suppliers (Mapping[str, str]): ``sku_id -> supplier_id`` charged.

        Returns:
            None.

        Raises:
            None.
        """
        recorded = self._charges.setdefault(po_id, {})
        for supplier_id, amount in costs.items():
            key = (store_id, supplier_id)
            self._used[key] = self._used.get(key, 0) + amount
            recorded[supplier_id] = recorded.get(supplier_id, 0) + amount
        self._line_suppliers.setdefault(po_id, {}).update(suppliers)

    def po_costs(self, po_id: str) -> dict[str, int]:
        """Read the credit a purchase order still has committed per supplier.

        Args:
            po_id (str): Purchase order identifier.

        Returns:
            dict[str, int]: Copy of ``supplier_id -> remaining committed cost``.

        Raises:
            None.
        """
        return dict(self._charges.get(po_id, {}))

    def supplier_of(self, po_id: str, sku_id: str) -> str | None:
        """Read the supplier bucket a PO line of one SKU was charged to.

        Args:
            po_id (str): Purchase order identifier.
            sku_id (str): SKU identifier of the line.

        Returns:
            str | None: Charged supplier identifier, or ``None`` when the PO
            never recorded that SKU.

        Raises:
            None.
        """
        return self._line_suppliers.get(po_id, {}).get(sku_id)

    def refund(self, po_id: str | None, store_id: str, costs: Mapping[str, int]) -> int:
        """Release per-supplier credit floored at zero and shrink the PO record.

        Args:
            po_id (str | None): Purchase order whose charge record shrinks, or
                ``None`` when the refund is not tied to a recorded charge.
            store_id (str): Store releasing the credit.
            costs (Mapping[str, int]): ``supplier_id -> amount`` to release.

        Returns:
            int: Integral credit actually released across every bucket.

        Raises:
            None.
        """
        refunded = 0
        recorded = self._charges.get(po_id) if po_id is not None else None
        for supplier_id, amount in costs.items():
            key = (store_id, supplier_id)
            before = self._used.get(key, 0)
            self._used[key] = max(0, before - amount)
            refunded += before - self._used[key]
            if recorded is not None:
                recorded[supplier_id] = max(0, recorded.get(supplier_id, 0) - amount)
        return refunded


def resolve_supplier_id(sku: dict[str, Any], supplier_id: str | None) -> str:
    """Resolve the supplier charged for a PO line of one SKU.

    Args:
        sku (dict[str, Any]): Registered SKU entity.
        supplier_id (str | None): Explicit ``line.supplier_id`` override, or
            ``None`` when the line omits it.

    Returns:
        str: The explicit supplier when provided, else the SKU default supplier.

    Raises:
        None.
    """
    return supplier_id if supplier_id is not None else sku["supplier_id"]


def sku_default_supplier(state: SystemState, sku_id: str) -> str:
    """Read the default supplier registered on a SKU.

    Args:
        state (SystemState): Owning system state.
        sku_id (str): SKU identifier.

    Returns:
        str: Registered default supplier of the SKU.

    Raises:
        DomainError: If the SKU is unknown.
    """
    sku = state.get_entity("sku", sku_id)
    if sku is None:
        raise DomainError("NOT_FOUND", f"Unknown sku: {sku_id}")
    return sku["supplier_id"]


def effective_limit(state: SystemState, store_id: str, supplier_id: str) -> int:
    """Read the effective credit limit of one store and supplier bucket.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store identifier.
        supplier_id (str): Supplier identifier.

    Returns:
        int: Overridden limit when set, else the store registered credit limit.

    Raises:
        None.
    """
    override = state.credit.limit_override(store_id, supplier_id)
    if override is not None:
        return override
    store = state.get_entity("store", store_id)
    return store["credit_limit"] if store is not None else 0


def bucket(state: SystemState, store_id: str, supplier_id: str) -> CreditBucket:
    """Build the immutable snapshot of one store and supplier credit bucket.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store identifier.
        supplier_id (str): Supplier identifier.

    Returns:
        CreditBucket: Effective limit, committed credit, and headroom.

    Raises:
        None.
    """
    return CreditBucket(
        store_id=store_id,
        supplier_id=supplier_id,
        credit_limit=effective_limit(state, store_id, supplier_id),
        credit_used=state.credit.used(store_id, supplier_id),
    )


def store_credit_used(state: SystemState, store_id: str) -> int:
    """Sum the committed credit of every supplier bucket of one store.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store identifier.

    Returns:
        int: Committed credit across all suppliers of the store.

    Raises:
        None.
    """
    return state.credit.store_used(store_id)


def supplier_totals(terms: Iterable[CreditTerms]) -> dict[str, int]:
    """Sum the integral cost of credit terms per supplier bucket.

    Args:
        terms (Iterable[CreditTerms]): Credit terms of the charged lines.

    Returns:
        dict[str, int]: ``supplier_id -> total cost`` in first-seen order.

    Raises:
        None.
    """
    totals: dict[str, int] = {}
    for term in terms:
        totals[term.supplier_id] = totals.get(term.supplier_id, 0) + term.cost()
    return totals


def require_headroom(state: SystemState, store_id: str, terms: Iterable[CreditTerms]) -> None:
    """Reject a charge that would exceed any touched supplier bucket.

    Every touched bucket is checked before the caller charges any of them, so a
    multi-supplier PO is either accepted or rejected atomically.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store committing the cost.
        terms (Iterable[CreditTerms]): Credit terms of the charged lines.

    Returns:
        None.

    Raises:
        DomainError: If any touched bucket would exceed its effective limit.
    """
    for supplier_id, total_cost in supplier_totals(terms).items():
        credit_limit = effective_limit(state, store_id, supplier_id)
        used = state.credit.used(store_id, supplier_id)
        if used + total_cost > credit_limit:
            raise DomainError(
                CREDIT_LIMIT_EXCEEDED,
                f"Store {store_id} credit limit {credit_limit} for supplier "
                f"{supplier_id} exceeded.",
            )


def charge_credit(
    state: SystemState,
    po_id: str,
    store_id: str,
    terms: Iterable[CreditTerms],
) -> None:
    """Charge the credit terms of one PO to their supplier buckets.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order the charge belongs to.
        store_id (str): Store committing the cost.
        terms (Iterable[CreditTerms]): Credit terms of the charged lines.

    Returns:
        None.

    Raises:
        None.
    """
    charged = tuple(terms)
    state.credit.charge(
        po_id,
        store_id,
        supplier_totals(charged),
        {term.sku_id: term.supplier_id for term in charged},
    )


def po_credit_costs(state: SystemState, po_id: str) -> dict[str, int]:
    """Read the credit a purchase order still has committed per supplier.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier.

    Returns:
        dict[str, int]: ``supplier_id -> remaining committed cost``.

    Raises:
        None.
    """
    return state.credit.po_costs(po_id)


def charged_supplier(state: SystemState, po_id: str, sku_id: str) -> str:
    """Read the supplier bucket a PO line of one SKU was charged to.

    Args:
        state (SystemState): Owning system state.
        po_id (str): Purchase order identifier.
        sku_id (str): SKU identifier of the line.

    Returns:
        str: Recorded charged supplier, or the SKU default supplier when the PO
        never recorded that SKU.

    Raises:
        DomainError: If the fallback SKU lookup fails.
    """
    supplier_id = state.credit.supplier_of(po_id, sku_id)
    if supplier_id is not None:
        return supplier_id
    return sku_default_supplier(state, sku_id)


def refund_credit(
    state: SystemState,
    store_id: str,
    costs: Mapping[str, int],
    po_id: str | None = None,
) -> int:
    """Release per-supplier credit floored at zero.

    Args:
        state (SystemState): Owning system state.
        store_id (str): Store releasing the credit.
        costs (Mapping[str, int]): ``supplier_id -> amount`` to release.
        po_id (str | None): Purchase order whose charge record shrinks, or
            ``None`` for refunds that are not tied to a recorded PO charge.

    Returns:
        int: Integral credit actually released across every bucket.

    Raises:
        None.
    """
    return state.credit.refund(po_id, store_id, costs)
