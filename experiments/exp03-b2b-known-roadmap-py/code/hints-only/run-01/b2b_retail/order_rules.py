"""Per-SKU order multiples and per-``(sku, supplier)`` minimum order quantities.

Each SKU carries:

* ``order_multiple_each`` (default ``1``) -- store reservation quantities must be
  exact multiples of this value (submit PO, FEFO reservation, fair-share
  allocation).
* ``supplier_moqs`` -- a sparse ``{supplier_id: moq_each}`` map (default ``1``)
  enforced when a supplier PO is created for that ``(sku, supplier)`` pair.
"""

from .errors import ApiError, VALIDATION_ERROR
from .validation import (
    check_non_empty_str,
    require_non_empty_str,
    require_strict_int,
)

DEFAULT_ORDER_MULTIPLE = 1
DEFAULT_MOQ = 1


class OrderRuleRegistry:
    """Order rules keyed by ``sku_id`` (one registry per system instance)."""

    def __init__(self, master, packs):
        self._master = master
        self._packs = packs
        self._rules = {}

    # -------------------------------------------------------------- lookups
    def order_multiple_each(self, sku_id):
        rule = self._rules.get(sku_id)
        if rule is None:
            return DEFAULT_ORDER_MULTIPLE
        return rule["order_multiple_each"]

    def moq_each(self, sku_id, supplier_id):
        rule = self._rules.get(sku_id)
        if rule is None:
            return DEFAULT_MOQ
        return rule["supplier_moqs"].get(supplier_id, DEFAULT_MOQ)

    def snapshot(self, sku_id):
        rule = self._rules.get(sku_id)
        return {
            "sku_id": sku_id,
            "order_multiple_each": self.order_multiple_each(sku_id),
            "supplier_moqs": dict(rule["supplier_moqs"]) if rule else {},
        }

    # ----------------------------------------------------------- operations
    def set_sku_order_rules(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        sku = self._master.require_sku(sku_id)

        raw_multiple = request.get("order_multiple_each")
        raw_supplier = request.get("supplier_id")
        raw_moq = request.get("moq_each")
        has_multiple = raw_multiple is not None
        has_supplier = raw_supplier is not None
        has_moq = raw_moq is not None

        if has_supplier != has_moq:
            raise ApiError(
                VALIDATION_ERROR,
                "supplier_id and moq_each must be provided together",
            )
        if not has_multiple and not has_moq:
            raise ApiError(
                VALIDATION_ERROR,
                "must provide order_multiple_each and/or supplier_id with moq_each",
            )

        # --- validate everything before mutating any rule
        order_multiple = None
        if has_multiple:
            order_multiple = require_strict_int(
                request, "order_multiple_each", minimum=1
            )
        supplier_id = None
        moq = None
        if has_moq:
            supplier_id = check_non_empty_str(raw_supplier, "supplier_id")
            moq = require_strict_int(request, "moq_each", minimum=1)
            self._packs.require_linked(sku, supplier_id)

        rule = self._rules.get(sku_id)
        if rule is None:
            rule = {
                "order_multiple_each": DEFAULT_ORDER_MULTIPLE,
                "supplier_moqs": {},
            }
            self._rules[sku_id] = rule
        if order_multiple is not None:
            rule["order_multiple_each"] = order_multiple
        if supplier_id is not None:
            rule["supplier_moqs"][supplier_id] = moq
        return self.snapshot(sku_id)


__all__ = [
    "OrderRuleRegistry",
    "DEFAULT_ORDER_MULTIPLE",
    "DEFAULT_MOQ",
]
