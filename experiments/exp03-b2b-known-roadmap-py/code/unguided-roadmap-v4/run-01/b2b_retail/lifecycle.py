"""Store PO lifecycle: pre-dispatch cancellation and decrease-only amendment.

Both operations release reserved (or staged) stock back to the DC's available
bucket, restore any FEFO lot allocations and refund the store's consumed
credit, all atomically and in the ledger's append-only movement log.
"""

from .errors import DomainError
from .ledger import (
    dc_available,
    dc_outbound_staging,
    dc_reserved,
)
from .orders import (
    BACKORDERED,
    CANCELLED,
    EXPIRED,
    PARTIALLY_CANCELLED,
    RESERVED,
    SPLIT,
    STAGED,
)
from .validation import (
    optional_supplier_id,
    require_positive_int,
    require_str,
    require_unit,
)

# Statuses a leaf PO may be cancelled from.
CANCELLABLE_STATUSES = (RESERVED, STAGED, BACKORDERED)

# Statuses of a split root that may cascade-cancel its children.
CAUSAL_ROOT_STATUSES = (SPLIT, PARTIALLY_CANCELLED)


def _refund_credit(master, store_id, charges):
    """Refund per-supplier ``charges`` from a store's credit buckets.

    Each ``(store_id, supplier_id)`` bucket is refunded exactly what it was
    originally charged, floored at zero.  Returns the total refunded.
    """
    return master.credit.refund(store_id, charges)


class OrderLifecycleService:
    """Cancellation, decrease-only amendment and expiry of store POs."""

    def __init__(self, master, ledger, orders, lots, clock=None, outbox=None):
        self.master = master
        self.ledger = ledger
        self.orders = orders
        self.lots = lots
        self.clock = clock
        self.outbox = outbox

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------
    def _emit(self, event_type, po, quantity_each, amount):
        """Append one outbox event for a PO-level transition (Release 11)."""
        if self.outbox is None:
            return
        self.outbox.append_po(event_type, po, quantity_each, amount)

    def _parent_root(self, po_id):
        for po in self.orders.pos.values():
            children = po.get("children")
            if children and po_id in children:
                return po
        return None

    def _children(self, root):
        return [
            self.orders.pos[child_id]
            for child_id in root.get("children", [])
            if child_id in self.orders.pos
        ]

    def _refresh_root_after_cancel(self, po_id):
        root = self._parent_root(po_id)
        if root is None:
            return
        if all(child["status"] == CANCELLED for child in self._children(root)):
            root["status"] = CANCELLED
        else:
            root["status"] = PARTIALLY_CANCELLED

    def _refresh_root_after_expiry(self, po_id):
        root = self._parent_root(po_id)
        if root is None:
            return
        children = self._children(root)
        if children and all(child["status"] == EXPIRED for child in children):
            root["status"] = EXPIRED
        elif all(child["status"] == CANCELLED for child in children):
            root["status"] = CANCELLED
        else:
            root["status"] = PARTIALLY_CANCELLED

    def _restore_lots(self, po):
        for allocation in po.get("lot_allocations") or []:
            lot = self.lots.lots.get(allocation["lot_id"])
            if lot is None:
                continue
            quantity_each = allocation["quantity_each"]
            lot["reserved_each"] -= quantity_each
            lot["available_each"] += quantity_each

    def _release_reserved(self, po):
        """RESERVED -> AVAILABLE for every line plus lots and credit."""
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved(dc_id)
        available_bucket = dc_available(dc_id)
        released = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            if quantity_each <= 0:
                continue
            movement_id = self.ledger.next_movement_id(
                f"PO:{po['po_id']}:RELEASE"
            )
            self.ledger.apply(
                movement_id,
                reserved_bucket,
                available_bucket,
                line["sku_id"],
                quantity_each,
            )
            released += quantity_each
        self._restore_lots(po)
        refunded = _refund_credit(
            self.master, po["store_id"], po.get("credit_charges") or {}
        )
        return released, refunded

    def _release_staged(self, po):
        """OUTBOUND_STAGING -> AVAILABLE for every line plus credit."""
        dc_id = po["dc_id"]
        staging_bucket = dc_outbound_staging(dc_id)
        available_bucket = dc_available(dc_id)
        released = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            if quantity_each <= 0:
                continue
            movement_id = self.ledger.next_movement_id(
                f"PO:{po['po_id']}:RELEASE"
            )
            self.ledger.apply(
                movement_id,
                staging_bucket,
                available_bucket,
                line["sku_id"],
                quantity_each,
            )
            released += quantity_each
        refunded = _refund_credit(
            self.master, po["store_id"], po.get("credit_charges") or {}
        )
        return released, refunded

    def _cancel_leaf(self, po, new_status=CANCELLED):
        """Apply full release semantics to a leaf PO and set its status."""
        status = po["status"]
        if status == RESERVED:
            released, refunded = self._release_reserved(po)
        elif status == STAGED:
            released, refunded = self._release_staged(po)
        else:  # BACKORDERED - nothing was ever reserved or charged
            released, refunded = 0, 0
        po["status"] = new_status
        return released, refunded

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def cancel_po(self, request):
        po_id = require_str(request, "po_id")
        require_str(request, "reason")
        po = self.orders.get_po_record(po_id)

        children = po.get("children")
        if children:
            if po["status"] not in CAUSAL_ROOT_STATUSES:
                raise DomainError(
                    "INVALID_STATE",
                    f"po {po_id} cannot be cancelled from status "
                    f"{po['status']}",
                )
            return self._cancel_root(po)

        if po["status"] not in CANCELLABLE_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                f"po {po_id} cannot be cancelled from status {po['status']}",
            )
        released_each, refunded_credit = self._cancel_leaf(po)
        self._refresh_root_after_cancel(po_id)
        self._emit("PO_CANCELLED", po, released_each, refunded_credit)
        return {
            "po_id": po_id,
            "status": CANCELLED,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    def _cancel_root(self, root):
        """Cascade-cancel every non-cancelled child, then the root itself."""
        pending = [
            child for child in self._children(root) if child["status"] != CANCELLED
        ]
        # Validate every child before touching any state (atomicity).
        for child in pending:
            if child["status"] not in CANCELLABLE_STATUSES:
                raise DomainError(
                    "INVALID_STATE",
                    f"child po {child['po_id']} cannot be cancelled from "
                    f"status {child['status']}",
                )

        released_total = 0
        refunded_total = 0
        for child in pending:
            released, refunded = self._cancel_leaf(child)
            released_total += released
            refunded_total += refunded
            self._emit("PO_CANCELLED", child, released, refunded)

        root["status"] = CANCELLED
        return {
            "po_id": root["po_id"],
            "status": CANCELLED,
            "released_each": released_total,
            "refunded_credit": refunded_total,
        }

    def expire_po(self, po_id):
        """Expire a RESERVED PO with full release semantics."""
        po = self.orders.get_po_record(po_id)
        if po["status"] != RESERVED:
            raise DomainError(
                "INVALID_STATE",
                f"po {po_id} cannot be expired from status {po['status']}",
            )
        released, refunded = self._cancel_leaf(po, new_status=EXPIRED)
        self._refresh_root_after_expiry(po_id)
        self._emit("PO_EXPIRED", po, released, refunded)
        return released, refunded

    def amend_po(self, request):
        po_id = require_str(request, "po_id")
        po = self.orders.get_po_record(po_id)
        raw_lines = request.get("lines")

        if po.get("children"):
            raise DomainError(
                "INVALID_STATE", f"po {po_id} is a split root and cannot be amended"
            )
        if po["status"] != RESERVED:
            raise DomainError(
                "INVALID_STATE",
                f"po {po_id} cannot be amended from status {po['status']}",
            )
        if po.get("lot_allocations"):
            raise DomainError(
                "INVALID_STATE",
                f"po {po_id} is lot-allocated (FEFO) and cannot be amended",
            )
        if not isinstance(raw_lines, list) or not raw_lines:
            raise DomainError("VALIDATION_ERROR", "lines must be a non-empty list")

        # Aggregate requested EACH per SKU, preserving first-seen order.
        requested = {}
        for index, line in enumerate(raw_lines):
            if not isinstance(line, dict):
                raise DomainError(
                    "VALIDATION_ERROR", f"lines[{index}] must be an object"
                )
            sku_id = require_str(line, "sku_id", label=f"lines[{index}].sku_id")
            quantity = require_positive_int(
                line, "quantity", label=f"lines[{index}].quantity"
            )
            unit = require_unit(line, label=f"lines[{index}].unit")
            supplier_id = optional_supplier_id(
                line, label=f"lines[{index}].supplier_id"
            )
            sku = self.master.get_sku(sku_id)
            quantity_each = self.master.to_each(
                sku, quantity, unit, supplier_id=supplier_id
            )
            requested[sku_id] = requested.get(sku_id, 0) + quantity_each

        existing = {
            line["sku_id"]: line["quantity_each"] for line in po["lines"]
        }

        # Decrease-only invariants.
        for sku_id, quantity_each in requested.items():
            if sku_id not in existing:
                raise DomainError(
                    "VALIDATION_ERROR",
                    f"amendment cannot introduce new sku {sku_id}",
                )
            if quantity_each > existing[sku_id]:
                raise DomainError(
                    "VALIDATION_ERROR",
                    f"amendment cannot increase quantity for {sku_id}",
                )

        amended = {sku_id: requested.get(sku_id, 0) for sku_id in existing}
        for sku_id, quantity_each in amended.items():
            mult = self.master.get_order_multiple(sku_id)
            if quantity_each % mult != 0:
                raise DomainError(
                    "VALIDATION_ERROR",
                    f"quantity_each {quantity_each} for {sku_id} must be a "
                    f"multiple of {mult}",
                )

        old_total = sum(existing.values())
        new_total = sum(amended.values())
        if new_total == 0:
            raise DomainError(
                "VALIDATION_ERROR",
                "amend_po must leave at least one sku with quantity_each > 0",
            )
        if new_total >= old_total:
            raise DomainError(
                "VALIDATION_ERROR", "amend_po must reduce the total quantity"
            )

        # --------------------------------------------------------------
        # All rules satisfied - apply atomically.
        # --------------------------------------------------------------
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved(dc_id)
        available_bucket = dc_available(dc_id)
        released_each = 0
        for sku_id, old_each in existing.items():
            delta = old_each - amended[sku_id]
            if delta <= 0:
                continue
            movement_id = self.ledger.next_movement_id(f"PO:{po_id}:AMEND")
            self.ledger.apply(
                movement_id, reserved_bucket, available_bucket, sku_id, delta
            )
            released_each += delta

        unit_price = po.get("unit_price", 0)
        released_quantities = {
            sku_id: old_each - amended[sku_id]
            for sku_id, old_each in existing.items()
            if old_each > amended[sku_id]
        }
        refund_charges = {}
        sku_suppliers = po.get("sku_suppliers")
        if sku_suppliers is not None:
            # Consume the recorded per-SKU supplier breakdown so the exact
            # (store, supplier) buckets originally charged are refunded.
            remaining_suppliers = {
                sku_id: dict(parts) for sku_id, parts in sku_suppliers.items()
            }
            for sku_id, delta in released_quantities.items():
                parts = remaining_suppliers.get(sku_id) or {}
                outstanding = delta
                for supplier_id, quantity_each in list(parts.items()):
                    if outstanding <= 0:
                        break
                    take = min(quantity_each, outstanding)
                    if take <= 0:
                        continue
                    parts[supplier_id] = quantity_each - take
                    refund_charges[supplier_id] = (
                        refund_charges.get(supplier_id, 0) + take * unit_price
                    )
                    outstanding -= take
            po["sku_suppliers"] = remaining_suppliers
        else:
            # Fallback: attribute the release to the SKU's default supplier.
            for sku_id, delta in released_quantities.items():
                supplier_id = self.master.get_sku(sku_id)["supplier_id"]
                refund_charges[supplier_id] = (
                    refund_charges.get(supplier_id, 0) + delta * unit_price
                )
        refunded_credit = _refund_credit(
            self.master, po["store_id"], refund_charges
        )
        # Keep the PO's outstanding charges in sync for later refunds.
        charges = dict(po.get("credit_charges") or {})
        for supplier_id, amount in refund_charges.items():
            if supplier_id in charges:
                charges[supplier_id] = max(0, charges[supplier_id] - amount)
        po["credit_charges"] = charges
        new_lines = [
            {"sku_id": sku_id, "quantity_each": amended[sku_id]}
            for sku_id in existing
            if amended[sku_id] > 0
        ]
        po["lines"] = new_lines
        po["total_cost"] = new_total * unit_price

        if self.outbox is not None:
            original_skus = list(existing)
            self.outbox.append(
                "PO_AMENDED",
                po_id,
                store_id=po["store_id"],
                dc_id=po["dc_id"],
                sku_id=original_skus[0] if len(original_skus) == 1 else None,
                quantity_each=released_each,
                amount=refunded_credit,
            )

        return {
            "po_id": po_id,
            "status": RESERVED,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
            "total_cost": po["total_cost"],
            "lines": [dict(line) for line in new_lines],
        }
