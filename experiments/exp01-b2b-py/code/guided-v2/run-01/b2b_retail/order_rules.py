"""Per-SKU order multiples and per-``(sku, supplier)`` minimum order quantities.

A SKU may carry an ``order_multiple_each`` (every store-facing reservation
quantity must be a whole multiple of it, and split/rationing allocations happen
in whole multiples) plus one ``moq_each`` per supplier that supplies the SKU
(the supplier PO's converted quantity must reach it and be a whole number of
that supplier's cases). Unconfigured SKUs use ``DEFAULT_ORDER_MULTIPLE`` and
``DEFAULT_MOQ``, which impose no restriction at all.

The whole-multiple / floor arithmetic lives here once
(``assert_whole_multiple``, ``floor_to_multiple``), so every enforcement point
shares the same rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import DomainError
from .master_data import MasterDataCatalog
from .validation import (
    optional_int,
    optional_non_empty_str,
    require_non_empty_str,
)
from .vendor_packs import VendorPackBook

#: Order multiple of a SKU with no configured rules: every quantity qualifies.
DEFAULT_ORDER_MULTIPLE = 1
#: Minimum order quantity of a ``(sku, supplier)`` pair with no configured MOQ.
DEFAULT_MOQ = 1


def assert_whole_multiple(
    quantity_each: int, order_multiple_each: int, *, label: str
) -> None:
    """Raise ``VALIDATION`` unless ``quantity_each`` is a whole multiple."""
    if quantity_each % order_multiple_each != 0:
        raise DomainError(
            "VALIDATION",
            f"{label} must be a multiple of {order_multiple_each} "
            f"(got {quantity_each}).",
        )


def floor_to_multiple(quantity_each: int, order_multiple_each: int) -> int:
    """Return the largest whole multiple of ``order_multiple_each`` that fits."""
    return (quantity_each // order_multiple_each) * order_multiple_each


def assert_minimum_quantity(
    quantity_each: int, minimum_each: int, *, label: str
) -> None:
    """Raise ``VALIDATION`` unless ``quantity_each`` reaches ``minimum_each``."""
    if quantity_each < minimum_each:
        raise DomainError(
            "VALIDATION",
            f"{label} must be at least {minimum_each} (got {quantity_each}).",
        )


@dataclass(frozen=True)
class SkuOrderRules:
    """The immutable order rules of one SKU, defaults included."""

    sku_id: str
    order_multiple_each: int = DEFAULT_ORDER_MULTIPLE
    supplier_moqs: tuple[tuple[str, int], ...] = ()

    def moq_for(self, supplier_id: str) -> int:
        """Return the MOQ of ``supplier_id``, or ``DEFAULT_MOQ`` when unset."""
        for configured_supplier_id, moq_each in self.supplier_moqs:
            if configured_supplier_id == supplier_id:
                return moq_each
        return DEFAULT_MOQ

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "order_multiple_each": self.order_multiple_each,
            "supplier_moqs": dict(self.supplier_moqs),
        }


@dataclass(frozen=True)
class OrderRuleUpdate:
    """Validated ``set_sku_order_rules`` request.

    Only the settings present in the request are non-``None``; the rest keep
    whatever the SKU already had.
    """

    sku_id: str
    order_multiple_each: int | None = None
    supplier_id: str | None = None
    moq_each: int | None = None


def parse_order_rule_update(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    request: dict[str, Any],
) -> OrderRuleUpdate:
    """Validate a ``set_sku_order_rules`` request against the catalog."""
    sku_id = require_non_empty_str(request, "sku_id")
    order_multiple_each = optional_int(request, "order_multiple_each", minimum=1)
    supplier_id = optional_non_empty_str(request, "supplier_id")
    moq_each = optional_int(request, "moq_each", minimum=1)
    if (supplier_id is None) != (moq_each is None):
        raise DomainError(
            "VALIDATION",
            "'supplier_id' and 'moq_each' must be provided together.",
        )
    if order_multiple_each is None and supplier_id is None:
        raise DomainError(
            "VALIDATION",
            "Provide 'order_multiple_each' or both 'supplier_id' and 'moq_each'.",
        )
    sku = catalog.get_sku(sku_id)
    if supplier_id is not None:
        packs.resolve(sku, supplier_id)
    return OrderRuleUpdate(
        sku_id=sku.sku_id,
        order_multiple_each=order_multiple_each,
        supplier_id=supplier_id,
        moq_each=moq_each,
    )


class OrderRulesBook:
    """Per-instance registry of SKU order rules; unset SKUs use the defaults."""

    def __init__(self) -> None:
        self._rules: dict[str, SkuOrderRules] = {}

    def rules_for(self, sku_id: str) -> SkuOrderRules:
        """Return the rules of ``sku_id``, defaulting when nothing is configured."""
        return self._rules.get(sku_id, SkuOrderRules(sku_id=sku_id))

    def order_multiple_for(self, sku_id: str) -> int:
        """Return the order multiple of ``sku_id``."""
        return self.rules_for(sku_id).order_multiple_each

    def moq_for(self, sku_id: str, supplier_id: str) -> int:
        """Return the minimum order quantity of ``(sku_id, supplier_id)``."""
        return self.rules_for(sku_id).moq_for(supplier_id)

    def apply(self, update: OrderRuleUpdate) -> SkuOrderRules:
        """Apply ``update``, preserving every setting it does not mention."""
        existing = self.rules_for(update.sku_id)
        moqs = dict(existing.supplier_moqs)
        if update.supplier_id is not None and update.moq_each is not None:
            moqs[update.supplier_id] = update.moq_each
        rules = SkuOrderRules(
            sku_id=existing.sku_id,
            order_multiple_each=(
                existing.order_multiple_each
                if update.order_multiple_each is None
                else update.order_multiple_each
            ),
            supplier_moqs=tuple(moqs.items()),
        )
        self._rules[rules.sku_id] = rules
        return rules
