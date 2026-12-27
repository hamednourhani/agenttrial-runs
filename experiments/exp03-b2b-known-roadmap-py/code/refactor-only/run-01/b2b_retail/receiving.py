"""Inbound supplier POs and DC dock receiving (Part 4)."""

import copy

from .constants import (
    SUPPLIER_PO_ACKNOWLEDGED,
    SUPPLIER_PO_CREATED,
    SUPPLIER_PO_PARTIALLY_RECEIVED,
    SUPPLIER_PO_RECEIVED,
)
from .master_data import convert_to_each
from .outbox import EVENT_SPO_RECEIVED
from .validation import (
    DomainError,
    require_field,
    require_int_field,
    require_lookup,
    require_str_field,
    require_unique,
)

_RECEIVABLE_STATUSES = (SUPPLIER_PO_ACKNOWLEDGED, SUPPLIER_PO_PARTIALLY_RECEIVED)
# Statuses whose ordered-but-not-yet-received stock is still inbound.
_INBOUND_STATUSES = (
    SUPPLIER_PO_CREATED,
    SUPPLIER_PO_ACKNOWLEDGED,
    SUPPLIER_PO_PARTIALLY_RECEIVED,
)


class GrnRegistry:
    """Shared registry of consumed GRN ids across every receiving path."""

    def __init__(self):
        self._grn_ids = set()

    def require_new(self, grn_id):
        """Reject a GRN id that has already been used by any receipt."""
        if grn_id in self._grn_ids:
            raise DomainError(
                "DUPLICATE_GRN", f"grn_id '{grn_id}' has already been used"
            )

    def add(self, grn_id):
        self._grn_ids.add(grn_id)


class ReceivingService:
    """Supplier PO lifecycle (EDI 855) plus Goods-Received Notes."""

    def __init__(self, master_data, ledger, grns, outbox):
        self._master = master_data
        self._ledger = ledger
        self._grns = grns
        self._outbox = outbox
        self._supplier_pos = {}

    def create_supplier_po(self, request):
        spo_id = require_str_field(request, "spo_id")
        supplier_id = require_str_field(request, "supplier_id")
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")

        require_unique(self._supplier_pos, spo_id, "supplier PO", "DUPLICATE_SPO")
        self._master.require_supplier(supplier_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        pack = self._master.resolve_pack(sku, supplier_id)
        ordered_each = convert_to_each(pack, quantity, unit)
        self._require_supplier_order_terms(sku_id, supplier_id, pack, ordered_each)

        spo = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": SUPPLIER_PO_CREATED,
        }
        self._supplier_pos[spo_id] = spo
        return copy.deepcopy(spo)

    def acknowledge_supplier_po(self, request):
        spo_id = require_str_field(request, "spo_id")
        spo = self._require_transition(spo_id, (SUPPLIER_PO_CREATED,), "acknowledged")
        spo["status"] = SUPPLIER_PO_ACKNOWLEDGED
        return copy.deepcopy(spo)

    def receive_supplier_goods(self, request):
        grn_id = require_str_field(request, "grn_id")
        spo_id = require_str_field(request, "spo_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")

        self._grns.require_new(grn_id)
        spo = self.require_receivable_spo(spo_id)
        quantity_each = self.convert_receipt_quantity(spo, quantity, unit)

        self._ledger.record_inbound(
            f"GRN:{grn_id}", spo["dc_id"], spo["sku_id"], quantity_each
        )
        self._grns.add(grn_id)
        status = self.apply_spo_receipt(spo, quantity_each)
        self._outbox.emit(
            EVENT_SPO_RECEIVED,
            spo_id,
            dc_id=spo["dc_id"],
            sku_id=spo["sku_id"],
            quantity_each=quantity_each,
            amount=0,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": spo["dc_id"],
            "sku_id": spo["sku_id"],
            "received_each": quantity_each,
            "total_received_each": spo["received_each"],
            "status": status,
        }

    def find_supplier_po(self, spo_id):
        """Return the stored supplier PO record, or ``None`` when unknown."""
        return self._supplier_pos.get(spo_id)

    def inbound_outstanding_each(self, dc_id, sku_id):
        """Ordered-but-unreceived Each still inbound to ``(dc_id, sku_id)``."""
        return sum(
            spo["ordered_each"] - spo["received_each"]
            for spo in self._supplier_pos.values()
            if spo["dc_id"] == dc_id
            and spo["sku_id"] == sku_id
            and spo["status"] in _INBOUND_STATUSES
        )

    # ------------------------------------------------------------------
    # Shared receipt rules reused by every dock receiving path
    # ------------------------------------------------------------------
    def require_receivable_spo(self, spo_id):
        """Return the supplier PO, failing unless it can still be received."""
        return self._require_transition(spo_id, _RECEIVABLE_STATUSES, "received")

    def convert_receipt_quantity(self, spo, quantity, unit):
        """Convert a dock receipt to Each and reject an over-receipt."""
        sku = self._master.require_sku(spo["sku_id"])
        pack = self._master.resolve_pack(sku, spo["supplier_id"])
        quantity_each = convert_to_each(pack, quantity, unit)
        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise DomainError(
                "OVER_RECEIPT",
                f"receiving {quantity_each} would exceed ordered "
                f"{spo['ordered_each']} for supplier PO '{spo['spo_id']}'",
            )
        return quantity_each

    def apply_spo_receipt(self, spo, quantity_each):
        """Credit a supplier PO receipt and return its advanced status."""
        spo["received_each"] += quantity_each
        spo["status"] = (
            SUPPLIER_PO_RECEIVED
            if spo["received_each"] == spo["ordered_each"]
            else SUPPLIER_PO_PARTIALLY_RECEIVED
        )
        return spo["status"]

    def _require_supplier_order_terms(self, sku_id, supplier_id, pack, ordered_each):
        """Enforce MOQ and whole-supplier-case ordering for a supplier PO."""
        moq_each = self._master.supplier_moq_each(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise DomainError(
                "MOQ_NOT_MET",
                f"ordered_each {ordered_each} is below moq_each {moq_each} for "
                f"sku '{sku_id}' and supplier '{supplier_id}'",
            )
        units_per_case = pack["units_per_case"]
        if ordered_each % units_per_case != 0:
            raise DomainError(
                "NON_CASE_MULTIPLE",
                f"ordered_each {ordered_each} is not a multiple of "
                f"{units_per_case} units per case for sku '{sku_id}' and "
                f"supplier '{supplier_id}'",
            )

    def _require_transition(self, spo_id, allowed_statuses, action):
        spo = require_lookup(self._supplier_pos, spo_id, "supplier PO")
        if spo["status"] not in allowed_statuses:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"supplier PO '{spo_id}' in status '{spo['status']}' cannot be {action}",
            )
        return spo
