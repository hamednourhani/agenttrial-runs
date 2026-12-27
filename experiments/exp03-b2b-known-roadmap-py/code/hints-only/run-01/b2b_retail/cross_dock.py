"""Direct dock-to-staging cross-docking.

Inbound supplier deliveries can be cross-docked straight into outbound staging
so that ``BACKORDERED`` store POs are fulfilled without the stock ever landing
in ``DC:<dc_id>:AVAILABLE``.  Every accepted cross-dock appends exactly two
ledger movements::

    EXTERNAL_VENDOR -> DC:<dc_id>:INBOUND_DOCK
    DC:<dc_id>:INBOUND_DOCK -> DC:<dc_id>:OUTBOUND_STAGING

A full cross-dock stages the target PO in place (``status="STAGED"``).  A
partial cross-dock stages a child PO ``<target>-CD-<n>`` and leaves the
remainder of the target PO backordered.
"""

from .constants import (
    EXTERNAL_VENDOR,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INVALID_STATE,
    NOT_FOUND,
    OVER_RECEIPT,
    VALIDATION_ERROR,
)
from .outbox import PO_STAGED
from .validation import require_non_empty_str, require_strict_int, require_unit

#: Supplier PO statuses that still have outstanding inbound quantity.
CROSS_DOCKABLE_SPO_STATUSES = ("ACKNOWLEDGED", "PARTIALLY_RECEIVED")


class CrossDockEngine:
    """Dock-to-staging cross-dock receiving (one instance per system)."""

    def __init__(
        self, master, ledger, inbound, replenishment, freeze_registry, credit, outbox
    ):
        self._master = master
        self._ledger = ledger
        self._inbound = inbound
        self._replenishment = replenishment
        self._freeze = freeze_registry
        self._credit = credit
        self._outbox = outbox
        # target_po_id -> number of partial cross-docks staged so far
        self._partial_counts = {}

    # -------------------------------------------------------------- helpers
    def _resolve_target_line(self, target_po_id, dc_id, sku_id):
        """Validate the target PO and return its single matching line."""
        po = self._replenishment.require_po(target_po_id)
        if po.get("status") != "BACKORDERED":
            raise ApiError(
                INVALID_STATE,
                "po {} cannot be cross-docked in status {}".format(
                    target_po_id, po.get("status")
                ),
            )
        if po.get("dc_id") != dc_id:
            raise ApiError(
                NOT_FOUND,
                "po {} has no line for dc {} sku {}".format(target_po_id, dc_id, sku_id),
            )
        matching = [
            line for line in po.get("lines", []) if line.get("sku_id") == sku_id
        ]
        if not matching:
            raise ApiError(
                NOT_FOUND,
                "po {} has no line for sku {}".format(target_po_id, sku_id),
            )
        if len(matching) > 1:
            raise ApiError(
                INVALID_STATE,
                "po {} has multiple lines for sku {}".format(target_po_id, sku_id),
            )
        return po, matching[0]

    # ----------------------------------------------------------- operations
    def receive_cross_dock(self, request):
        grn_id = require_non_empty_str(request, "grn_id")
        spo_id = require_non_empty_str(request, "spo_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")
        target_po_id = require_non_empty_str(request, "target_po_id")

        spo = self._inbound.require_supplier_po(spo_id)
        if spo["status"] not in CROSS_DOCKABLE_SPO_STATUSES:
            raise ApiError(
                INVALID_STATE,
                "supplier po {} cannot cross-dock in status {}".format(
                    spo_id, spo["status"]
                ),
            )
        if self._inbound.grn_exists(grn_id):
            raise ApiError(DUPLICATE_ID, "grn already exists: {}".format(grn_id))

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        po, target_line = self._resolve_target_line(target_po_id, dc_id, sku_id)

        if self._freeze.is_frozen(dc_id, sku_id):
            raise ApiError(
                INVALID_STATE, "dc {} is frozen for sku {}".format(dc_id, sku_id)
            )

        # --- pack conversion uses the SPO's own supplier pack configuration
        sku = self._master.require_sku(sku_id)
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

        target_po_line_each = target_line["quantity_each"]
        if quantity_each > target_po_line_each:
            raise ApiError(
                VALIDATION_ERROR,
                "cross-dock quantity {} exceeds backordered line quantity {} "
                "on po {}".format(quantity_each, target_po_line_each, target_po_id),
            )

        unit_price = self._replenishment.unit_price_for(target_po_id)
        store_id = po["store_id"]
        self._master.require_store(store_id)

        # --- per-supplier attribution: the staged quantity comes off the
        # target PO's line, in the order its suppliers were recorded.
        entries = self._replenishment.po_line_suppliers(target_po_id).get(sku_id) or [
            (sku["supplier_id"], target_po_line_each)
        ]
        staged_entries, _unallocated = self._replenishment.allocate_across_suppliers(
            entries, quantity_each
        )
        remaining_entries = self._replenishment.subtract_suppliers(
            entries, staged_entries
        )
        staged_costs = self._replenishment.supplier_costs(
            {sku_id: staged_entries}, unit_price
        )
        # --- credit invariant: only the staged quantity is charged, but it is
        # checked before any state change.
        self._credit.require_headroom_costs(store_id, staged_costs)

        remaining = target_po_line_each - quantity_each
        child_id = None
        if remaining > 0:
            next_index = self._partial_counts.get(target_po_id, 0) + 1
            child_id = "{}-CD-{}".format(target_po_id, next_index)
            if self._replenishment.po_exists(child_id):
                raise ApiError(
                    DUPLICATE_ID, "child po already exists: {}".format(child_id)
                )

        # --- commit (all validation passed): two dock legs, never AVAILABLE
        inbound_bucket = dc_inbound_dock_bucket(dc_id)
        staging_bucket = dc_outbound_staging_bucket(dc_id)
        dock_movement_id = self._ledger.unique_movement_id(
            "CROSS-DOCK:{}:DOCK".format(grn_id)
        )
        self._ledger.record(
            dock_movement_id, EXTERNAL_VENDOR, inbound_bucket, sku_id, quantity_each
        )
        stage_movement_id = self._ledger.unique_movement_id(
            "CROSS-DOCK:{}:STAGE".format(grn_id)
        )
        self._ledger.record(
            stage_movement_id, inbound_bucket, staging_bucket, sku_id, quantity_each
        )
        self._inbound.reserve_grn(grn_id)

        spo["received_each"] += quantity_each
        spo["status"] = (
            "RECEIVED"
            if spo["received_each"] == spo["ordered_each"]
            else "PARTIALLY_RECEIVED"
        )
        self._credit.charge_costs(store_id, staged_costs)

        if remaining == 0:
            po["status"] = "STAGED"
            po["staged_po_id"] = target_po_id
            po["remaining_backorder_each"] = 0
            staged_po_id = target_po_id
            self._replenishment.add_po_charge(target_po_id, staged_costs)
            self._replenishment.set_po_line_suppliers(
                target_po_id, {sku_id: remaining_entries}
            )
        else:
            target_line["quantity_each"] = remaining
            po["total_cost"] = remaining * unit_price if remaining > 0 else 0
            po["staged_po_id"] = child_id
            po["remaining_backorder_each"] = remaining
            child = {
                "po_id": child_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "STAGED",
                "total_cost": quantity_each * unit_price,
                "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
            }
            self._replenishment.put_po(child)
            self._replenishment.record_unit_price(child_id, unit_price)
            self._replenishment.record_po_charge(
                child_id, staged_costs, {sku_id: staged_entries}
            )
            self._replenishment.set_po_line_suppliers(
                target_po_id, {sku_id: remaining_entries}
            )
            self._partial_counts[target_po_id] = self._partial_counts.get(
                target_po_id, 0
            ) + 1
            staged_po_id = child_id

        self._outbox.append(
            PO_STAGED,
            staged_po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=sum(staged_costs.values()),
        )

        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining,
            "spo_status": spo["status"],
        }
