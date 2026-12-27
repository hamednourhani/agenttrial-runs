"""PO cancellation, decrease-only amendment, clock control and reservation TTL.

Every path that gives reserved stock back to a DC — cancellation, amendment,
allocation release and TTL expiry — funnels through the single release
semantics implemented here, so ledger balances, FEFO lot counters and store
credit always move together.
"""

from .constants import (
    CANCELLABLE_PO_STATUSES,
    PO_STATUS_CANCELLED,
    PO_STATUS_EXPIRED,
    PO_STATUS_PARTIALLY_CANCELLED,
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    SPLIT_ROOT_STATUSES,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .ledger import move_lines
from .outbox import (
    EVENT_PO_AMENDED,
    EVENT_PO_CANCELLED,
    EVENT_PO_EXPIRED,
    details_sku_id,
    emit_po_event,
    po_sku_id,
)
from .purchasing import (
    ledger_entries,
    po_line_detail,
    po_line_entries,
    po_lines,
    sku_totals,
    supplier_charges,
)
from .validation import (
    DomainError,
    require_field,
    require_iso_date_field,
    require_str_field,
)

# Leaf PO statuses whose stock can still be handed back, mapped to the bucket
# that holds it.  A status absent from this map holds no reserved stock.
_RELEASE_SOURCE_BUCKETS = {
    PO_STATUS_RESERVED: dc_reserved_bucket,
    PO_STATUS_STAGED: dc_outbound_staging_bucket,
}


def _line_key(detail):
    """Identity of one supplier-aware PO line: its sku and sourcing supplier."""
    return (detail["sku_id"], detail["supplier_id"])


def _unique_key(keys):
    """The single stored line key for a SKU, or ``None`` when absent/ambiguous."""
    return keys[0] if keys and len(keys) == 1 else None


def refresh_root_status(root, replenishment):
    """Re-derive a split root's status from its children, when it still tracks them."""
    if root["status"] not in SPLIT_ROOT_STATUSES:
        return
    statuses = [child["status"] for child in replenishment.child_pos(root)]
    if statuses and all(status == PO_STATUS_EXPIRED for status in statuses):
        root["status"] = PO_STATUS_EXPIRED
    elif statuses and all(status == PO_STATUS_CANCELLED for status in statuses):
        root["status"] = PO_STATUS_CANCELLED
    else:
        root["status"] = PO_STATUS_PARTIALLY_CANCELLED


class ReservationReleaser:
    """Single implementation of "give a PO's reservation back" semantics."""

    def __init__(self, ledger, replenishment, lot_allocations):
        self._ledger = ledger
        self._replenishment = replenishment
        self._lot_allocations = lot_allocations

    def release_po(self, po, target_status):
        """Release ``po``'s stock and credit, set ``target_status``.

        Returns ``(released_each, refunded_credit)``.  Statuses that hold no
        reserved stock (e.g. ``BACKORDERED``) skip the ledger and credit legs
        entirely.
        """
        released_each = 0
        refunded_credit = 0
        source_bucket_for_dc = _RELEASE_SOURCE_BUCKETS.get(po["status"])
        if source_bucket_for_dc is not None:
            dc_id = po["dc_id"]
            released_each = move_lines(
                self._ledger,
                f"PO:{po['po_id']}:RELEASE",
                source_bucket_for_dc(dc_id),
                dc_available_bucket(dc_id),
                po_line_entries(po),
            )
            self._lot_allocations.release(po["po_id"])
            refunded_credit = self._replenishment.refund_po_credit(po)
        po["status"] = target_status
        return released_each, refunded_credit


class PoLifecycleService:
    """Pre-dispatch PO cancellation and decrease-only amendment."""

    def __init__(
        self, master_data, ledger, replenishment, releaser, lot_allocations, outbox
    ):
        self._master = master_data
        self._ledger = ledger
        self._replenishment = replenishment
        self._releaser = releaser
        self._lot_allocations = lot_allocations
        self._outbox = outbox

    # ------------------------------------------------------------------
    # Cancellation
    # ------------------------------------------------------------------
    def cancel_po(self, request):
        po_id = require_str_field(request, "po_id")
        require_str_field(request, "reason")
        po = self._replenishment.require_po(po_id)
        self._require_cancellable(po, po_id)

        if po["status"] in SPLIT_ROOT_STATUSES:
            released_each, refunded_credit = self._cancel_split_root(po)
        else:
            released_each, refunded_credit = self._cancel_leaf(po)
        return {
            "po_id": po_id,
            "status": PO_STATUS_CANCELLED,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    def _cancel_leaf(self, po):
        """Cancel one leaf PO and re-derive its split root, if any."""
        released_each, refunded_credit = self._releaser.release_po(
            po, PO_STATUS_CANCELLED
        )
        emit_po_event(
            self._outbox,
            EVENT_PO_CANCELLED,
            po,
            po_sku_id(po),
            released_each,
            refunded_credit,
        )
        root = self._replenishment.child_root(po["po_id"])
        if root is not None:
            refresh_root_status(root, self._replenishment)
        return released_each, refunded_credit

    def _cancel_split_root(self, root):
        """Cascade-cancel every child atomically, then cancel the root."""
        children = self._replenishment.child_pos(root)
        pending = [
            child
            for child in children
            if child["status"] != PO_STATUS_CANCELLED
        ]
        for child in pending:
            self._require_cancellable(child, child["po_id"])

        released_each = 0
        refunded_credit = 0
        for child in pending:
            released, refunded = self._releaser.release_po(
                child, PO_STATUS_CANCELLED
            )
            emit_po_event(
                self._outbox,
                EVENT_PO_CANCELLED,
                child,
                po_sku_id(child),
                released,
                refunded,
            )
            released_each += released
            refunded_credit += refunded
        root["status"] = PO_STATUS_CANCELLED
        return released_each, refunded_credit

    def _require_cancellable(self, po, po_id):
        if po["status"] not in CANCELLABLE_PO_STATUSES:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{po_id}' in status '{po['status']}' cannot be cancelled",
            )

    # ------------------------------------------------------------------
    # Decrease-only amendment
    # ------------------------------------------------------------------
    def amend_po(self, request):
        po_id = require_str_field(request, "po_id")
        raw_lines = require_field(request, "lines")
        po = self._replenishment.require_po(po_id)
        self._require_amendable(po, po_id)

        amended = {
            _line_key(detail): detail["quantity_each"]
            for detail in self._replenishment.aggregate_lines(raw_lines)
        }
        current = self._replenishment.line_details(po_id)
        existing = {_line_key(detail): detail["quantity_each"] for detail in current}
        keys_by_sku = {}
        for key in existing:
            keys_by_sku.setdefault(key[0], []).append(key)

        resolved = {}
        for key, quantity_each in amended.items():
            target = key if key in existing else _unique_key(keys_by_sku.get(key[0]))
            if target is None:
                raise DomainError(
                    "SKU_NOT_ON_PO",
                    f"sku '{key[0]}' from supplier '{key[1]}' is not on "
                    f"PO '{po_id}'",
                )
            if quantity_each > existing[target]:
                raise DomainError(
                    "AMEND_INCREASE_NOT_ALLOWED",
                    f"sku '{key[0]}' cannot increase from {existing[target]} "
                    f"to {quantity_each}",
                )
            resolved[target] = quantity_each

        resulting = [
            po_line_detail(
                detail["sku_id"],
                detail["supplier_id"],
                resolved.get(_line_key(detail), 0),
            )
            for detail in current
        ]
        kept = [detail for detail in resulting if detail["quantity_each"] > 0]
        for sku_id, quantity_each in sku_totals(kept):
            self._master.require_order_multiple(sku_id, quantity_each)
        if not kept:
            raise DomainError(
                "INVALID_AMENDMENT",
                "an amendment must leave at least one sku with stock",
            )
        reductions = [
            po_line_detail(
                detail["sku_id"],
                detail["supplier_id"],
                existing[_line_key(detail)] - detail["quantity_each"],
            )
            for detail in resulting
            if existing[_line_key(detail)] > detail["quantity_each"]
        ]
        if not reductions:
            raise DomainError(
                "INVALID_AMENDMENT",
                f"amendment to PO '{po_id}' makes no net reduction",
            )

        dc_id = po["dc_id"]
        released_each = move_lines(
            self._ledger,
            f"PO:{po_id}:AMEND",
            dc_reserved_bucket(dc_id),
            dc_available_bucket(dc_id),
            ledger_entries(reductions),
        )
        unit_price = self._replenishment.unit_price(po_id)
        refunded_credit = self._replenishment.refund_po_credit(
            po, supplier_charges(reductions, unit_price)
        )
        self._replenishment.record_line_details(po_id, kept)
        lines = po_lines(kept)
        po["lines"] = lines
        po["total_cost"] = sum(line["quantity_each"] for line in lines) * unit_price
        emit_po_event(
            self._outbox,
            EVENT_PO_AMENDED,
            po,
            details_sku_id(reductions),
            released_each,
            refunded_credit,
        )
        return {
            "po_id": po_id,
            "status": PO_STATUS_RESERVED,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
            "total_cost": po["total_cost"],
            "lines": lines,
        }

    def _require_amendable(self, po, po_id):
        """Only a plain, non-FEFO reserved leaf PO may be amended."""
        if po["status"] != PO_STATUS_RESERVED:
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{po_id}' in status '{po['status']}' cannot be amended",
            )
        if self._lot_allocations.has(po_id):
            raise DomainError(
                "INVALID_STATUS_TRANSITION",
                f"PO '{po_id}' is lot-allocated and cannot be amended",
            )


class ClockService:
    """Business clock operations plus deterministic reservation expiry."""

    def __init__(self, clock, replenishment, releaser, allocation, outbox):
        self._clock = clock
        self._replenishment = replenishment
        self._releaser = releaser
        self._allocation = allocation
        self._outbox = outbox

    def set_clock(self, request):
        now = self._clock.set_forward(require_iso_date_field(request, "now"))
        return {"now": now}

    def get_clock(self, request):
        return {"now": self._clock.now()}

    def advance_clock(self, request):
        to = self._clock.advance_to(require_iso_date_field(request, "to"))
        expired_ids = []
        released_each = 0
        refunded_credit = 0
        for kind, item_id, item in self._due_items(to):
            if kind == "po":
                released, refunded = self._expire_po(item)
                released_each += released
                refunded_credit += refunded
            else:
                released_each += self._allocation.expire(item_id)
            expired_ids.append(item_id)
        return {
            "now": to,
            "expired_ids": expired_ids,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    def _expire_po(self, po):
        released_each, refunded_credit = self._releaser.release_po(
            po, PO_STATUS_EXPIRED
        )
        emit_po_event(
            self._outbox,
            EVENT_PO_EXPIRED,
            po,
            po_sku_id(po),
            released_each,
            refunded_credit,
        )
        root = self._replenishment.child_root(po["po_id"])
        if root is not None:
            refresh_root_status(root, self._replenishment)
        return released_each, refunded_credit

    def _due_items(self, as_of_date):
        """Expirable POs and allocations due on ``as_of_date``, in stable order."""
        due = []
        for po in self._replenishment.all_pos():
            expires_at = self._replenishment.po_expires_at(po["po_id"])
            if (
                po["status"] == PO_STATUS_RESERVED
                and expires_at is not None
                and expires_at <= as_of_date
            ):
                due.append((expires_at, po["po_id"], "po", po))
        for allocation in self._allocation.due_allocations(as_of_date):
            due.append(
                (
                    allocation["expires_at"],
                    allocation["allocation_id"],
                    "allocation",
                    allocation,
                )
            )
        due.sort(key=lambda entry: (entry[0], entry[1]))
        return [(kind, item_id, item) for _, item_id, kind, item in due]


__all__ = [
    "ClockService",
    "PoLifecycleService",
    "ReservationReleaser",
    "refresh_root_status",
]
