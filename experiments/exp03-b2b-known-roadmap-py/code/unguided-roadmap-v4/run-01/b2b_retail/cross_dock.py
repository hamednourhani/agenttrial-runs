"""Direct dock-to-staging cross-docking for backordered store orders.

Inbound vendor deliveries can be routed straight through the DC without ever
touching ``DC:<dc_id>:AVAILABLE``: stock lands in ``DC:<dc_id>:INBOUND_DOCK``
and is immediately moved to ``DC:<dc_id>:OUTBOUND_STAGING`` against a
``BACKORDERED`` store purchase order.
"""

from .errors import DomainError
from .ledger import EXTERNAL_VENDOR, dc_inbound_dock, dc_outbound_staging
from .orders import BACKORDERED, STAGED
from .receiving import ACKNOWLEDGED, PARTIALLY_RECEIVED, RECEIVED
from .validation import require_positive_int, require_str, require_unit

_RECEIVABLE_STATUSES = (ACKNOWLEDGED, PARTIALLY_RECEIVED)


class CrossDockService:
    """Dock-to-staging cross-dock receiving tied to backordered store POs."""

    def __init__(
        self, master, ledger, orders, receiving, reconciliation, outbox=None
    ):
        self.master = master
        self.ledger = ledger
        self.orders = orders
        self.receiving = receiving
        self.reconciliation = reconciliation
        self.outbox = outbox
        # target_po_id -> last numbered partial cross-dock child.
        self._cd_seq = {}

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _line_supplier(self, po, sku_id, sku):
        """Return the supplier that owns the PO's line for ``sku_id``."""
        breakdown = (po.get("sku_suppliers") or {}).get(sku_id) or {}
        if breakdown:
            return next(iter(breakdown))
        return sku["supplier_id"]

    def _next_child_index(self, target_po_id):
        """Return the next free ``{target}-CD-{n}`` ordinal without mutating."""
        prefix = f"{target_po_id}-CD-"
        highest = self._cd_seq.get(target_po_id, 0)
        for po_id in self.orders.pos:
            if not po_id.startswith(prefix):
                continue
            suffix = po_id[len(prefix):]
            if suffix.isdigit():
                highest = max(highest, int(suffix))
        return highest + 1

    # ------------------------------------------------------------------
    # operation
    # ------------------------------------------------------------------
    def receive_cross_dock(self, request):
        grn_id = require_str(request, "grn_id")
        spo_id = require_str(request, "spo_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)
        target_po_id = require_str(request, "target_po_id")

        # Shared GRN namespace with ordinary inbound supplier receiving.
        if grn_id in self.receiving.grns:
            raise DomainError("DUPLICATE", f"grn_id already exists: {grn_id}")

        spo = self.receiving.supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        if spo["status"] not in _RECEIVABLE_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                f"spo {spo_id} cannot be received from status {spo['status']}",
            )

        target_po = self.orders.pos.get(target_po_id)
        if target_po is None:
            raise DomainError("NOT_FOUND", f"unknown po_id: {target_po_id}")
        if target_po["status"] != BACKORDERED:
            raise DomainError(
                "INVALID_STATE",
                f"po {target_po_id} cannot be cross-docked from status "
                f"{target_po['status']}",
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        if target_po["dc_id"] != dc_id:
            raise DomainError(
                "VALIDATION_ERROR",
                f"po {target_po_id} is not routed to dc {dc_id}",
            )
        matches = [
            line for line in target_po["lines"] if line["sku_id"] == sku_id
        ]
        if len(matches) != 1:
            raise DomainError(
                "VALIDATION_ERROR",
                f"po {target_po_id} must have exactly one line for sku "
                f"{sku_id}",
            )
        target_line = matches[0]

        if self.reconciliation.is_frozen(dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN", f"sku {sku_id} is frozen at {dc_id}"
            )

        sku = self.master.get_sku(sku_id)
        quantity_each = self.master.to_each(
            sku, quantity, unit, supplier_id=spo["supplier_id"]
        )

        # SPO over-receipt invariant.
        total_received = spo["received_each"] + quantity_each
        if total_received > spo["ordered_each"]:
            raise DomainError(
                "OVER_RECEIPT",
                f"receiving {quantity_each} would exceed ordered "
                f"{spo['ordered_each']}",
            )

        # Target PO line invariant.
        target_line_each = target_line["quantity_each"]
        if quantity_each > target_line_each:
            raise DomainError(
                "VALIDATION_ERROR",
                f"cross-dock quantity {quantity_each} exceeds target line "
                f"quantity {target_line_each}",
            )

        # Store credit invariant: charge the (store, supplier) bucket of the
        # target PO line's supplier.
        store_id = target_po["store_id"]
        self.master.get_store(store_id)
        unit_price = target_po.get("unit_price", 0)
        cost = quantity_each * unit_price
        supplier_id = self._line_supplier(target_po, sku_id, sku)
        charges = {supplier_id: cost}
        self.master.credit.check(store_id, charges)

        # Plan the partial cross-dock child before mutating any state.
        remaining = target_line_each - quantity_each
        ordinal = None
        if remaining > 0:
            ordinal = self._next_child_index(target_po_id)
            child_id = f"{target_po_id}-CD-{ordinal}"
            if child_id in self.orders.pos:
                raise DomainError(
                    "DUPLICATE",
                    f"cross-dock child po_id already exists: {child_id}",
                )

        # --------------------------------------------------------------
        # All rules satisfied - apply atomically.
        # --------------------------------------------------------------
        dock_bucket = dc_inbound_dock(dc_id)
        staging_bucket = dc_outbound_staging(dc_id)
        movement_id = self.ledger.next_movement_id(f"GRN:{grn_id}")
        self.ledger.apply(
            movement_id, EXTERNAL_VENDOR, dock_bucket, sku_id, quantity_each
        )
        movement_id = self.ledger.next_movement_id(f"GRN:{grn_id}")
        self.ledger.apply(
            movement_id, dock_bucket, staging_bucket, sku_id, quantity_each
        )

        spo["received_each"] = total_received
        spo["status"] = (
            RECEIVED if total_received == spo["ordered_each"] else PARTIALLY_RECEIVED
        )

        self.master.credit.charge(store_id, charges)

        if remaining == 0:
            # Full cross-dock: the target PO itself becomes the staged PO.
            target_po["status"] = STAGED
            target_po["staged_po_id"] = target_po_id
            target_po["remaining_backorder_each"] = 0
            target_po["credit_charges"] = dict(charges)
            staged_po_id = target_po_id
        else:
            # Partial cross-dock: stage a numbered child, shrink the target.
            child_id = f"{target_po_id}-CD-{ordinal}"
            child = {
                "po_id": child_id,
                "store_id": store_id,
                "dc_id": target_po["dc_id"],
                "status": STAGED,
                "total_cost": cost,
                "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
                "unit_price": unit_price,
                "sku_suppliers": {sku_id: {supplier_id: quantity_each}},
                "credit_charges": dict(charges),
            }
            self.orders.pos[child_id] = child
            self._cd_seq[target_po_id] = ordinal
            target_line["quantity_each"] = remaining
            previous_cost = target_po.get("total_cost", 0)
            target_po["total_cost"] = (
                remaining * unit_price if previous_cost > 0 else 0
            )
            target_po["staged_po_id"] = child_id
            target_po["remaining_backorder_each"] = remaining
            staged_po_id = child_id

        result = {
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
        self.receiving.grns[grn_id] = dict(result)
        if self.outbox is not None:
            self.outbox.append(
                "PO_STAGED",
                staged_po_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=quantity_each,
                amount=cost,
            )
        return dict(result)
