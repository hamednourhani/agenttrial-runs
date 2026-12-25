"""Pre-dispatch PO cancellation, clock-driven expiry and decrease-only amendment.

Cancellation releases reserved or outbound-staged stock back to the DC's
available bucket, restores FEFO lot allocations, refunds the `(store, supplier)`
credit buckets the PO charged and cascades through split roots. Expiry applies
the very same full release to a `RESERVED` PO whose `expires_at` has passed and
parks it `EXPIRED`. Amendment is decrease-only and applies to a plain `RESERVED`
leaf PO.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from b2b_retail.credit import CreditBook, CreditCharge
from b2b_retail.errors import (
    fefo_allocated,
    insufficient_stock,
    invalid_request,
    invalid_state,
)
from b2b_retail.ledger import (
    AMENDMENT_MOVEMENT_PREFIX,
    CANCELLATION_MOVEMENT_PREFIX,
    RESERVATION_EXPIRY_MOVEMENT_PREFIX,
    MovementStamp,
    StockLedger,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from b2b_retail.lots import LotBook
from b2b_retail.master_data import MasterData
from b2b_retail.order_rules import OrderRulesService, require_exact_multiple
from b2b_retail.outbox import (
    EVENT_PO_AMENDED,
    EVENT_PO_CANCELLED,
    EVENT_PO_EXPIRED,
    EventOutbox,
    single_sku_id,
)
from b2b_retail.replenishment import (
    PO_STATUS_BACKORDERED,
    PO_STATUS_CANCELLED,
    PO_STATUS_EXPIRED,
    PO_STATUS_PARTIALLY_CANCELLED,
    PO_STATUS_RESERVED,
    PO_STATUS_SPLIT,
    PO_STATUS_STAGED,
    PoLine,
    PurchaseOrder,
    PurchaseOrderBook,
    RequestedLine,
    aggregate_requested_lines,
    base_charges,
    charge_reductions,
    line_quantities,
    lines_original_cost,
    serialized_lines,
    supplier_charges,
    total_each,
)
from b2b_retail.vendor_packs import VendorPackService

# The statuses `cancel_po` may act on; every other status rejects untouched.
CANCELLABLE_STATUSES: tuple[str, ...] = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_BACKORDERED,
    PO_STATUS_SPLIT,
    PO_STATUS_PARTIALLY_CANCELLED,
)

# A leaf PO cancels by releasing its own stock (or none, when backordered).
CANCELLABLE_LEAF_STATUSES: tuple[str, ...] = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_BACKORDERED,
)

# A split root cancels by cascading into every non-cancelled child.
CASCADING_STATUSES: tuple[str, ...] = (
    PO_STATUS_SPLIT,
    PO_STATUS_PARTIALLY_CANCELLED,
)

AMENDABLE_STATUSES: tuple[str, ...] = (PO_STATUS_RESERVED,)

# Only a PO still holding reserved stock can expire.
EXPIRABLE_STATUSES: tuple[str, ...] = (PO_STATUS_RESERVED,)


@dataclass(frozen=True)
class CancelPoDraft:
    """A shape-validated `cancel_po` request, before any business rule."""

    po_id: str
    reason: str


@dataclass(frozen=True)
class AmendPoDraft:
    """A shape-validated `amend_po` request, before any business rule."""

    po_id: str
    lines: tuple[RequestedLine, ...]


@dataclass(frozen=True)
class CancellationResult:
    """The immutable outcome of one successful PO cancellation."""

    po_id: str
    status: str
    released_each: int
    refunded_credit: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "status": self.status,
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
        }


@dataclass(frozen=True)
class AmendmentResult:
    """The immutable outcome of one successful PO amendment."""

    po_id: str
    status: str
    released_each: int
    refunded_credit: int
    total_cost: int
    lines: tuple[PoLine, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "po_id": self.po_id,
            "status": self.status,
            "released_each": self.released_each,
            "refunded_credit": self.refunded_credit,
            "total_cost": self.total_cost,
            "lines": serialized_lines(self.lines),
        }


@dataclass(frozen=True)
class _ReleasePlan:
    """One leaf cancellation's stock, lot and credit effect, not yet applied."""

    order: PurchaseOrder
    source_bucket: str | None
    lines: tuple[tuple[str, int], ...]
    released_each: int
    refund_charges: tuple[CreditCharge, ...]


class PoChangeService:
    """Owns pre-dispatch cancellation and decrease-only amendment of store POs."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        lots: LotBook,
        vendor_packs: VendorPackService,
        order_rules: OrderRulesService,
        outbox: EventOutbox,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._lots = lots
        self._vendor_packs = vendor_packs
        self._order_rules = order_rules
        self._outbox = outbox

    # -- cancellation ------------------------------------------------------
    def cancel(
        self, draft: CancelPoDraft, *, stamp: MovementStamp
    ) -> CancellationResult:
        """Cancel one PO, a split root's children, or a split child of a root."""
        order = self._orders.require(draft.po_id)
        if order.status not in CANCELLABLE_STATUSES:
            raise invalid_state(
                "po", order.po_id, order.status, CANCELLABLE_STATUSES
            )
        if order.status in CASCADING_STATUSES:
            return self._cancel_cascade(order, stamp)
        return self._cancel_leaf(order, stamp)

    def _cancel_leaf(
        self, order: PurchaseOrder, stamp: MovementStamp
    ) -> CancellationResult:
        """Cancel one leaf PO and, when it is a split child, refresh its root."""
        plans = [self._plan_leaf(order)]
        applied = self._apply_plans(
            plans,
            status=PO_STATUS_CANCELLED,
            movement_prefix=CANCELLATION_MOVEMENT_PREFIX,
            stamp=stamp,
        )
        self._refresh_parent_status(order.po_id)
        self._append_release_events(EVENT_PO_CANCELLED, plans, applied)
        released, refunded = _release_totals(applied)
        return CancellationResult(
            po_id=order.po_id,
            status=PO_STATUS_CANCELLED,
            released_each=released,
            refunded_credit=refunded,
        )

    def _cancel_cascade(
        self, root: PurchaseOrder, stamp: MovementStamp
    ) -> CancellationResult:
        """Cancel every non-cancelled child atomically, then the root itself."""
        children = [
            self._orders.require(child_id) for child_id in root.children
        ]
        pending = [
            child for child in children if child.status != PO_STATUS_CANCELLED
        ]
        for child in pending:
            if child.status not in CANCELLABLE_LEAF_STATUSES:
                raise invalid_state(
                    "po", child.po_id, child.status, CANCELLABLE_LEAF_STATUSES
                )
        plans = [self._plan_leaf(child) for child in pending]
        applied = self._apply_plans(
            plans,
            status=PO_STATUS_CANCELLED,
            movement_prefix=CANCELLATION_MOVEMENT_PREFIX,
            stamp=stamp,
        )
        self._orders.replace(replace(root, status=PO_STATUS_CANCELLED))
        self._append_release_events(EVENT_PO_CANCELLED, plans, applied)
        released, refunded = _release_totals(applied)
        return CancellationResult(
            po_id=root.po_id,
            status=PO_STATUS_CANCELLED,
            released_each=released,
            refunded_credit=refunded,
        )

    # -- expiry ------------------------------------------------------------
    def expire(self, po_id: str, *, stamp: MovementStamp) -> tuple[int, int]:
        """Fully release one due `RESERVED` PO and park it `EXPIRED`.

        Expiry releases exactly what a cancellation releases (reserved stock
        back to AVAILABLE, FEFO lots restored, the recorded credit charges
        refunded) and returns the `(released_each, refunded_credit)` it applied,
        so the expiry sweep can report it without re-deriving anything.
        """
        order = self._orders.require(po_id)
        if order.status not in EXPIRABLE_STATUSES:
            raise invalid_state("po", order.po_id, order.status, EXPIRABLE_STATUSES)
        plans = [self._plan_leaf(order)]
        applied = self._apply_plans(
            plans,
            status=PO_STATUS_EXPIRED,
            movement_prefix=RESERVATION_EXPIRY_MOVEMENT_PREFIX,
            stamp=stamp,
        )
        self._refresh_parent_status(order.po_id)
        self._append_release_events(EVENT_PO_EXPIRED, plans, applied)
        return _release_totals(applied)

    def _plan_leaf(self, order: PurchaseOrder) -> _ReleasePlan:
        """Plan how one leaf PO releases its stock and refunds its credit.

        A reserved or staged PO refunds the exact `(store, supplier)` buckets its
        reservation charged, taken from the record itself rather than re-derived.
        """
        if order.status == PO_STATUS_RESERVED:
            return _ReleasePlan(
                order=order,
                source_bucket=dc_reserved_bucket(order.dc_id),
                lines=tuple(line_quantities(order.lines)),
                released_each=total_each(order.lines),
                refund_charges=order.credit_charges,
            )
        if order.status == PO_STATUS_STAGED:
            return _ReleasePlan(
                order=order,
                source_bucket=dc_outbound_staging_bucket(order.dc_id),
                lines=tuple(line_quantities(order.lines)),
                released_each=total_each(order.lines),
                refund_charges=order.credit_charges,
            )
        # BACKORDERED: nothing was reserved or charged, so nothing is released.
        return _ReleasePlan(
            order=order,
            source_bucket=None,
            lines=(),
            released_each=0,
            refund_charges=(),
        )

    def _apply_plans(
        self,
        plans: Sequence[_ReleasePlan],
        *,
        status: str,
        movement_prefix: str,
        stamp: MovementStamp,
    ) -> tuple[tuple[int, int], ...]:
        """Apply every planned release, checking all coverage up front.

        Coverage is verified across the whole plan before any movement is
        appended, so a cascade either cancels every child or changes nothing.
        `status` is where each planned PO lands and `movement_prefix` names the
        movements the release mints, which is all cancellation and expiry differ
        in; every released movement is attributed to the leaf PO it released.
        The `(released_each, refunded_credit)` each planned PO produced is
        returned per plan, in plan order, so a caller can report or publish one
        event per leaf.
        """
        self._require_stock_coverage(plans)
        for plan in plans:
            if plan.source_bucket is None:
                continue
            meta = stamp.for_entity(plan.order.po_id)
            if plan.order.status == PO_STATUS_STAGED:
                self._ledger.record_staging_release(
                    plan.order.dc_id, plan.lines, movement_prefix, meta=meta
                )
            else:
                self._ledger.record_reservation_release(
                    plan.order.dc_id, plan.lines, movement_prefix, meta=meta
                )
        applied: list[tuple[int, int]] = []
        for plan in plans:
            if plan.order.status == PO_STATUS_RESERVED:
                self._lots.release_po_allocations(plan.order.po_id)
            refunded_credit = 0
            if plan.refund_charges:
                refunded_credit = self._credit.refund_all(
                    plan.order.store_id, plan.refund_charges
                )
            self._orders.replace(replace(plan.order, status=status))
            applied.append((plan.released_each, refunded_credit))
        return tuple(applied)

    def _append_release_events(
        self,
        event_type: str,
        plans: Sequence[_ReleasePlan],
        applied: Sequence[tuple[int, int]],
    ) -> None:
        """Append one outbox event for every leaf PO the release applied to."""
        for plan, (released_each, refunded_credit) in zip(plans, applied):
            order = plan.order
            self._outbox.append(
                event_type=event_type,
                entity_id=order.po_id,
                store_id=order.store_id,
                dc_id=order.dc_id,
                sku_id=single_sku_id(line.sku_id for line in order.lines),
                quantity_each=released_each,
                amount=refunded_credit,
            )

    def _require_stock_coverage(self, plans: Sequence[_ReleasePlan]) -> None:
        """Fail unless every plan's source bucket covers the whole plan's EACH."""
        needs: dict[str, dict[str, int]] = {}
        for plan in plans:
            if plan.source_bucket is None:
                continue
            bucket_needs = needs.setdefault(plan.source_bucket, {})
            for sku_id, quantity_each in plan.lines:
                bucket_needs[sku_id] = (
                    bucket_needs.get(sku_id, 0) + quantity_each
                )
        for bucket, totals in needs.items():
            for sku_id, quantity_each in totals.items():
                available = self._ledger.balance(bucket, sku_id)
                if available < quantity_each:
                    raise insufficient_stock(
                        bucket, sku_id, available, quantity_each
                    )

    def _refresh_parent_status(self, child_po_id: str) -> None:
        """Refresh the split root owning `child_po_id`, when it has one."""
        parent = self._orders.parent_of(child_po_id)
        if parent is not None:
            self._refresh_root_status(parent)

    def _refresh_root_status(self, root: PurchaseOrder) -> None:
        """Re-derive a split root's status from its children.

        `SPLIT` and `PARTIALLY_CANCELLED` roots follow their children: all
        children cancelled means the root is cancelled, all children expired
        means it is expired, and any other mix means it is partially cancelled.
        This is the only split-root status rule, shared by cancellation and
        expiry.
        """
        if root.status not in CASCADING_STATUSES:
            return
        children = [
            self._orders.require(child_id) for child_id in root.children
        ]
        if all(child.status == PO_STATUS_CANCELLED for child in children):
            status = PO_STATUS_CANCELLED
        elif all(child.status == PO_STATUS_EXPIRED for child in children):
            status = PO_STATUS_EXPIRED
        else:
            status = PO_STATUS_PARTIALLY_CANCELLED
        if status != root.status:
            self._orders.replace(replace(root, status=status))

    # -- amendment ---------------------------------------------------------
    def amend(self, draft: AmendPoDraft, *, stamp: MovementStamp) -> AmendmentResult:
        """Shrink a plain RESERVED PO's lines, releasing the difference."""
        order = self._orders.require(draft.po_id)
        self._require_amendable(order)
        requested = self._amended_quantities(order, draft.lines)
        new_lines, release_lines = self._amendment_lines(order, requested)
        released_each = sum(quantity for _, quantity in release_lines)
        if released_each == 0:
            raise invalid_request(
                "An amendment must make a net reduction in quantity."
            )
        # The amendment re-prices the remaining lines in the PO's own currency and
        # converts them with the very rate the PO locked, so the refund is
        # exactly `old_base_cost - new_base_cost` and a line reduced to nothing
        # leaves a zero residual.
        new_original_cost = lines_original_cost(new_lines)
        new_total_cost = order.money.base_amount(new_original_cost)
        new_charges = base_charges(
            supplier_charges(new_lines), order.money.fx_rate_ppm
        )
        self._ledger.record_reservation_release(
            order.dc_id,
            release_lines,
            AMENDMENT_MOVEMENT_PREFIX,
            meta=stamp.for_entity(order.po_id),
        )
        refunded_credit = self._credit.refund_all(
            order.store_id, charge_reductions(order.credit_charges, new_charges)
        )
        self._orders.replace(
            replace(
                order,
                lines=new_lines,
                total_cost=new_total_cost,
                original_total_cost=new_original_cost,
                credit_charges=new_charges,
            )
        )
        self._outbox.append(
            event_type=EVENT_PO_AMENDED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(line.sku_id for line in new_lines),
            quantity_each=released_each,
            amount=refunded_credit,
        )
        return AmendmentResult(
            po_id=order.po_id,
            status=PO_STATUS_RESERVED,
            released_each=released_each,
            refunded_credit=refunded_credit,
            total_cost=new_total_cost,
            lines=new_lines,
        )

    def _require_amendable(self, order: PurchaseOrder) -> None:
        """Reject split roots, FEFO POs and every non-RESERVED status."""
        if order.status != PO_STATUS_RESERVED or order.children:
            raise invalid_state(
                "po", order.po_id, order.status, AMENDABLE_STATUSES
            )
        if self._lots.has_po_allocations(order.po_id):
            raise fefo_allocated(order.po_id)

    def _amended_quantities(
        self, order: PurchaseOrder, requested: Sequence[RequestedLine]
    ) -> dict[str, int]:
        """Resolve amended lines to EACH and reject new SKUs or increases."""
        existing: dict[str, int] = {}
        for line in order.lines:
            existing[line.sku_id] = existing.get(line.sku_id, 0) + line.quantity_each
        aggregated = aggregate_requested_lines(
            self._master_data, self._vendor_packs, requested
        )
        requested_each: dict[str, int] = {}
        for line in aggregated:
            if line.sku_id not in existing:
                raise invalid_request(
                    f"Amendment cannot introduce new SKU {line.sku_id}."
                )
            requested_each[line.sku_id] = (
                requested_each.get(line.sku_id, 0) + line.quantity_each
            )
        for sku_id, quantity_each in requested_each.items():
            if quantity_each > existing[sku_id]:
                raise invalid_request(
                    f"Amendment cannot increase {sku_id} from {existing[sku_id]} "
                    f"to {quantity_each}."
                )
        return requested_each

    def _amendment_lines(
        self, order: PurchaseOrder, requested: dict[str, int]
    ) -> tuple[tuple[PoLine, ...], list[tuple[str, int]]]:
        """Build the new line list in existing SKU order and the release deltas.

        Each existing line keeps its own supplier and its own unit price and is
        shrunk by at most its current quantity, so an amended PO refunds the
        very buckets it charged at the price it charged them.
        """
        remaining = dict(requested)
        new_lines: list[PoLine] = []
        release_lines: list[tuple[str, int]] = []
        for line in order.lines:
            wanted = remaining.get(line.sku_id, 0)
            new_quantity = min(wanted, line.quantity_each)
            remaining[line.sku_id] = wanted - new_quantity
            if new_quantity > 0:
                require_exact_multiple(
                    new_quantity,
                    self._order_rules.order_multiple_each(line.sku_id),
                    f"quantity_each for {line.sku_id}",
                )
                new_lines.append(
                    # Keep the line's own price: an amendment shrinks a line, it
                    # never re-prices it.
                    replace(line, quantity_each=new_quantity)
                )
            delta = line.quantity_each - new_quantity
            if delta > 0:
                release_lines.append((line.sku_id, delta))
        if not new_lines:
            raise invalid_request(
                "An amendment must leave at least one SKU with a positive quantity."
            )
        return tuple(new_lines), release_lines


def _release_totals(applied: Sequence[tuple[int, int]]) -> tuple[int, int]:
    """Sum the per-leaf `(released_each, refunded_credit)` a release applied."""
    return (
        sum(released for released, _ in applied),
        sum(refunded for _, refunded in applied),
    )
