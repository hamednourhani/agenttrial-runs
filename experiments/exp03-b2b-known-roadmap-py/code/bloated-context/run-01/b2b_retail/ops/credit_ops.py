"""Per-supplier store credit configuration and read-back.

Store credit is enforced independently per ``(store_id, supplier_id)`` bucket.
``set_supplier_credit`` overrides the limit of one bucket without touching other
suppliers or the credit already committed, and ``get_supplier_credit`` reports
the effective limit, the committed credit, and the remaining headroom.
"""

from __future__ import annotations

from typing import Any

from b2b_retail.credit import bucket
from b2b_retail.lookups import require_entity
from b2b_retail.state import SystemState
from b2b_retail.validation import require_int


def set_supplier_credit(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Override the credit limit of one store and supplier bucket.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with store_id, supplier_id, and a
            strict integral credit_limit of at least zero.

    Returns:
        dict[str, Any]: The stored override with store_id, supplier_id, and
        credit_limit.

    Raises:
        DomainError: If the store or supplier is unknown or the credit limit is
            not a strict int greater than or equal to zero.
    """
    store = require_entity(state, request, "store")
    supplier = require_entity(state, request, "supplier")
    credit_limit = require_int(request.get("credit_limit"), "credit_limit", 0)
    state.credit.set_limit(store["store_id"], supplier["supplier_id"], credit_limit)
    return {
        "store_id": store["store_id"],
        "supplier_id": supplier["supplier_id"],
        "credit_limit": credit_limit,
    }


def get_supplier_credit(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Report the effective limit, committed credit, and headroom of a bucket.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with store_id and supplier_id.

    Returns:
        dict[str, Any]: The credit bucket snapshot of the store and supplier
        pair.

    Raises:
        DomainError: If the store or supplier is unknown.
    """
    store = require_entity(state, request, "store")
    supplier = require_entity(state, request, "supplier")
    return bucket(state, store["store_id"], supplier["supplier_id"]).to_dict()
