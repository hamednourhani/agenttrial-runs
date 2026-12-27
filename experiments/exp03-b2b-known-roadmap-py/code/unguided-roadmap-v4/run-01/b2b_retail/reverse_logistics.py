"""Reverse logistics: store-to-DC RMA returns with credit reversal."""

from .errors import DomainError
from .ledger import dc_available, dc_quarantine, store_on_hand, vendor_credit
from .validation import require_int, require_positive_int, require_str, require_unit

IN_QUARANTINE = "IN_QUARANTINE"
RESTOCKED = "RESTOCKED"
RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

RESTOCK = "RESTOCK"
RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
DISPOSITIONS = (RESTOCK, RETURN_TO_VENDOR)


def _copy_rma(rma):
    return {
        "rma_id": rma["rma_id"],
        "store_id": rma["store_id"],
        "dc_id": rma["dc_id"],
        "sku_id": rma["sku_id"],
        "quantity_each": rma["quantity_each"],
        "total_credit": rma["total_credit"],
        "reason": rma["reason"],
        "status": rma["status"],
    }


class RmaService:
    """Store returns quarantined at a DC, then restocked or sent to vendor."""

    def __init__(self, master, ledger, reconciliation, outbox=None):
        self.master = master
        self.ledger = ledger
        self.reconciliation = reconciliation
        self.outbox = outbox
        self.rmas = {}

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def create_rma(self, request):
        rma_id = require_str(request, "rma_id")
        store_id = require_str(request, "store_id")
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)
        unit_credit = require_int(request, "unit_credit", minimum=0)
        reason = require_str(request, "reason")

        if rma_id in self.rmas:
            raise DomainError("DUPLICATE", f"rma_id already exists: {rma_id}")
        self.master.get_store(store_id)
        self.master.get_dc(dc_id)
        sku = self.master.get_sku(sku_id)
        quantity_each = self.master.to_each(sku, quantity, unit)

        source_bucket = store_on_hand(store_id)
        if self.ledger.balance(source_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {source_bucket} for {sku_id}",
            )

        movement_id = self.ledger.next_movement_id(f"RMA:{rma_id}")
        self.ledger.apply(
            movement_id,
            source_bucket,
            dc_quarantine(dc_id),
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
            "status": IN_QUARANTINE,
        }
        self.rmas[rma_id] = rma
        if self.outbox is not None:
            self.outbox.append(
                "RMA_CREATED",
                rma_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=quantity_each,
                amount=rma["total_credit"],
            )
        return _copy_rma(rma)

    def dispose_rma(self, request):
        rma_id = require_str(request, "rma_id")
        disposition = require_str(request, "disposition")
        if disposition not in DISPOSITIONS:
            raise DomainError(
                "VALIDATION_ERROR",
                f"disposition must be one of {', '.join(DISPOSITIONS)}",
            )

        rma = self.rmas.get(rma_id)
        if rma is None:
            raise DomainError("NOT_FOUND", f"unknown rma_id: {rma_id}")
        if rma["status"] != IN_QUARANTINE:
            raise DomainError(
                "INVALID_STATE",
                f"rma {rma_id} cannot be disposed from status {rma['status']}",
            )

        dc_id = rma["dc_id"]
        sku_id = rma["sku_id"]
        quantity_each = rma["quantity_each"]
        quarantine_bucket = dc_quarantine(dc_id)

        if disposition == RESTOCK:
            if self.reconciliation.is_frozen(dc_id, sku_id):
                raise DomainError(
                    "LOCATION_FROZEN", f"sku {sku_id} is frozen at {dc_id}"
                )
            target_bucket = dc_available(dc_id)
            new_status = RESTOCKED
        else:
            sku = self.master.get_sku(sku_id)
            target_bucket = vendor_credit(sku["supplier_id"])
            new_status = RETURNED_TO_VENDOR

        if self.ledger.balance(quarantine_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {quarantine_bucket} for {sku_id}",
            )

        movement_id = self.ledger.next_movement_id(f"RMA:{rma_id}")
        self.ledger.apply(
            movement_id, quarantine_bucket, target_bucket, sku_id, quantity_each
        )
        rma["status"] = new_status

        # Reverse the store credit consumed by this return in the exact
        # (store, supplier) bucket the SKU belongs to.
        store_id = rma["store_id"]
        sku = self.master.get_sku(sku_id)
        supplier_id = sku["supplier_id"]
        self.master.credit.refund(
            store_id, {supplier_id: rma["total_credit"]}
        )
        store_credit_used = self.master.credit.total_used(store_id)

        result = _copy_rma(rma)
        result["store_credit_used"] = store_credit_used
        if self.outbox is not None:
            self.outbox.append(
                "RMA_DISPOSED",
                rma_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=quantity_each,
                amount=rma["total_credit"],
            )
        return result
