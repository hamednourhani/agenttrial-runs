"""Reverse logistics (RMA): store -> DC quarantine -> restock or vendor credit.

Store returns move units out of ``STORE:{store_id}:ON_HAND`` into the
destination DC's quarantine bucket.  Disposal then either restocks the DC
(``AVAILABLE``) or ships the units back to the vendor (``VENDOR_CREDIT``),
reversing the store credit that had been consumed.
"""

from copy import deepcopy

from .constants import (
    RMA_DISPOSITIONS,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    NOT_FOUND,
)
from .master_data import units_to_each
from .outbox import RMA_CREATED, RMA_DISPOSED
from .validation import (
    require_enum_str,
    require_non_empty_str,
    require_strict_int,
    require_unit,
)


class RmaEngine:
    """RMA lifecycle registry (one instance per system)."""

    def __init__(self, master, ledger, freeze_registry, credit, outbox):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry
        self._credit = credit
        self._outbox = outbox
        self._rmas = {}

    # -------------------------------------------------------------- helpers
    def require_rma(self, rma_id):
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise ApiError(NOT_FOUND, "unknown rma: {}".format(rma_id))
        return rma

    # ----------------------------------------------------------- operations
    def create_rma(self, request):
        rma_id = require_non_empty_str(request, "rma_id")
        store_id = require_non_empty_str(request, "store_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")
        unit_credit = require_strict_int(request, "unit_credit", minimum=0)
        reason = require_non_empty_str(request, "reason")

        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        if rma_id in self._rmas:
            raise ApiError(DUPLICATE_ID, "rma already exists: {}".format(rma_id))

        quantity_each = units_to_each(sku, quantity, unit)
        source_bucket = store_on_hand_bucket(store_id)
        available = self._ledger.balance(source_bucket, sku_id)
        if available < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient store stock for sku {} in store {} "
                "(have {}, need {})".format(
                    sku_id, store_id, available, quantity_each
                ),
            )

        movement_id = self._ledger.unique_movement_id("RMA:{}".format(rma_id))
        self._ledger.record(
            movement_id,
            source_bucket,
            dc_quarantine_bucket(dc_id),
            sku_id,
            quantity_each,
        )
        total_credit = quantity_each * unit_credit
        rma = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": total_credit,
            "reason": reason,
            "status": "IN_QUARANTINE",
        }
        self._rmas[rma_id] = rma
        self._outbox.append(
            RMA_CREATED,
            rma_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_credit,
        )
        return deepcopy(rma)

    def dispose_rma(self, request):
        rma_id = require_non_empty_str(request, "rma_id")
        disposition = require_enum_str(request, "disposition", RMA_DISPOSITIONS)

        rma = self.require_rma(rma_id)
        if rma["status"] != "IN_QUARANTINE":
            raise ApiError(
                INVALID_STATE,
                "rma {} cannot be disposed in status {}".format(
                    rma_id, rma["status"]
                ),
            )

        dc_id = rma["dc_id"]
        sku_id = rma["sku_id"]
        quantity_each = rma["quantity_each"]
        quarantine_bucket = dc_quarantine_bucket(dc_id)
        sku = self._master.require_sku(sku_id)

        if disposition == "RESTOCK":
            if self._freeze.is_frozen(dc_id, sku_id):
                raise ApiError(
                    INVALID_STATE,
                    "dc {} is frozen for sku {}".format(dc_id, sku_id),
                )
            self._ledger.record(
                self._ledger.unique_movement_id("RMA-RESTOCK:{}".format(rma_id)),
                quarantine_bucket,
                dc_available_bucket(dc_id),
                sku_id,
                quantity_each,
            )
            rma["status"] = "RESTOCKED"
        else:
            self._ledger.record(
                self._ledger.unique_movement_id("RMA-RTV:{}".format(rma_id)),
                quarantine_bucket,
                vendor_credit_bucket(sku["supplier_id"]),
                sku_id,
                quantity_each,
            )
            rma["status"] = "RETURNED_TO_VENDOR"

        # --- refund the (store, supplier) bucket this sku is bought from,
        # floored at 0; the reported usage is the store-wide total.
        self._credit.refund(
            rma["store_id"], sku["supplier_id"], rma["total_credit"]
        )
        store_credit_used = self._credit.store_credit_used(rma["store_id"])

        self._outbox.append(
            RMA_DISPOSED,
            rma_id,
            store_id=rma["store_id"],
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=rma["total_credit"],
        )

        data = deepcopy(rma)
        data["store_credit_used"] = store_credit_used
        return data
