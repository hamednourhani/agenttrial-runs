"""Per-(store, supplier) store credit buckets.

Release 10 replaces the original single global credit pool per store with
independent credit limits per ``(store_id, supplier_id)`` pair.  A pair's
effective limit is the supplier-specific override when one has been set via
``set_supplier_credit`` and otherwise the store's registered ``credit_limit``.
"""

from .errors import DomainError
from .validation import require_int, require_str


class CreditBook:
    """Tracks consumed credit and limit overrides per ``(store, supplier)``."""

    def __init__(self, master):
        self.master = master
        # (store_id, supplier_id) -> consumed credit (int)
        self._used = {}
        # (store_id, supplier_id) -> explicit limit override (int)
        self._overrides = {}

    # ------------------------------------------------------------------
    # policy lookups
    # ------------------------------------------------------------------
    def default_limit(self, store_id):
        """Return the store-level default limit for every supplier."""
        return self.master.get_store(store_id)["credit_limit"]

    def limit(self, store_id, supplier_id):
        """Return the effective credit limit for ``(store_id, supplier_id)``."""
        key = (store_id, supplier_id)
        if key in self._overrides:
            return self._overrides[key]
        return self.default_limit(store_id)

    def used(self, store_id, supplier_id):
        """Return the credit currently consumed in one bucket."""
        return self._used.get((store_id, supplier_id), 0)

    def available(self, store_id, supplier_id):
        return self.limit(store_id, supplier_id) - self.used(
            store_id, supplier_id
        )

    def total_used(self, store_id):
        """Return the sum of ``credit_used`` across every supplier bucket."""
        return sum(
            amount
            for (bucket_store, _supplier), amount in self._used.items()
            if bucket_store == store_id
        )

    def set_limit(self, store_id, supplier_id, credit_limit):
        self._overrides[(store_id, supplier_id)] = credit_limit
        return credit_limit

    # ------------------------------------------------------------------
    # money movements
    # ------------------------------------------------------------------
    def check(self, store_id, costs):
        """Assert every supplier bucket can absorb ``costs`` (atomic check)."""
        for supplier_id, cost in costs.items():
            if (
                self.used(store_id, supplier_id) + cost
                > self.limit(store_id, supplier_id)
            ):
                raise DomainError(
                    "CREDIT_LIMIT_EXCEEDED",
                    f"credit limit exceeded for store {store_id} and supplier "
                    f"{supplier_id}",
                )

    def charge(self, store_id, costs):
        """Consume credit in each touched supplier bucket."""
        for supplier_id, cost in costs.items():
            if cost == 0:
                continue
            key = (store_id, supplier_id)
            self._used[key] = self._used.get(key, 0) + cost

    def refund(self, store_id, costs):
        """Refund ``costs`` from the exact buckets, floored at zero.

        Returns the total amount actually refunded.
        """
        refunded = 0
        for supplier_id, amount in costs.items():
            if amount <= 0:
                continue
            key = (store_id, supplier_id)
            before = self._used.get(key, 0)
            actual = min(before, amount)
            self._used[key] = before - actual
            refunded += actual
        return refunded

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def set_supplier_credit(self, request):
        store_id = require_str(request, "store_id")
        supplier_id = require_str(request, "supplier_id")
        credit_limit = require_int(request, "credit_limit", minimum=0)

        self.master.get_store(store_id)
        self.master.get_supplier(supplier_id)
        self.set_limit(store_id, supplier_id, credit_limit)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def get_supplier_credit(self, request):
        store_id = require_str(request, "store_id")
        supplier_id = require_str(request, "supplier_id")

        self.master.get_store(store_id)
        self.master.get_supplier(supplier_id)
        credit_limit = self.limit(store_id, supplier_id)
        credit_used = self.used(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }
