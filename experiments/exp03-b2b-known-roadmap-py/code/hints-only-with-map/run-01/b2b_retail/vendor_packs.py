"""Vendor-specific pack sizes: registration of per-supplier SKU packs.

A SKU's default pack lives on the SKU record (its default registered
``supplier_id``). Additional suppliers may each register their own
``(units_per_case, cases_per_pallet)`` for the same SKU; those records live in
``state.master.vendor_packs`` keyed by ``(sku_id, supplier_id)`` and are
resolved through :mod:`b2b_retail.uom`.
"""

from .errors import DomainError
from .master_data import require_sku, require_supplier
from .validation import get_nonempty_str, get_positive_int


def op_register_vendor_pack(state, request):
    """Register a supplier-specific pack configuration for a SKU."""
    sku_id = get_nonempty_str(request, "sku_id")
    supplier_id = get_nonempty_str(request, "supplier_id")
    units_per_case = get_positive_int(request, "units_per_case")
    cases_per_pallet = get_positive_int(request, "cases_per_pallet")

    sku = require_sku(state, sku_id)
    require_supplier(state, supplier_id)

    key = (sku_id, supplier_id)
    if supplier_id == sku["supplier_id"] or key in state.master.vendor_packs:
        raise DomainError(
            "DUPLICATE_ID",
            f"pack configuration already exists for sku {sku_id} "
            f"and supplier {supplier_id}",
        )

    record = {
        "sku_id": sku_id,
        "supplier_id": supplier_id,
        "units_per_case": units_per_case,
        "cases_per_pallet": cases_per_pallet,
    }
    state.master.vendor_packs[key] = record
    return dict(record)
