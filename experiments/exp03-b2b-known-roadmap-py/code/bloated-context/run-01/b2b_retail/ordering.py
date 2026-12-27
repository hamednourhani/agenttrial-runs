"""Order multiple, minimum order quantity, and supplier case rules.

Single authoritative owner of the per-SKU order multiple, the per-(SKU,
supplier) MOQ, whole-supplier-case ordering, and the whole-multiple alignment
used by reservation paths.
"""

from __future__ import annotations

from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState


def immediate_each(available_each: int, requested_each: int, multiple: int) -> int:
    """Compute the largest whole-multiple quantity reservable right now.

    Args:
        available_each (int): Currently available stock in EACH.
        requested_each (int): Requested quantity in EACH.
        multiple (int): Order multiple that the immediate part must respect.

    Returns:
        int: ``(min(max(0, available_each), requested_each) // multiple) * multiple``.

    Raises:
        None.
    """
    usable = min(max(0, available_each), requested_each)
    return (usable // multiple) * multiple


def require_order_multiple(
    state: SystemState,
    sku_id: str,
    quantity_each: int,
) -> None:
    """Reject a quantity that is not a whole multiple of the SKU rule.

    Args:
        state (SystemState): Owning system state.
        sku_id (str): SKU identifier whose order multiple applies.
        quantity_each (int): Aggregated integral quantity to validate.

    Returns:
        None.

    Raises:
        DomainError: If the quantity is not a multiple of the configured rule.
    """
    multiple = state.get_order_multiple(sku_id)
    if quantity_each % multiple != 0:
        raise DomainError(
            "ORDER_MULTIPLE_VIOLATION",
            f"Quantity {quantity_each} for {sku_id} must be a multiple of {multiple}.",
        )


def require_minimum_order(
    state: SystemState,
    sku_id: str,
    supplier_id: str,
    ordered_each: int,
) -> None:
    """Reject a supplier order below the configured minimum order quantity.

    Args:
        state (SystemState): Owning system state.
        sku_id (str): SKU identifier.
        supplier_id (str): Supplier identifier linked to the SKU.
        ordered_each (int): Converted order quantity in EACH.

    Returns:
        None.

    Raises:
        DomainError: If the ordered quantity is below the configured MOQ.
    """
    moq = state.get_supplier_moq(sku_id, supplier_id)
    if ordered_each < moq:
        raise DomainError(
            "MOQ_VIOLATION",
            f"Supplier order for {sku_id} from {supplier_id} must be at least {moq} each.",
        )


def require_whole_supplier_cases(ordered_each: int, units_per_case: int) -> None:
    """Reject a supplier order that is not a whole number of supplier cases.

    Args:
        ordered_each (int): Converted order quantity in EACH.
        units_per_case (int): Supplier case size in EACH.

    Returns:
        None.

    Raises:
        DomainError: If the ordered quantity is not case aligned.
    """
    if ordered_each % units_per_case != 0:
        raise DomainError(
            "CASE_MULTIPLE_VIOLATION",
            f"Supplier order quantity {ordered_each} must be a multiple of {units_per_case}.",
        )
