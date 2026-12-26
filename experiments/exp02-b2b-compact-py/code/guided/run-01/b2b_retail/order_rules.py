from __future__ import annotations

import copy
from typing import Any

from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .master_data import MasterData
from .validation import require_positive_int, require_text

DEFAULT_ORDER_MULTIPLE_EACH = 1
DEFAULT_MOQ_EACH = 1


class OrderRules:
    """Per-SKU order multiples and per-(SKU, supplier) minimum order quantities.

    Both rules default to `1`, which leaves every positive quantity valid.
    """

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._order_multiples: dict[str, int] = {}
        self._supplier_moqs: dict[tuple[str, str], int] = {}

    def order_multiple_each(self, sku_id: str) -> int:
        """The SKU's order multiple (EACH), defaulting to 1."""
        return self._order_multiples.get(sku_id, DEFAULT_ORDER_MULTIPLE_EACH)

    def moq_each(self, sku_id: str, supplier_id: str) -> int:
        """The minimum order quantity (EACH) for a (SKU, supplier) pair, defaulting to 1."""
        return self._supplier_moqs.get((sku_id, supplier_id), DEFAULT_MOQ_EACH)

    def require_order_multiple(self, sku_id: str, quantity_each: int) -> None:
        """Single invariant: `quantity_each` must be a whole multiple of the SKU rule."""
        multiple = self.order_multiple_each(sku_id)
        if quantity_each % multiple != 0:
            raise DomainError(
                ERROR_VALIDATION,
                f"Quantity {quantity_each} each for SKU '{sku_id}' must be a multiple of "
                f"{multiple}.",
            )

    def set_sku_order_rules(
        self,
        *,
        sku_id: str,
        order_multiple_each: int | None = None,
        supplier_id: str | None = None,
        moq_each: int | None = None,
    ) -> dict[str, Any]:
        """Update either the SKU's order multiple or one supplier's MOQ (or both)."""
        sku = self._master.require_sku(sku_id)
        if (supplier_id is None) != (moq_each is None):
            raise DomainError(
                ERROR_VALIDATION,
                "'supplier_id' and 'moq_each' must be provided together.",
            )
        if order_multiple_each is None and supplier_id is None:
            raise DomainError(
                ERROR_VALIDATION,
                "Provide 'order_multiple_each' and/or 'supplier_id' with 'moq_each'.",
            )
        if supplier_id is not None:
            # Validates the supplier is the default supplier or has a vendor pack.
            self._master.resolve_pack(sku.sku_id, supplier_id)
        if order_multiple_each is not None:
            self._order_multiples[sku.sku_id] = order_multiple_each
        if supplier_id is not None and moq_each is not None:
            self._supplier_moqs[(sku.sku_id, supplier_id)] = moq_each
        return {
            "sku_id": sku.sku_id,
            "order_multiple_each": self.order_multiple_each(sku.sku_id),
            "supplier_moqs": self._supplier_moqs_for(sku.sku_id),
        }

    def _supplier_moqs_for(self, sku_id: str) -> dict[str, int]:
        return {
            supplier_id: moq
            for (owner_sku_id, supplier_id), moq in sorted(self._supplier_moqs.items())
            if owner_sku_id == sku_id
        }

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every order multiple and supplier MOQ."""
        return copy.deepcopy(
            {
                "order_multiples": self._order_multiples,
                "supplier_moqs": self._supplier_moqs,
            }
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace both rule registries with a fresh deep copy of `snapshot`."""
        state = copy.deepcopy(snapshot)
        self._order_multiples = state["order_multiples"]
        self._supplier_moqs = state["supplier_moqs"]


# --- operation handlers ---------------------------------------------------


def _set_sku_order_rules(service: OrderRules, request: Request) -> dict[str, Any]:
    sku_id = require_text(request.get("sku_id"), "sku_id")
    has_multiple = "order_multiple_each" in request
    has_supplier = "supplier_id" in request
    has_moq = "moq_each" in request
    if has_supplier != has_moq:
        raise DomainError(
            ERROR_VALIDATION,
            "'supplier_id' and 'moq_each' must be provided together.",
        )
    if not has_multiple and not has_supplier:
        raise DomainError(
            ERROR_VALIDATION,
            "Provide 'order_multiple_each' and/or 'supplier_id' with 'moq_each'.",
        )
    return service.set_sku_order_rules(
        sku_id=sku_id,
        order_multiple_each=(
            require_positive_int(request["order_multiple_each"], "order_multiple_each")
            if has_multiple
            else None
        ),
        supplier_id=(
            require_text(request["supplier_id"], "supplier_id") if has_supplier else None
        ),
        moq_each=(
            require_positive_int(request["moq_each"], "moq_each") if has_moq else None
        ),
    )


def handlers(service: OrderRules) -> dict[str, Handler]:
    return {"set_sku_order_rules": lambda request: _set_sku_order_rules(service, request)}
