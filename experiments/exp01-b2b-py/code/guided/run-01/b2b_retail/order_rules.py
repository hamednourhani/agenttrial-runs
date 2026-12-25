"""Per-SKU order multiples and per-`(sku, supplier)` minimum order quantities.

This module is the single owner of the ordering rules: the configured values
(`order_multiple_each` defaulting to 1, `moq_each` defaulting to 1) and the
arithmetic every enforcement site reuses (`floor_to_multiple`,
`require_exact_multiple`, `require_minimum`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.errors import invalid_request
from b2b_retail.master_data import MasterData
from b2b_retail.vendor_packs import VendorPackService

DEFAULT_ORDER_MULTIPLE_EACH = 1
DEFAULT_MOQ_EACH = 1


def floor_to_multiple(quantity_each: int, multiple: int) -> int:
    """Return the largest non-negative multiple of `multiple` <= `quantity_each`."""
    return (max(0, quantity_each) // multiple) * multiple


def require_exact_multiple(quantity_each: int, multiple: int, field: str) -> None:
    """Reject an EACH quantity that is not a whole multiple of `multiple`."""
    if quantity_each % multiple != 0:
        raise invalid_request(
            f"{field} ({quantity_each}) must be an exact multiple of {multiple}."
        )


def require_minimum(quantity_each: int, minimum: int, field: str) -> None:
    """Reject an EACH quantity below the configured minimum order quantity."""
    if quantity_each < minimum:
        raise invalid_request(
            f"{field} ({quantity_each}) must be at least {minimum}."
        )


@dataclass(frozen=True)
class SkuOrderRulesDraft:
    """A shape-validated `set_sku_order_rules` request, before business rules."""

    sku_id: str
    order_multiple_each: int | None = None
    supplier_id: str | None = None
    moq_each: int | None = None


@dataclass(frozen=True)
class SkuOrderRules:
    """The immutable effective ordering rules of one SKU."""

    sku_id: str
    order_multiple_each: int
    supplier_moqs: tuple[tuple[str, int], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "order_multiple_each": self.order_multiple_each,
            "supplier_moqs": {
                supplier_id: moq_each for supplier_id, moq_each in self.supplier_moqs
            },
        }


class OrderRuleBook:
    """Owns configured multiples and MOQs; one instance per system."""

    def __init__(self) -> None:
        self._order_multiples: dict[str, int] = {}
        self._supplier_moqs: dict[tuple[str, str], int] = {}

    def set_order_multiple(self, sku_id: str, order_multiple_each: int) -> None:
        self._order_multiples[sku_id] = order_multiple_each

    def set_moq(self, sku_id: str, supplier_id: str, moq_each: int) -> None:
        self._supplier_moqs[(sku_id, supplier_id)] = moq_each

    def order_multiple_each(self, sku_id: str) -> int:
        return self._order_multiples.get(sku_id, DEFAULT_ORDER_MULTIPLE_EACH)

    def moq_each(self, sku_id: str, supplier_id: str) -> int:
        return self._supplier_moqs.get((sku_id, supplier_id), DEFAULT_MOQ_EACH)

    def supplier_moqs(self, sku_id: str) -> tuple[tuple[str, int], ...]:
        """Return every configured `(supplier_id, moq_each)` of `sku_id`, sorted."""
        return tuple(
            sorted(
                (supplier_id, moq_each)
                for (rule_sku_id, supplier_id), moq_each in self._supplier_moqs.items()
                if rule_sku_id == sku_id
            )
        )


class OrderRulesService:
    """Stores per-SKU ordering rules and hands out read-only rule values.

    Every other service reads the effective values through this service, so the
    defaults (`order_multiple_each = 1`, `moq_each = 1`) live in exactly one
    place and no caller keeps its own copy of the rules.
    """

    def __init__(
        self,
        master_data: MasterData,
        vendor_packs: VendorPackService,
        rules: OrderRuleBook,
    ) -> None:
        self._master_data = master_data
        self._vendor_packs = vendor_packs
        self._rules = rules

    def set(self, draft: SkuOrderRulesDraft) -> SkuOrderRules:
        """Update one or both rule kinds for a registered SKU, preserving the rest."""
        sku = self._master_data.require_sku(draft.sku_id)
        multiple = draft.order_multiple_each
        supplier_id = draft.supplier_id
        moq_each = draft.moq_each
        has_supplier = supplier_id is not None
        has_moq = moq_each is not None
        if has_supplier != has_moq:
            raise invalid_request(
                "supplier_id and moq_each must be provided together."
            )
        if multiple is None and not has_supplier:
            raise invalid_request(
                "Provide order_multiple_each and/or (supplier_id, moq_each)."
            )
        if supplier_id is not None and moq_each is not None:
            # Reuse the pack resolution contract, so an MOQ can only be set for a
            # supplier linked to the SKU (its default supplier or a vendor pack).
            self._vendor_packs.resolve(sku, supplier_id)
            self._rules.set_moq(sku.sku_id, supplier_id, moq_each)
        if multiple is not None:
            self._rules.set_order_multiple(sku.sku_id, multiple)
        return self.snapshot(sku.sku_id)

    def order_multiple_each(self, sku_id: str) -> int:
        """Return the SKU's effective order multiple (1 when never configured)."""
        return self._rules.order_multiple_each(sku_id)

    def moq_each(self, sku_id: str, supplier_id: str) -> int:
        """Return the effective MOQ for `(sku_id, supplier_id)` (1 by default)."""
        return self._rules.moq_each(sku_id, supplier_id)

    def snapshot(self, sku_id: str) -> SkuOrderRules:
        """Return every effective rule of `sku_id` as an immutable record."""
        return SkuOrderRules(
            sku_id=sku_id,
            order_multiple_each=self._rules.order_multiple_each(sku_id),
            supplier_moqs=self._rules.supplier_moqs(sku_id),
        )
