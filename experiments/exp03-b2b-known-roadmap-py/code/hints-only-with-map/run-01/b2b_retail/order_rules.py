"""Per-SKU order multiples and per-``(sku, supplier)`` minimum order quantities.

Defaults are neutral: ``order_multiple_each = 1`` and ``moq_each = 1``, so
every pre-existing behaviour is unchanged until a rule is configured.
"""

from .errors import DomainError
from .master_data import require_sku
from .uom import is_valid_supplier_for_sku
from .validation import get_nonempty_str, get_positive_int

DEFAULT_ORDER_MULTIPLE = 1
DEFAULT_MOQ = 1


# --- Rule lookups -----------------------------------------------------------
def order_multiple_for(state, sku_id):
    """Configured order multiple for a SKU (defaults to ``1``)."""
    return state.sku_order_multiples.get(sku_id, DEFAULT_ORDER_MULTIPLE)


def moq_for(state, sku_id, supplier_id):
    """Configured MOQ for ``(sku_id, supplier_id)`` (defaults to ``1``)."""
    return state.supplier_moqs.get((sku_id, supplier_id), DEFAULT_MOQ)


# --- Enforcement helpers ----------------------------------------------------
def require_multiple(order_multiple, quantity_each, sku_id, context):
    """Raise unless *quantity_each* is an exact multiple of *order_multiple*."""
    if order_multiple > 1 and quantity_each % order_multiple != 0:
        raise DomainError(
            "INVALID_ARGUMENT",
            f"{context} quantity {quantity_each} for sku {sku_id} must be an exact "
            f"multiple of order_multiple_each={order_multiple}",
        )


def floor_to_multiple(quantity_each, order_multiple):
    """Largest whole multiple of *order_multiple* that is ``<= quantity_each``."""
    if order_multiple <= 1:
        return quantity_each if quantity_each > 0 else 0
    return (quantity_each // order_multiple) * order_multiple


# --- Operations -------------------------------------------------------------
def op_set_sku_order_rules(state, request):
    """Configure a SKU's order multiple and/or a supplier MOQ for that SKU."""
    sku_id = get_nonempty_str(request, "sku_id")
    has_multiple = "order_multiple_each" in request
    has_supplier = "supplier_id" in request
    has_moq = "moq_each" in request

    if not has_multiple and not (has_supplier and has_moq):
        raise DomainError(
            "INVALID_ARGUMENT",
            "provide order_multiple_each and/or supplier_id with moq_each",
        )
    if has_supplier != has_moq:
        raise DomainError(
            "INVALID_ARGUMENT",
            "supplier_id and moq_each must be provided together",
        )

    sku = require_sku(state, sku_id)

    order_multiple = None
    if has_multiple:
        order_multiple = get_positive_int(request, "order_multiple_each")

    supplier_id = None
    moq_each = None
    if has_supplier:
        supplier_id = get_nonempty_str(request, "supplier_id")
        moq_each = get_positive_int(request, "moq_each")
        if not is_valid_supplier_for_sku(state, sku, supplier_id):
            raise DomainError(
                "INVALID_ARGUMENT",
                f"supplier {supplier_id} is not a valid supplier for sku {sku_id}",
            )

    # Commit only after every invariant has been proven (atomicity).
    if order_multiple is not None:
        state.sku_order_multiples[sku_id] = order_multiple
    if supplier_id is not None:
        state.supplier_moqs[(sku_id, supplier_id)] = moq_each

    supplier_moqs = {
        sid: moq
        for (owner_sku_id, sid), moq in sorted(state.supplier_moqs.items())
        if owner_sku_id == sku_id
    }
    return {
        "sku_id": sku_id,
        "order_multiple_each": order_multiple_for(state, sku_id),
        "supplier_moqs": supplier_moqs,
    }
