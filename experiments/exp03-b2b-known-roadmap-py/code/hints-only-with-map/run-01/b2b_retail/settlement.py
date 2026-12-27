"""Read-side settlement summary per store, derived from the event outbox.

``dispatched_cost`` sums ``PO_DISPATCHED`` amounts, ``rma_credits`` sums
``RMA_DISPOSED`` amounts, ``discrepancy_credits`` sums ``DISCREPANCY_RECORDED``
amounts, and ``net_payable = dispatched_cost - rma_credits - discrepancy_credits``.
"""

from .master_data import require_store
from .outbox import (
    EVENT_DISCREPANCY_RECORDED,
    EVENT_PO_DISPATCHED,
    EVENT_RMA_DISPOSED,
)
from .validation import get_nonempty_str


def op_get_settlement(state, request):
    """Settlement summary for one registered store (read-only)."""
    store_id = get_nonempty_str(request, "store_id")
    require_store(state, store_id)

    dispatched_cost = 0
    rma_credits = 0
    discrepancy_credits = 0
    for event in state.outbox_events:
        if event["store_id"] != store_id:
            continue
        event_type = event["event_type"]
        if event_type == EVENT_PO_DISPATCHED:
            dispatched_cost += event["amount"]
        elif event_type == EVENT_RMA_DISPOSED:
            rma_credits += event["amount"]
        elif event_type == EVENT_DISCREPANCY_RECORDED:
            discrepancy_credits += event["amount"]

    return {
        "store_id": store_id,
        "dispatched_cost": dispatched_cost,
        "rma_credits": rma_credits,
        "discrepancy_credits": discrepancy_credits,
        "net_payable": dispatched_cost - rma_credits - discrepancy_credits,
    }
