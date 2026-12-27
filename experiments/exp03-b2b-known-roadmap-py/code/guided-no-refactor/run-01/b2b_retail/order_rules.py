"""Per-SKU order multiples and per-(SKU, supplier) minimum order quantities (MOQ)."""

from __future__ import annotations

from typing import Any

from .contract import DomainError
from .master_data import MasterData
from .validation import require_non_empty_text, require_strict_int

INVALID_ARGUMENT = "INVALID_ARGUMENT"

DEFAULT_ORDER_MULTIPLE_EACH = 1
DEFAULT_MOQ_EACH = 1


class OrderRules:
    """Owns order multiple and supplier MOQ settings for one system instance."""

    def __init__(self, master: MasterData) -> None:
        self._master = master
        self._order_multiple_each: dict[str, int] = {}
        self._supplier_moqs: dict[str, dict[str, int]] = {}

    def set_sku_order_rules(self, request: dict[str, Any]) -> dict[str, Any]:
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        raw_supplier_id = request.get("supplier_id")
        has_supplier = raw_supplier_id is not None
        has_moq = "moq_each" in request
        has_multiple = "order_multiple_each" in request
        if has_supplier != has_moq:
            raise DomainError(
                INVALID_ARGUMENT,
                "'supplier_id' and 'moq_each' must be provided together.",
            )
        if not has_multiple and not has_supplier:
            raise DomainError(
                INVALID_ARGUMENT,
                "Provide 'order_multiple_each' or both 'supplier_id' and 'moq_each'.",
            )

        order_multiple: int | None = None
        supplier_id: str | None = None
        moq_each: int | None = None
        if has_multiple:
            order_multiple = require_strict_int(request, "order_multiple_each", min_value=1)
        if has_supplier:
            if not isinstance(raw_supplier_id, str) or not raw_supplier_id.strip():
                raise DomainError(INVALID_ARGUMENT, "'supplier_id' must be a non-empty string.")
            supplier_id = raw_supplier_id
            self._master.require_supplier(supplier_id)
            self._master.require_supplier_for_sku(sku_id, supplier_id)
            moq_each = require_strict_int(request, "moq_each", min_value=1)

        # Nothing below can fail: every effect is pre-validated above.
        if order_multiple is not None:
            self._order_multiple_each[sku_id] = order_multiple
        if supplier_id is not None and moq_each is not None:
            self._supplier_moqs.setdefault(sku_id, {})[supplier_id] = moq_each
        return {
            "sku_id": sku_id,
            "order_multiple_each": self._order_multiple_each.get(
                sku_id, DEFAULT_ORDER_MULTIPLE_EACH
            ),
            "supplier_moqs": dict(self._supplier_moqs.get(sku_id, {})),
        }

    def order_multiple_each(self, sku_id: str) -> int:
        """Order multiple for a SKU (1 when unset)."""
        return self._order_multiple_each.get(sku_id, DEFAULT_ORDER_MULTIPLE_EACH)

    def moq_each(self, sku_id: str, supplier_id: str) -> int:
        """Minimum order quantity for a `(SKU, supplier)` pair (1 when unset)."""
        return self._supplier_moqs.get(sku_id, {}).get(supplier_id, DEFAULT_MOQ_EACH)
