"""Damaged and short store receipts, with strict conservation of dispatched units.

A dispatched PO's EACH are all accounted for exactly once: `good_each` lands on
the store's on-hand bucket and `loss_each = damaged_each + short_each` lands in
`LOSS:UNSELLABLE`, so `good_each + loss_each == shipped_each`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from b2b_retail.errors import duplicate_id, invalid_request, invalid_state
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.outbox import EVENT_DISCREPANCY_RECORDED, EventOutbox
from b2b_retail.replenishment import (
    PO_STATUS_DELIVERED,
    PO_STATUS_DELIVERED_WITH_DISCREPANCY,
    PO_STATUS_DISPATCHED,
    PurchaseOrderBook,
    line_quantity_each,
    line_unit_price,
)

# A discrepancy closes the dispatch it was shipped on, and nothing else.
DISCREPANCY_RECEIVABLE_STATUSES: tuple[str, ...] = (PO_STATUS_DISPATCHED,)


@dataclass(frozen=True)
class DiscrepancyReceiptDraft:
    """A shape-validated `record_store_discrepancy_receipt` request."""

    receipt_id: str
    po_id: str
    sku_id: str
    good_each: int
    damaged_each: int


@dataclass(frozen=True)
class DiscrepancyReceipt:
    """An immutable recorded discrepancy receipt, every quantity in EACH."""

    receipt_id: str
    po_id: str
    store_id: str
    sku_id: str
    shipped_each: int
    good_each: int
    damaged_each: int
    short_each: int
    status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "po_id": self.po_id,
            "store_id": self.store_id,
            "sku_id": self.sku_id,
            "shipped_each": self.shipped_each,
            "good_each": self.good_each,
            "damaged_each": self.damaged_each,
            "short_each": self.short_each,
            "status": self.status,
        }


class DiscrepancyReceiptBook:
    """Owns recorded discrepancy receipts keyed by `receipt_id`; one per system."""

    def __init__(self) -> None:
        self._receipts: dict[str, DiscrepancyReceipt] = {}

    def exists(self, receipt_id: str) -> bool:
        return receipt_id in self._receipts

    def add(self, receipt: DiscrepancyReceipt) -> DiscrepancyReceipt:
        if receipt.receipt_id in self._receipts:
            raise duplicate_id("receipt", receipt.receipt_id)
        self._receipts[receipt.receipt_id] = receipt
        return receipt


class DiscrepancyReceiptService:
    """Records how a dispatched PO's on-board quantity split on arrival."""

    def __init__(
        self,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        receipts: DiscrepancyReceiptBook,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._receipts = receipts
        self._outbox = outbox

    def record(
        self, draft: DiscrepancyReceiptDraft, *, stamp: MovementStamp
    ) -> DiscrepancyReceipt:
        """Book the good, damaged and short quantities of one dispatched line.

        Every rule is checked before the ledger or the PO changes, so a
        rejection leaves both untouched; the movements stay attributed to the PO
        whose stock arrived short.
        """
        if self._receipts.exists(draft.receipt_id):
            raise duplicate_id("receipt", draft.receipt_id)
        order = self._orders.require(draft.po_id)
        if order.status not in DISCREPANCY_RECEIVABLE_STATUSES:
            raise invalid_state(
                "po", order.po_id, order.status, DISCREPANCY_RECEIVABLE_STATUSES
            )
        shipped_each = line_quantity_each(order.lines, draft.sku_id)
        if shipped_each <= 0:
            raise invalid_request(
                f"PO {order.po_id} has no line for SKU {draft.sku_id}."
            )
        received_each = draft.good_each + draft.damaged_each
        if received_each > shipped_each:
            raise invalid_request(
                f"good_each + damaged_each ({received_each}) exceeds the "
                f"{shipped_each} EACH shipped for {draft.sku_id} on {order.po_id}."
            )
        short_each = shipped_each - received_each
        loss_each = draft.damaged_each + short_each
        self._ledger.record_discrepancy_receipt(
            order.store_id,
            draft.sku_id,
            draft.good_each,
            loss_each,
            meta=stamp.for_entity(order.po_id),
        )
        status = (
            PO_STATUS_DELIVERED_WITH_DISCREPANCY
            if loss_each > 0
            else PO_STATUS_DELIVERED
        )
        self._orders.replace(replace(order, status=status))
        receipt = self._receipts.add(
            DiscrepancyReceipt(
                receipt_id=draft.receipt_id,
                po_id=order.po_id,
                store_id=order.store_id,
                sku_id=draft.sku_id,
                shipped_each=shipped_each,
                good_each=draft.good_each,
                damaged_each=draft.damaged_each,
                short_each=short_each,
                status=status,
            )
        )
        self._outbox.append(
            event_type=EVENT_DISCREPANCY_RECORDED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=draft.sku_id,
            quantity_each=loss_each,
            amount=order.money.base_amount(
                loss_each * line_unit_price(order.lines, draft.sku_id)
            ),
        )
        return receipt
