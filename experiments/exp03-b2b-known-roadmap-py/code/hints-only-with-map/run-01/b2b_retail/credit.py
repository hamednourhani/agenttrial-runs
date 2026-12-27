"""Per-``(store_id, supplier_id)`` store credit buckets.

Store credit is enforced independently for every ``(store_id, supplier_id)``
pair instead of a single global pool per store. A bucket's effective limit is
the store's registered ``credit_limit`` until ``set_supplier_credit`` overrides
it. Every reservation path charges the bucket(s) it touches (atomically, after
proving headroom for *all* touched buckets) and every refund path gives those
exact buckets their credit back, floored at ``0``.
"""

from .errors import DomainError
from .master_data import require_store, require_supplier
from .validation import get_non_negative_int, get_nonempty_str


# --- Bucket reads -----------------------------------------------------------
def effective_limit(state, store_id, supplier_id):
    """Limit for a bucket: the explicit override, else the store's default."""
    override = state.supplier_credit_limits.get((store_id, supplier_id))
    if override is not None:
        return override
    store = state.master.stores.get(store_id)
    if store is None:
        return 0
    return store["credit_limit"]


def credit_used(state, store_id, supplier_id):
    """Credit currently charged against one ``(store, supplier)`` bucket."""
    return state.supplier_credit_used.get((store_id, supplier_id), 0)


def available_credit(state, store_id, supplier_id):
    """Remaining headroom of one ``(store, supplier)`` bucket."""
    return effective_limit(state, store_id, supplier_id) - credit_used(
        state, store_id, supplier_id
    )


def total_credit_used(state, store_id):
    """Sum of ``credit_used`` across every supplier bucket of *store_id*."""
    return sum(
        used
        for (owner_store, _supplier_id), used in state.supplier_credit_used.items()
        if owner_store == store_id
    )


# --- Charging ---------------------------------------------------------------
def ensure_headroom(state, store_id, supplier_id, cost):
    """Raise ``CREDIT_LIMIT_EXCEEDED`` unless one bucket can absorb *cost*."""
    if cost <= 0:
        return
    used = credit_used(state, store_id, supplier_id)
    limit = effective_limit(state, store_id, supplier_id)
    if used + cost > limit:
        raise DomainError(
            "CREDIT_LIMIT_EXCEEDED",
            f"store {store_id} credit limit exceeded for supplier "
            f"{supplier_id}: used={used}, requested={cost}, limit={limit}",
        )


def ensure_headroom_costs(state, store_id, costs):
    """Prove headroom for every touched supplier bucket (no mutation)."""
    for supplier_id, cost in costs.items():
        ensure_headroom(state, store_id, supplier_id, cost)


def charge(state, store_id, supplier_id, amount):
    """Charge one ``(store, supplier)`` bucket."""
    if amount <= 0:
        return 0
    key = (store_id, supplier_id)
    state.supplier_credit_used[key] = state.supplier_credit_used.get(key, 0) + amount
    return amount


def refund(state, store_id, supplier_id, amount):
    """Give back up to *amount* from one bucket (floored at ``0``)."""
    if amount <= 0:
        return 0
    key = (store_id, supplier_id)
    used = state.supplier_credit_used.get(key, 0)
    refunded = min(amount, used)
    if refunded > 0:
        state.supplier_credit_used[key] = used - refunded
    return refunded


# --- Line / PO attribution --------------------------------------------------
def supplier_for_line(sku, line_supplier_id=None):
    """A line's supplier: its explicit ``supplier_id`` else the SKU default."""
    if line_supplier_id is not None:
        return line_supplier_id
    return sku["supplier_id"]


def supplier_for_po_sku(state, po_id, sku_id):
    """Supplier originally charged for one line of store PO *po_id*."""
    recorded = (state.po_line_suppliers.get(po_id) or {}).get(sku_id)
    if recorded is not None:
        return recorded
    sku = state.master.skus.get(sku_id)
    if sku is None:
        return None
    return sku["supplier_id"]


def costs_by_supplier(lines, unit_price, suppliers):
    """Sum ``quantity_each * unit_price`` per supplier bucket touched."""
    costs = {}
    for line in lines:
        supplier_id = suppliers[line["sku_id"]]
        cost = line["quantity_each"] * unit_price
        if cost <= 0:
            continue
        costs[supplier_id] = costs.get(supplier_id, 0) + cost
    return costs


def add_po_charge(state, po_id, supplier_id, amount):
    """Remember that *po_id* charged *amount* against *supplier_id*."""
    if amount <= 0:
        return
    charges = state.po_credit_charges.setdefault(po_id, {})
    charges[supplier_id] = charges.get(supplier_id, 0) + amount


def record_po_charges(state, po_id, costs):
    """Record every supplier bucket a PO charged."""
    for supplier_id, cost in costs.items():
        add_po_charge(state, po_id, supplier_id, cost)


def _fallback_supplier(state, po):
    """Best-effort bucket for a PO that never recorded its charges."""
    for line in po.get("lines") or ():
        supplier_id = supplier_for_po_sku(state, po["po_id"], line["sku_id"])
        if supplier_id is not None:
            return supplier_id
    return None


def refund_po_credit(state, po):
    """Refund the exact buckets *po* charged; returns the total refunded.

    The per-PO charge registry is cleared so a PO can never refund twice.
    """
    po_id = po["po_id"]
    store_id = po["store_id"]
    charges = state.po_credit_charges.get(po_id)
    if charges is None:
        supplier_id = _fallback_supplier(state, po)
        if supplier_id is None:
            return 0
        return refund(state, store_id, supplier_id, po.get("total_cost", 0))
    refunded = 0
    for supplier_id, amount in charges.items():
        refunded += refund(state, store_id, supplier_id, amount)
    state.po_credit_charges[po_id] = {}
    return refunded


# --- Operations -------------------------------------------------------------
def op_set_supplier_credit(state, request):
    """Override the credit limit of one ``(store, supplier)`` bucket."""
    store_id = get_nonempty_str(request, "store_id")
    supplier_id = get_nonempty_str(request, "supplier_id")
    credit_limit = get_non_negative_int(request, "credit_limit")

    require_store(state, store_id)
    require_supplier(state, supplier_id)

    state.supplier_credit_limits[(store_id, supplier_id)] = credit_limit
    return {
        "store_id": store_id,
        "supplier_id": supplier_id,
        "credit_limit": credit_limit,
    }


def op_get_supplier_credit(state, request):
    """Report the effective limit, usage, and headroom of one bucket."""
    store_id = get_nonempty_str(request, "store_id")
    supplier_id = get_nonempty_str(request, "supplier_id")

    require_store(state, store_id)
    require_supplier(state, supplier_id)

    credit_limit = effective_limit(state, store_id, supplier_id)
    used = credit_used(state, store_id, supplier_id)
    return {
        "store_id": store_id,
        "supplier_id": supplier_id,
        "credit_limit": credit_limit,
        "credit_used": used,
        "available_credit": credit_limit - used,
    }
