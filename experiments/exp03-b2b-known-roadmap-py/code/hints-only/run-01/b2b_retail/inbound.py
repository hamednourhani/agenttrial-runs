"""Inbound supplier receiving: supplier POs (EDI 855) and dock GRNs."""

from copy import deepcopy

from .constants import EXTERNAL_VENDOR, dc_available_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INVALID_STATE,
    NOT_FOUND,
    OVER_RECEIPT,
    VALIDATION_ERROR,
)
from .outbox import SPO_RECEIVED
from .pack_sizes import pack_units_to_each
from .validation import (
    require_non_empty_str,
    require_strict_int,
    require_unit,
)


class InboundEngine:
    def __init__(self, master, ledger, outbox):
        self._master = master
        self._ledger = ledger
        self._outbox = outbox
        self._supplier_pos = {}
        self._grn_ids = set()

    # -------------------------------------------------------------- helpers
    def require_supplier_po(self, spo_id):
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError(NOT_FOUND, "unknown supplier po: {}".format(spo_id))
        return spo

    def all_supplier_pos(self):
        """Read-only view of every supplier PO."""
        return list(self._supplier_pos.values())

    # ---------------------------------------------------- shared GRN registry
    def grn_exists(self, grn_id):
        """True iff ``grn_id`` was already consumed by any dock receipt."""
        return grn_id in self._grn_ids

    def reserve_grn(self, grn_id):
        """Claim ``grn_id`` for a receipt (shared across all receive paths)."""
        self._grn_ids.add(grn_id)

    # ----------------------------------------------------------- operations
    def create_supplier_po(self, request):
        spo_id = require_non_empty_str(request, "spo_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")

        self._master.require_supplier(supplier_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        if not self._master.is_supplier_linked(sku, supplier_id):
            raise ApiError(
                INVALID_STATE,
                "supplier {} is not linked to sku {}".format(supplier_id, sku_id),
            )
        if spo_id in self._supplier_pos:
            raise ApiError(DUPLICATE_ID, "supplier po already exists: {}".format(spo_id))

        pack = self._master.pack_for(sku, supplier_id)
        ordered_each = pack_units_to_each(pack, quantity, unit)
        moq_each = self._master.moq_each(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise ApiError(
                VALIDATION_ERROR,
                "ordered_each {} is below moq_each {} for sku {} supplier {}".format(
                    ordered_each, moq_each, sku_id, supplier_id
                ),
            )
        if ordered_each % pack["units_per_case"] != 0:
            raise ApiError(
                VALIDATION_ERROR,
                "ordered_each {} must be a whole number of cases of {} each "
                "for sku {} supplier {}".format(
                    ordered_each, pack["units_per_case"], sku_id, supplier_id
                ),
            )

        spo = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": "CREATED",
        }
        self._supplier_pos[spo_id] = spo
        return deepcopy(spo)

    def acknowledge_supplier_po(self, request):
        spo_id = require_non_empty_str(request, "spo_id")
        spo = self.require_supplier_po(spo_id)
        if spo["status"] != "CREATED":
            raise ApiError(
                INVALID_STATE,
                "supplier po {} cannot be acknowledged in status {}".format(spo_id, spo["status"]),
            )
        spo["status"] = "ACKNOWLEDGED"
        return deepcopy(spo)

    def receive_supplier_goods(self, request):
        grn_id = require_non_empty_str(request, "grn_id")
        spo_id = require_non_empty_str(request, "spo_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")

        spo = self.require_supplier_po(spo_id)
        if spo["status"] not in ("ACKNOWLEDGED", "PARTIALLY_RECEIVED"):
            raise ApiError(
                INVALID_STATE,
                "supplier po {} cannot receive goods in status {}".format(spo_id, spo["status"]),
            )
        if grn_id in self._grn_ids:
            raise ApiError(DUPLICATE_ID, "grn already exists: {}".format(grn_id))
        sku = self._master.require_sku(spo["sku_id"])
        # convert with the pack configuration of the PO's own supplier
        quantity_each = self._master.quantity_each(
            sku, quantity, unit, spo["supplier_id"]
        )
        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise ApiError(
                OVER_RECEIPT,
                "over-receipt rejected: received {} + {} > ordered {}".format(
                    spo["received_each"], quantity_each, spo["ordered_each"]
                ),
            )

        movement_id = self._ledger.unique_movement_id("GRN:{}:{}".format(grn_id, spo_id))
        self._ledger.record(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available_bucket(spo["dc_id"]),
            spo["sku_id"],
            quantity_each,
        )
        self._grn_ids.add(grn_id)
        spo["received_each"] += quantity_each
        spo["status"] = (
            "RECEIVED" if spo["received_each"] == spo["ordered_each"] else "PARTIALLY_RECEIVED"
        )
        self._outbox.append(
            SPO_RECEIVED,
            spo_id,
            store_id=None,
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
            "status": spo["status"],
        }
