"""Reverse logistics: store-to-DC RMA returns with quarantine and credit.

Units leave the store on-hand bucket into DC quarantine, then either return
to DC available stock or to the vendor credit bucket while store credit used
is reversed against the RMA's total credit.
"""

import copy

from .constants import (
    RMA_STATUS_IN_QUARANTINE,
    RMA_STATUS_RESTOCKED,
    RMA_STATUS_RETURNED_TO_VENDOR,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from .ledger import require_bucket_stock
from .master_data import convert_to_each
from .outbox import EVENT_RMA_CREATED, EVENT_RMA_DISPOSED, emit_rma_event
from .reconciliation import require_unfrozen
from .validation import (
    DomainError,
    require_field,
    require_int_field,
    require_lookup,
    require_one_of,
    require_str_field,
    require_unique,
)

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
DISPOSITIONS = (DISPOSITION_RESTOCK, DISPOSITION_RETURN_TO_VENDOR)


class RmaService:
    """Store-to-DC-to-vendor returns updating inventory and store credit."""

    def __init__(self, master_data, ledger, freezes, outbox):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._outbox = outbox
        self._rmas = {}

    def create_rma(self, request):
        rma_id = require_str_field(request, "rma_id")
        store_id = require_str_field(request, "store_id")
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")
        unit_credit = require_int_field(request, "unit_credit", minimum=0)
        reason = require_str_field(request, "reason")

        require_unique(self._rmas, rma_id, "RMA", "DUPLICATE_RMA")
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        quantity_each = convert_to_each(sku, quantity, unit)

        store_bucket = store_on_hand_bucket(store_id)
        require_bucket_stock(self._ledger, store_bucket, sku_id, quantity_each)
        self._ledger.record_internal(
            f"RMA:{rma_id}:QUARANTINE",
            store_bucket,
            dc_quarantine_bucket(dc_id),
            sku_id,
            quantity_each,
        )

        rma = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": quantity_each * unit_credit,
            "reason": reason,
            "status": RMA_STATUS_IN_QUARANTINE,
        }
        self._rmas[rma_id] = rma
        emit_rma_event(self._outbox, EVENT_RMA_CREATED, rma)
        return copy.deepcopy(rma)

    def dispose_rma(self, request):
        rma_id = require_str_field(request, "rma_id")
        disposition = require_one_of(
            require_field(request, "disposition"), DISPOSITIONS, "disposition"
        )
        rma = require_lookup(self._rmas, rma_id, "RMA")
        if rma["status"] != RMA_STATUS_IN_QUARANTINE:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"RMA '{rma_id}' in status '{rma['status']}' cannot be disposed",
            )

        sku = self._master.require_sku(rma["sku_id"])
        if disposition == DISPOSITION_RESTOCK:
            require_unfrozen(self._freezes, rma["dc_id"], rma["sku_id"])
            target_bucket = dc_available_bucket(rma["dc_id"])
            new_status = RMA_STATUS_RESTOCKED
        else:
            target_bucket = vendor_credit_bucket(sku["supplier_id"])
            new_status = RMA_STATUS_RETURNED_TO_VENDOR

        quarantine_bucket = dc_quarantine_bucket(rma["dc_id"])
        require_bucket_stock(
            self._ledger, quarantine_bucket, rma["sku_id"], rma["quantity_each"]
        )
        self._ledger.record_internal(
            f"RMA:{rma_id}:{disposition}",
            quarantine_bucket,
            target_bucket,
            rma["sku_id"],
            rma["quantity_each"],
        )
        rma["status"] = new_status
        # An RMA belongs to the SKU's supplier, so only that credit bucket is
        # reversed; ``store_credit_used`` reports the store's total afterwards.
        credit_used = self._master.release_store_credit(
            rma["store_id"], sku["supplier_id"], rma["total_credit"]
        )
        emit_rma_event(self._outbox, EVENT_RMA_DISPOSED, rma)
        return {**copy.deepcopy(rma), "store_credit_used": credit_used}
