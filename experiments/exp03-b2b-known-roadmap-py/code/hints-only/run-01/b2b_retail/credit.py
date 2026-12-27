"""Per-supplier store credit policy and its two administrative operations.

Store credit limits are enforced independently per ``(store_id, supplier_id)``
pair.  Each bucket defaults to the store's registered ``credit_limit`` until it
is explicitly overridden with ``set_supplier_credit``; a bucket's
``credit_used`` starts at ``0`` and only ever moves when one of the reservation
paths charges it or one of the refund paths reverses a charge.

:class:`CreditPolicy` is the cross-cutting service shared by every engine that
charges or refunds credit, so all reservation / refund paths share exactly the
same headroom arithmetic, atomic multi-supplier checks and error semantics.
"""

from .errors import ApiError, CREDIT_LIMIT_EXCEEDED
from .validation import require_non_empty_str, require_strict_int


class CreditPolicy:
    """Per ``(store_id, supplier_id)`` credit buckets (one per system)."""

    def __init__(self, master):
        self._master = master
        self._limits = {}  # (store_id, supplier_id) -> overridden credit_limit
        self._used = {}  # (store_id, supplier_id) -> credit_used

    # --------------------------------------------------------------- buckets
    def credit_limit(self, store_id, supplier_id):
        """Effective limit: the override if set, else the store default."""
        key = (store_id, supplier_id)
        if key in self._limits:
            return self._limits[key]
        return self._master.require_store(store_id)["credit_limit"]

    def credit_used(self, store_id, supplier_id):
        return self._used.get((store_id, supplier_id), 0)

    def available_credit(self, store_id, supplier_id):
        return self.credit_limit(store_id, supplier_id) - self.credit_used(
            store_id, supplier_id
        )

    def store_credit_used(self, store_id):
        """Total ``credit_used`` summed over every supplier bucket of a store."""
        return sum(
            amount for (sid, _supplier_id), amount in self._used.items() if sid == store_id
        )

    def set_supplier_limit(self, store_id, supplier_id, credit_limit):
        """Override one bucket's limit (other buckets and usage are untouched)."""
        self._limits[(store_id, supplier_id)] = credit_limit
        return credit_limit

    # -------------------------------------------------------------- headroom
    def require_headroom(self, store_id, supplier_id, cost):
        """Raise unless ``cost`` fits into one supplier bucket's headroom."""
        used = self.credit_used(store_id, supplier_id)
        limit = self.credit_limit(store_id, supplier_id)
        if used + cost > limit:
            raise ApiError(
                CREDIT_LIMIT_EXCEEDED,
                "credit limit exceeded for supplier {}: used {} + cost {} > "
                "limit {}".format(supplier_id, used, cost, limit),
            )

    def require_headroom_costs(self, store_id, costs):
        """Atomically check every touched supplier bucket before charging any."""
        for supplier_id, cost in costs.items():
            self.require_headroom(store_id, supplier_id, cost)

    # ------------------------------------------------------- charge / refund
    def charge_costs(self, store_id, costs):
        """Charge ``{supplier_id: cost}`` to the matching buckets."""
        for supplier_id, cost in costs.items():
            if cost:
                key = (store_id, supplier_id)
                self._used[key] = self._used.get(key, 0) + cost
        return costs

    def charge(self, store_id, supplier_id, cost):
        return self.charge_costs(store_id, {supplier_id: cost})

    def refund(self, store_id, supplier_id, amount):
        """Reverse up to ``amount`` of one bucket (floored at ``0``).

        Returns the amount actually refunded.
        """
        if amount <= 0:
            return 0
        used = self.credit_used(store_id, supplier_id)
        refund = min(used, amount)
        if refund <= 0:
            return 0
        self._used[(store_id, supplier_id)] = used - refund
        return refund

    def refund_costs(self, store_id, costs):
        """Refund ``{supplier_id: amount}`` and return the total refunded."""
        total = 0
        for supplier_id, amount in costs.items():
            total += self.refund(store_id, supplier_id, amount)
        return total


class SupplierCreditEngine:
    """``set_supplier_credit`` / ``get_supplier_credit`` operations."""

    def __init__(self, master, credit):
        self._master = master
        self._credit = credit

    def set_supplier_credit(self, request):
        store_id = require_non_empty_str(request, "store_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        credit_limit = require_strict_int(request, "credit_limit", minimum=0)

        self._master.require_store(store_id)
        self._master.require_supplier(supplier_id)

        self._credit.set_supplier_limit(store_id, supplier_id, credit_limit)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def get_supplier_credit(self, request):
        store_id = require_non_empty_str(request, "store_id")
        supplier_id = require_non_empty_str(request, "supplier_id")

        self._master.require_store(store_id)
        self._master.require_supplier(supplier_id)

        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": self._credit.credit_limit(store_id, supplier_id),
            "credit_used": self._credit.credit_used(store_id, supplier_id),
            "available_credit": self._credit.available_credit(store_id, supplier_id),
        }


__all__ = ["CreditPolicy", "SupplierCreditEngine"]
