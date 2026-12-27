"""Inbound supplier receiving: supplier POs, acknowledgements and GRNs."""

from .errors import DomainError
from .ledger import EXTERNAL_VENDOR, dc_available
from .validation import require_positive_int, require_str, require_unit

CREATED = "CREATED"
ACKNOWLEDGED = "ACKNOWLEDGED"
PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
RECEIVED = "RECEIVED"

_RECEIVABLE_STATUSES = (ACKNOWLEDGED, PARTIALLY_RECEIVED)


def _copy_spo(spo):
    return {
        "spo_id": spo["spo_id"],
        "supplier_id": spo["supplier_id"],
        "dc_id": spo["dc_id"],
        "sku_id": spo["sku_id"],
        "ordered_each": spo["ordered_each"],
        "received_each": spo["received_each"],
        "status": spo["status"],
    }


class ReceivingService:
    """Upstream supplier PO lifecycle and dock receiving."""

    def __init__(self, master, ledger, outbox=None):
        self.master = master
        self.ledger = ledger
        self.outbox = outbox
        self.supplier_pos = {}
        self.grns = {}

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def create_supplier_po(self, request):
        spo_id = require_str(request, "spo_id")
        supplier_id = require_str(request, "supplier_id")
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)

        if spo_id in self.supplier_pos:
            raise DomainError("DUPLICATE", f"spo_id already exists: {spo_id}")
        self.master.get_supplier(supplier_id)
        self.master.get_dc(dc_id)
        sku = self.master.get_sku(sku_id)
        # Vendor pack resolution also rejects suppliers not linked to the SKU.
        pack = self.master.resolve_pack(sku, supplier_id)

        ordered_each = self.master.to_each(
            sku, quantity, unit, supplier_id=supplier_id
        )

        moq_each = self.master.get_supplier_moq(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise DomainError(
                "VALIDATION_ERROR",
                f"ordered_each {ordered_each} is below MOQ {moq_each} for "
                f"({sku_id}, {supplier_id})",
            )
        units_per_case = pack["units_per_case"]
        if ordered_each % units_per_case != 0:
            raise DomainError(
                "VALIDATION_ERROR",
                f"ordered_each {ordered_each} must be a multiple of "
                f"units_per_case {units_per_case}",
            )
        spo = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": CREATED,
        }
        self.supplier_pos[spo_id] = spo
        return _copy_spo(spo)

    def acknowledge_supplier_po(self, request):
        spo_id = require_str(request, "spo_id")
        spo = self.supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        if spo["status"] != CREATED:
            raise DomainError(
                "INVALID_STATE",
                f"spo {spo_id} cannot be acknowledged from status {spo['status']}",
            )
        spo["status"] = ACKNOWLEDGED
        return _copy_spo(spo)

    def receive_supplier_goods(self, request):
        grn_id = require_str(request, "grn_id")
        spo_id = require_str(request, "spo_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)

        if grn_id in self.grns:
            raise DomainError("DUPLICATE", f"grn_id already exists: {grn_id}")
        spo = self.supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        if spo["status"] not in _RECEIVABLE_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                f"spo {spo_id} cannot be received from status {spo['status']}",
            )

        sku = self.master.get_sku(spo["sku_id"])
        quantity_each = self.master.to_each(
            sku, quantity, unit, supplier_id=spo["supplier_id"]
        )

        # Over-receipt invariant, checked before any state or ledger change.
        total_received = spo["received_each"] + quantity_each
        if total_received > spo["ordered_each"]:
            raise DomainError(
                "OVER_RECEIPT",
                f"receiving {quantity_each} would exceed ordered {spo['ordered_each']}",
            )

        movement_id = self.ledger.next_movement_id(f"GRN:{grn_id}")
        self.ledger.apply(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available(spo["dc_id"]),
            spo["sku_id"],
            quantity_each,
        )
        spo["received_each"] = total_received
        spo["status"] = (
            RECEIVED if total_received == spo["ordered_each"] else PARTIALLY_RECEIVED
        )

        result = {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": spo["dc_id"],
            "sku_id": spo["sku_id"],
            "received_each": quantity_each,
            "total_received_each": total_received,
            "status": spo["status"],
        }
        self.grns[grn_id] = dict(result)
        if self.outbox is not None:
            self.outbox.append(
                "SPO_RECEIVED",
                spo_id,
                store_id=None,
                dc_id=spo["dc_id"],
                sku_id=spo["sku_id"],
                quantity_each=quantity_each,
                amount=0,
            )
        return dict(result)
