"""Shared release semantics for reservations: stock back to AVAILABLE, lots, credit, status.

Cancellation, decrease-only amendment, and reservation expiry all unwind held stock the
same way, so the movement/refund rules live here exactly once.
"""

from __future__ import annotations

from dataclasses import dataclass

from .contract import DomainError
from .credit import CreditService
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
    dc_reserved_bucket,
)
from .lots import LotBook
from .purchase_orders import (
    INVALID_STATE,
    STATUS_BACKORDERED,
    STATUS_RESERVED,
    STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    reduce_supplier_quantities,
    totals_by_sku,
)


@dataclass(frozen=True)
class ReleaseOutcome:
    """How much stock went back to AVAILABLE and how much store credit was refunded."""

    released_each: int
    refunded_credit: int


class ReleaseService:
    """Releases held stock and refunds store credit for a PO (single source of truth)."""

    def __init__(
        self,
        ledger: StockLedger,
        lots: LotBook,
        orders: PurchaseOrderBook,
        credit: CreditService,
    ) -> None:
        self._ledger = ledger
        self._lots = lots
        self._orders = orders
        self._credit = credit

    # --- pre-validation --------------------------------------------------

    def require_releasable(self, order: PurchaseOrder) -> None:
        """Reject before any effect when the held bucket cannot cover the PO lines."""
        source_bucket = self._source_bucket(order)
        if source_bucket is None:
            return
        for sku_id, quantity_each in totals_by_sku(order.lines).items():
            self._ledger.require_available(source_bucket, sku_id, quantity_each)

    # --- releases --------------------------------------------------------

    def release_full(
        self, order: PurchaseOrder, new_status: str, movement_prefix: str
    ) -> ReleaseOutcome:
        """Release a whole PO and move it to `new_status`.

        `RESERVED` returns `DC:<id>:RESERVED` stock (plus any FEFO lot allocations) to
        `AVAILABLE`; `STAGED` returns `DC:<id>:OUTBOUND_STAGING` stock to `AVAILABLE`;
        `BACKORDERED` holds no stock and is refunded nothing. Every released status
        refunds exactly the `(store_id, supplier_id)` credit buckets the PO charged
        (each floored at zero).
        """
        source_bucket = self._source_bucket(order)
        released_each = 0
        refunded_credit = 0
        if source_bucket is not None:
            released_each = self._return_lines(order, source_bucket, movement_prefix)
            if order.status == STATUS_RESERVED:
                self._lots.release_reservation(order.po_id)
            refunded_credit = self._refund_by_supplier(
                order.store_id, order.charged_by_supplier()
            )
        self._orders.transition(order.po_id, order.status, new_status)
        return ReleaseOutcome(released_each=released_each, refunded_credit=refunded_credit)

    def release_partial(
        self, order: PurchaseOrder, deltas: dict[str, int], movement_prefix: str
    ) -> ReleaseOutcome:
        """Return a decrease-only per-SKU delta from `RESERVED` to `AVAILABLE`."""
        source_bucket = dc_reserved_bucket(order.dc_id)
        to_bucket = dc_available_bucket(order.dc_id)
        released_each = 0
        for index, (sku_id, delta_each) in enumerate(deltas.items(), start=1):
            if delta_each <= 0:
                continue
            self._ledger.post(
                f"{movement_prefix}:LINE:{index}",
                source_bucket,
                to_bucket,
                sku_id,
                delta_each,
            )
            released_each += delta_each
        _, removed_by_supplier = reduce_supplier_quantities(
            order.supplier_quantities, deltas
        )
        refunded_credit = self._refund_by_supplier(
            order.store_id,
            {
                supplier_id: quantity_each * order.unit_price
                for supplier_id, quantity_each in removed_by_supplier.items()
            },
        )
        return ReleaseOutcome(
            released_each=released_each, refunded_credit=refunded_credit
        )

    # --- helpers ---------------------------------------------------------

    @staticmethod
    def _source_bucket(order: PurchaseOrder) -> str | None:
        """The bucket holding a PO's stock, or None when the PO holds none."""
        if order.status == STATUS_RESERVED:
            return dc_reserved_bucket(order.dc_id)
        if order.status == STATUS_STAGED:
            return dc_outbound_staging_bucket(order.dc_id)
        if order.status == STATUS_BACKORDERED:
            return None
        raise DomainError(
            INVALID_STATE,
            f"PO '{order.po_id}' is in status '{order.status}' and holds no releasable stock.",
        )

    def _return_lines(
        self, order: PurchaseOrder, source_bucket: str, movement_prefix: str
    ) -> int:
        to_bucket = dc_available_bucket(order.dc_id)
        released_each = 0
        for index, line in enumerate(order.lines, start=1):
            self._ledger.post(
                f"{movement_prefix}:LINE:{index}",
                source_bucket,
                to_bucket,
                line.sku_id,
                line.quantity_each,
            )
            released_each += line.quantity_each
        return released_each

    def _refund_by_supplier(self, store_id: str, amounts: dict[str, int]) -> int:
        """Refund each supplier bucket (floored at zero); return the total applied."""
        refunded = 0
        for supplier_id, amount in amounts.items():
            refunded += self._credit.refund(store_id, supplier_id, amount)
        return refunded
