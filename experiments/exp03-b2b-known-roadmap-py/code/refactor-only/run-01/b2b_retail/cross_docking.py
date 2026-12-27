"""Direct dock-to-staging cross-docking for backordered store POs (Task 07).

Inbound supplier deliveries are received straight onto the DC dock and then
staged for outbound dispatch, so they fulfil a ``BACKORDERED`` store PO
without ever touching ``DC:<dc_id>:AVAILABLE``.
"""

from .constants import (
    EXTERNAL_VENDOR,
    PO_STATUS_BACKORDERED,
    PO_STATUS_STAGED,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from .outbox import EVENT_PO_STAGED, emit_po_event
from .purchasing import build_po, po_line_detail, supplier_charges
from .reconciliation import require_unfrozen
from .validation import DomainError, require_field, require_int_field, require_str_field


class CrossDockService:
    """Stages inbound supplier stock directly against backordered store POs."""

    def __init__(
        self, master_data, ledger, freezes, replenishment, receiving, grns, outbox
    ):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._replenishment = replenishment
        self._receiving = receiving
        self._grns = grns
        self._outbox = outbox
        self._staged_child_sequences = {}

    def receive_cross_dock(self, request):
        grn_id = require_str_field(request, "grn_id")
        spo_id = require_str_field(request, "spo_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")
        target_po_id = require_str_field(request, "target_po_id")

        # Every rule is checked before any state changes, so a rejected
        # cross-dock leaves the ledger, credit, SPO and POs untouched.
        self._grns.require_new(grn_id)
        spo = self._receiving.require_receivable_spo(spo_id)
        quantity_each = self._receiving.convert_receipt_quantity(spo, quantity, unit)

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        po = self._replenishment.require_po(target_po_id)
        if po["status"] != PO_STATUS_BACKORDERED:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{target_po_id}' in status '{po['status']}' cannot be cross-docked",
            )
        line = self._require_backorder_line(po, dc_id, sku_id)
        require_unfrozen(self._freezes, dc_id, sku_id)

        line_each = line["quantity_each"]
        if quantity_each > line_each:
            raise DomainError(
                "EXCEEDS_BACKORDER",
                f"cross-dock quantity {quantity_each} exceeds backordered "
                f"{line_each} for sku '{sku_id}' on PO '{target_po_id}'",
            )
        unit_price = self._replenishment.unit_price(target_po_id)
        supplier_id = self._line_supplier(target_po_id, sku_id)
        charges = supplier_charges(
            [po_line_detail(sku_id, supplier_id, quantity_each)], unit_price
        )
        self._master.require_credit_available(po["store_id"], charges)

        self._record_dock_movements(grn_id, dc_id, sku_id, quantity_each)
        self._grns.add(grn_id)
        spo_status = self._receiving.apply_spo_receipt(spo, quantity_each)

        remaining_each = line_each - quantity_each
        if remaining_each == 0:
            staged_po_id = target_po_id
            self._stage_full_po(po, quantity_each, unit_price)
        else:
            staged_po_id = self._stage_partial_po(
                po, line, sku_id, quantity_each, remaining_each, unit_price
            )
        self._replenishment.charge_po_credit(staged_po_id, po["store_id"], charges)
        emit_po_event(
            self._outbox,
            EVENT_PO_STAGED,
            po,
            sku_id,
            quantity_each,
            quantity_each * unit_price,
            entity_id=staged_po_id,
        )

        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining_each,
            "spo_status": spo_status,
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _line_supplier(self, po_id, sku_id):
        """Supplier the backorder line of ``po_id`` for ``sku_id`` was sourced from.

        Public PO lines fold repeated SKUs, so a folded line sourced from one
        supplier uses that supplier; an ambiguous mix falls back to the SKU's
        default registered supplier.
        """
        suppliers = {
            detail["supplier_id"]
            for detail in self._replenishment.line_details(po_id)
            if detail["sku_id"] == sku_id
        }
        if len(suppliers) == 1:
            return suppliers.pop()
        return self._master.require_sku(sku_id)["supplier_id"]

    def _record_dock_movements(self, grn_id, dc_id, sku_id, quantity_each):
        """Land stock on the dock, then stage it for outbound dispatch."""
        inbound_dock_bucket = dc_inbound_dock_bucket(dc_id)
        self._ledger.record_internal(
            f"GRN:{grn_id}:CROSS_DOCK",
            EXTERNAL_VENDOR,
            inbound_dock_bucket,
            sku_id,
            quantity_each,
        )
        self._ledger.record_internal(
            f"GRN:{grn_id}:STAGE",
            inbound_dock_bucket,
            dc_outbound_staging_bucket(dc_id),
            sku_id,
            quantity_each,
        )

    def _require_backorder_line(self, po, dc_id, sku_id):
        """Return the single line of ``po`` matching the SPO's DC and SKU."""
        if po["dc_id"] != dc_id:
            raise DomainError(
                "DC_MISMATCH",
                f"PO '{po['po_id']}' is routed to dc '{po['dc_id']}', not '{dc_id}'",
            )
        matching = [line for line in po["lines"] if line["sku_id"] == sku_id]
        if len(matching) != 1:
            raise DomainError(
                "SKU_NOT_ON_PO",
                f"PO '{po['po_id']}' must carry exactly one line for sku '{sku_id}'",
            )
        return matching[0]

    def _stage_full_po(self, po, staged_each, unit_price):
        """Turn the whole target PO into staged outbound stock."""
        total_cost = self._staged_total_cost(po, staged_each, unit_price)
        po["status"] = PO_STATUS_STAGED
        po["total_cost"] = total_cost
        po["staged_po_id"] = po["po_id"]
        po["remaining_backorder_each"] = 0

    def _stage_partial_po(
        self, po, line, sku_id, staged_each, remaining_each, unit_price
    ):
        """Stage part of the target PO as a child, leaving the rest backordered."""
        child_id = self._next_staged_child_id(po["po_id"])
        self._replenishment.add_po(
            build_po(
                child_id,
                po["store_id"],
                po["dc_id"],
                PO_STATUS_STAGED,
                staged_each * unit_price,
                [{"sku_id": sku_id, "quantity_each": staged_each}],
            ),
            unit_price,
        )
        po["total_cost"] = self._staged_total_cost(po, remaining_each, unit_price)
        line["quantity_each"] = remaining_each
        po["staged_po_id"] = child_id
        po["remaining_backorder_each"] = remaining_each
        return child_id

    def _staged_total_cost(self, po, quantity_each, unit_price):
        """Cost a PO still carries: only POs that were costed stay costed."""
        if po["total_cost"] > 0:
            return quantity_each * unit_price
        return 0

    def _next_staged_child_id(self, target_po_id):
        """Allocate the next unused ``<target>-CD-<n>`` staged child id."""
        sequence = self._staged_child_sequences.get(target_po_id, 0)
        while True:
            sequence += 1
            candidate = f"{target_po_id}-CD-{sequence}"
            if not self._replenishment.has_po(candidate):
                self._staged_child_sequences[target_po_id] = sequence
                return candidate
