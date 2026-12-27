"""Purchase Order lifecycle: cancellation, amendments and clock-driven expiry.

All release paths share the same semantics: reserved / staged stock moves back
to ``AVAILABLE``, FEFO lot allocations are restored, and store credit is
refunded (floored at ``0``).  Split-root cascades are validated up-front so a
rejected cancellation leaves the system completely untouched.
"""

from .constants import (
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .errors import (
    ApiError,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    VALIDATION_ERROR,
)
from .outbox import PO_AMENDED, PO_CANCELLED, PO_EXPIRED, po_event
from .validation import require_iso_date, require_non_empty_str


#: Leaf statuses that may be cancelled (pre-dispatch only).
CANCELLABLE_LEAF_STATUSES = ("RESERVED", "STAGED", "BACKORDERED")
#: Root statuses that cascade-cancel their children.
SPLIT_ROOT_STATUSES = ("SPLIT", "PARTIALLY_CANCELLED")


class PoLifecycleEngine:
    """Cancellation, decrease-only amendment and clock expiry (per system)."""

    def __init__(
        self, master, ledger, replenishment, lot_registry, allocation, clock, credit, outbox
    ):
        self._master = master
        self._ledger = ledger
        self._replenishment = replenishment
        self._lots = lot_registry
        self._allocation = allocation
        self._clock = clock
        self._credit = credit
        self._outbox = outbox

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _line_totals(po):
        totals = {}
        for line in po.get("lines", []):
            sku_id = line.get("sku_id")
            quantity_each = line.get("quantity_each", 0)
            totals[sku_id] = totals.get(sku_id, 0) + quantity_each
        return totals

    def _find_parent_root(self, po_id):
        for po in self._replenishment.all_pos():
            children = po.get("children")
            if children and po_id in children:
                return po
        return None

    def _ensure_lines_available(self, po, from_bucket):
        dc_id = po["dc_id"]
        for sku_id, quantity_each in self._line_totals(po).items():
            have = self._ledger.balance(from_bucket, sku_id)
            if have < quantity_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient stock in {} for sku {} on po {} (have {}, need {})".format(
                        from_bucket, sku_id, po.get("po_id"), have, quantity_each
                    ),
                )

    def _move_lines(self, po, from_bucket, to_bucket, movement_prefix):
        released = 0
        for line in po.get("lines", []):
            quantity_each = line.get("quantity_each", 0)
            if quantity_each <= 0:
                continue
            movement_id = self._ledger.unique_movement_id(
                "{}:{}".format(movement_prefix, line["sku_id"])
            )
            self._ledger.record(
                movement_id, from_bucket, to_bucket, line["sku_id"], quantity_each
            )
            released += quantity_each
        return released

    def _restore_lots(self, po):
        for row in self._replenishment.lot_allocations_for(po.get("po_id")):
            lot = self._lots.get(row.get("lot_id"))
            if lot is None:
                continue
            quantity_each = row.get("quantity_each", 0)
            if quantity_each <= 0:
                continue
            lot["available_each"] += quantity_each
            restored = lot.get("reserved_each", 0) - quantity_each
            lot["reserved_each"] = restored if restored > 0 else 0

    def _refund_credit(self, po):
        """Reverse the exact ``(store_id, supplier_id)`` buckets a PO charged."""
        charged = self._replenishment.po_charge(po.get("po_id"))
        if not charged:
            return 0
        return self._credit.refund_costs(po["store_id"], charged)

    def _release_reserved_po(self, po, new_status, movement_prefix):
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)
        self._ensure_lines_available(po, reserved_bucket)
        released = self._move_lines(
            po, reserved_bucket, available_bucket, movement_prefix
        )
        self._restore_lots(po)
        refunded = self._refund_credit(po)
        po["status"] = new_status
        return released, refunded

    def _release_staged_po(self, po, new_status, movement_prefix):
        dc_id = po["dc_id"]
        staging_bucket = dc_outbound_staging_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)
        self._ensure_lines_available(po, staging_bucket)
        released = self._move_lines(
            po, staging_bucket, available_bucket, movement_prefix
        )
        self._restore_lots(po)
        refunded = self._refund_credit(po)
        po["status"] = new_status
        return released, refunded

    def _precheck_leaf_cancel(self, po):
        status = po.get("status")
        if status == "RESERVED":
            self._ensure_lines_available(po, dc_reserved_bucket(po["dc_id"]))
        elif status == "STAGED":
            self._ensure_lines_available(po, dc_outbound_staging_bucket(po["dc_id"]))
        elif status == "BACKORDERED":
            return
        else:
            raise ApiError(
                INVALID_STATE,
                "po {} cannot be cancelled in status {}".format(
                    po.get("po_id"), status
                ),
            )

    def _commit_leaf_cancel(self, po):
        po_id = po["po_id"]
        status = po.get("status")
        if status == "RESERVED":
            return self._release_reserved_po(
                po, "CANCELLED", "CANCEL:{}".format(po_id)
            )
        if status == "STAGED":
            return self._release_staged_po(
                po, "CANCELLED", "CANCEL:{}".format(po_id)
            )
        if status == "BACKORDERED":
            po["status"] = "CANCELLED"
            return 0, 0
        raise ApiError(
            INVALID_STATE,
            "po {} cannot be cancelled in status {}".format(po_id, status),
        )

    def _update_root_after_child_cancel(self, po_id):
        root = self._find_parent_root(po_id)
        if root is None or root.get("status") not in SPLIT_ROOT_STATUSES:
            return
        children = [
            self._replenishment.require_po(child_id)
            for child_id in root.get("children", [])
        ]
        statuses = [child.get("status") for child in children]
        if statuses and all(status == "CANCELLED" for status in statuses):
            root["status"] = "CANCELLED"
        else:
            root["status"] = "PARTIALLY_CANCELLED"

    def _update_root_after_child_expire(self, po_id):
        root = self._find_parent_root(po_id)
        if root is None or root.get("status") not in SPLIT_ROOT_STATUSES:
            return
        children = [
            self._replenishment.require_po(child_id)
            for child_id in root.get("children", [])
        ]
        statuses = [child.get("status") for child in children]
        if statuses and all(status == "EXPIRED" for status in statuses):
            root["status"] = "EXPIRED"
        elif statuses and all(status == "CANCELLED" for status in statuses):
            root["status"] = "CANCELLED"
        else:
            root["status"] = "PARTIALLY_CANCELLED"

    # ------------------------------------------------------------ cancel_po
    def cancel_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        require_non_empty_str(request, "reason")
        po = self._replenishment.require_po(po_id)
        status = po.get("status")

        if status in SPLIT_ROOT_STATUSES:
            child_ids = list(po.get("children", []))
            to_cancel = []
            for child_id in child_ids:
                child = self._replenishment.require_po(child_id)
                if child.get("status") == "CANCELLED":
                    continue
                if child.get("status") not in CANCELLABLE_LEAF_STATUSES:
                    raise ApiError(
                        INVALID_STATE,
                        "child po {} cannot be cancelled in status {}".format(
                            child_id, child.get("status")
                        ),
                    )
                to_cancel.append(child)
            # --- validate every child before touching any state
            for child in to_cancel:
                self._precheck_leaf_cancel(child)
            released = 0
            refunded = 0
            for child in to_cancel:
                child_released, child_refunded = self._commit_leaf_cancel(child)
                po_event(
                    self._outbox,
                    PO_CANCELLED,
                    child,
                    child_released,
                    child_refunded,
                )
                released += child_released
                refunded += child_refunded
            po["status"] = "CANCELLED"
            return {
                "po_id": po_id,
                "status": "CANCELLED",
                "released_each": released,
                "refunded_credit": refunded,
            }

        if status not in CANCELLABLE_LEAF_STATUSES:
            raise ApiError(
                INVALID_STATE,
                "po {} cannot be cancelled in status {}".format(po_id, status),
            )
        self._precheck_leaf_cancel(po)
        released, refunded = self._commit_leaf_cancel(po)
        po_event(self._outbox, PO_CANCELLED, po, released, refunded)
        self._update_root_after_child_cancel(po_id)
        return {
            "po_id": po_id,
            "status": "CANCELLED",
            "released_each": released,
            "refunded_credit": refunded,
        }

    # ------------------------------------------------------------- amend_po
    def amend_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        po = self._replenishment.require_po(po_id)
        if po.get("status") != "RESERVED":
            raise ApiError(
                INVALID_STATE,
                "po {} cannot be amended in status {}".format(
                    po_id, po.get("status")
                ),
            )
        if po.get("children"):
            raise ApiError(
                INVALID_STATE, "split po {} cannot be amended".format(po_id)
            )
        if self._replenishment.lot_allocations_for(po_id):
            raise ApiError(
                INVALID_STATE,
                "FEFO lot-allocated po {} cannot be amended".format(po_id),
            )

        amended = self._replenishment.parse_lines(request.get("lines"))

        old_lines = po.get("lines", [])
        sku_order = [line["sku_id"] for line in old_lines]
        old_by_sku = {line["sku_id"]: line["quantity_each"] for line in old_lines}

        for sku_id, quantity_each in amended.items():
            if sku_id not in old_by_sku:
                raise ApiError(
                    VALIDATION_ERROR,
                    "amendment cannot introduce new sku {}".format(sku_id),
                )
            if quantity_each > old_by_sku[sku_id]:
                raise ApiError(
                    VALIDATION_ERROR,
                    "amendment cannot increase quantity for sku {}".format(sku_id),
                )

        new_by_sku = {}
        for sku_id in sku_order:
            new_quantity = amended.get(sku_id, 0)
            if new_quantity > 0:
                multiple = self._master.order_multiple_each(sku_id)
                if new_quantity % multiple != 0:
                    raise ApiError(
                        VALIDATION_ERROR,
                        "amended quantity {} for sku {} must be a multiple of "
                        "order_multiple_each {}".format(
                            new_quantity, sku_id, multiple
                        ),
                    )
            new_by_sku[sku_id] = new_quantity

        old_total = sum(old_by_sku[sku_id] for sku_id in sku_order)
        new_total = sum(new_by_sku[sku_id] for sku_id in sku_order)
        if new_total <= 0:
            raise ApiError(
                VALIDATION_ERROR,
                "amendment must leave at least one sku with quantity > 0",
            )
        if new_total >= old_total:
            raise ApiError(
                VALIDATION_ERROR,
                "amendment must reduce total quantity",
            )

        deltas = {
            sku_id: old_by_sku[sku_id] - new_by_sku[sku_id]
            for sku_id in sku_order
            if new_by_sku[sku_id] < old_by_sku[sku_id]
        }
        released_each = sum(deltas.values())

        unit_price = self._replenishment.unit_price_for(po_id)
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        # --- pre-validate reserved availability for every decreased SKU
        for sku_id, delta_each in deltas.items():
            have = self._ledger.balance(reserved_bucket, sku_id)
            if have < delta_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient reserved stock for sku {} on po {} "
                    "(have {}, need {})".format(sku_id, po_id, have, delta_each),
                )

        store_id = po["store_id"]
        # --- per-supplier refund plan: released units come off the suppliers
        # recorded for the PO's lines, in the order they were recorded.
        recorded = self._replenishment.po_line_suppliers(po_id)
        refund_costs = {}
        remaining_suppliers = {}
        for sku_id in sku_order:
            entries = recorded.get(sku_id)
            if not entries:
                entries = [
                    (
                        self._master.require_sku(sku_id)["supplier_id"],
                        old_by_sku[sku_id],
                    )
                ]
            delta_each = deltas.get(sku_id, 0)
            taken, _unallocated = self._replenishment.allocate_across_suppliers(
                entries, delta_each
            )
            for supplier_id, quantity_each in taken:
                refund_costs[supplier_id] = (
                    refund_costs.get(supplier_id, 0) + quantity_each * unit_price
                )
            left = self._replenishment.subtract_suppliers(entries, taken)
            if new_by_sku[sku_id] > 0 and left:
                remaining_suppliers[sku_id] = left

        # --- commit ledger moves, credit refund and PO line updates
        for sku_id in sku_order:
            delta_each = deltas.get(sku_id, 0)
            if delta_each <= 0:
                continue
            movement_id = self._ledger.unique_movement_id(
                "AMEND:{}:{}".format(po_id, sku_id)
            )
            self._ledger.record(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                delta_each,
            )
        refunded = self._credit.refund_costs(store_id, refund_costs)

        new_lines = [
            {"sku_id": sku_id, "quantity_each": new_by_sku[sku_id]}
            for sku_id in sku_order
            if new_by_sku[sku_id] > 0
        ]
        po["lines"] = new_lines
        po["total_cost"] = new_total * unit_price
        self._replenishment.record_po_charge(
            po_id,
            self._replenishment.supplier_costs(remaining_suppliers, unit_price),
            remaining_suppliers,
        )
        po_event(self._outbox, PO_AMENDED, po, released_each, refunded)
        return {
            "po_id": po_id,
            "status": "RESERVED",
            "released_each": released_each,
            "refunded_credit": refunded,
            "total_cost": po["total_cost"],
            "lines": [dict(row) for row in new_lines],
        }

    # --------------------------------------------------------- advance_clock
    def _precheck_expiries(self, entries):
        required = {}
        for _expires_at, _item_id, kind, obj in entries:
            bucket = dc_reserved_bucket(obj["dc_id"])
            if kind == "po":
                for sku_id, quantity_each in self._line_totals(obj).items():
                    required[(bucket, sku_id)] = (
                        required.get((bucket, sku_id), 0) + quantity_each
                    )
            else:
                total = sum(
                    row.get("allocated_each", 0)
                    for row in obj.get("allocations", [])
                )
                if total > 0:
                    key = (bucket, obj["sku_id"])
                    required[key] = required.get(key, 0) + total
        for (bucket, sku_id), quantity_each in required.items():
            have = self._ledger.balance(bucket, sku_id)
            if have < quantity_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient reserved stock in {} for sku {} to expire "
                    "(have {}, need {})".format(
                        bucket, sku_id, have, quantity_each
                    ),
                )

    def advance_clock(self, request):
        if not self._clock.is_set():
            raise ApiError(
                INVALID_STATE,
                "business clock is not set; call set_clock first",
            )
        to = require_iso_date(request, "to")
        current = self._clock.now()
        if to < current:
            raise ApiError(
                VALIDATION_ERROR,
                "business clock cannot move backwards: {} < {}".format(to, current),
            )

        entries = []
        for po in self._replenishment.all_pos():
            if po.get("status") != "RESERVED":
                continue
            expires_at = self._replenishment.po_expires_at(po["po_id"])
            if expires_at is None or expires_at > to:
                continue
            entries.append((expires_at, po["po_id"], "po", po))
        for record in self._allocation.all_records():
            if record.get("status") != "ACTIVE":
                continue
            expires_at = record.get("expires_at")
            if expires_at is None or expires_at > to:
                continue
            entries.append(
                (expires_at, record["allocation_id"], "allocation", record)
            )
        entries.sort(key=lambda item: (item[0], item[1], item[2]))

        self._precheck_expiries(entries)
        self._clock.set_date(to)

        expired_ids = []
        released = 0
        refunded = 0
        for _expires_at, item_id, kind, obj in entries:
            if kind == "po":
                po_released, po_refunded = self._release_reserved_po(
                    obj, "EXPIRED", "EXPIRE:{}".format(obj["po_id"])
                )
                po_event(self._outbox, PO_EXPIRED, obj, po_released, po_refunded)
                self._update_root_after_child_expire(obj["po_id"])
                released += po_released
                refunded += po_refunded
            else:
                released += self._allocation.release_record(obj, "EXPIRED")
            expired_ids.append(item_id)
        return {
            "now": to,
            "expired_ids": expired_ids,
            "released_each": released,
            "refunded_credit": refunded,
        }
