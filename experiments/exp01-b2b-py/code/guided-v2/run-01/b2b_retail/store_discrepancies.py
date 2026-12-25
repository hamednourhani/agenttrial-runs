"""Counted store receipts that report damaged or short units.

A discrepancy receipt still balances the whole shipped quantity of the PO line
out of ``IN_TRANSIT``: what arrived good moves into ``STORE:<store>:ON_HAND``
and everything else (damaged plus short) moves into ``LOSS:UNSELLABLE``, so no
unit is created or lost. The purchase order becomes ``DELIVERED`` when nothing
was lost and ``DELIVERED_WITH_DISCREPANCY`` otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .business_clock import BusinessClock
from .errors import DomainError
from .ledger import (
    IN_TRANSIT_BUCKET,
    LOSS_UNSELLABLE_BUCKET,
    MovementDraft,
    StockLedger,
    store_on_hand_bucket,
)
from .models import CauseRef
from .outbox import EVENT_DISCREPANCY_RECORDED, EventOutbox
from .purchase_orders import (
    PO_STATUS_DISPATCHED,
    PurchaseOrder,
    PurchaseOrderBook,
    order_sku_each,
    record_order_event,
)
from .validation import optional_iso_date, require_int, require_non_empty_str

GOOD_LEG = "GOOD"
LOSS_LEG = "LOSS"


def discrepancy_movement_id(receipt_id: str, leg: str) -> str:
    """Return the deterministic ledger movement id of one receipt leg."""
    return f"DISCREPANCY:{receipt_id}:{leg}"


@dataclass(frozen=True)
class StoreDiscrepancyDraft:
    """Validated ``record_store_discrepancy_receipt`` request fields.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    receipt_id: str
    po_id: str
    sku_id: str
    good_each: int
    damaged_each: int
    occurred_at: str | None = None


@dataclass(frozen=True)
class StoreDiscrepancyReceipt:
    """An immutable record of one counted store receipt."""

    receipt_id: str
    po_id: str
    store_id: str
    sku_id: str
    shipped_each: int
    good_each: int
    damaged_each: int
    short_each: int
    status: str

    def as_dict(self) -> dict[str, Any]:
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
    """Per-instance registry of counted receipts, keyed by ``receipt_id``."""

    def __init__(self) -> None:
        self._receipts: dict[str, StoreDiscrepancyReceipt] = {}

    def has(self, receipt_id: str) -> bool:
        return receipt_id in self._receipts

    def add(self, receipt: StoreDiscrepancyReceipt) -> None:
        if receipt.receipt_id in self._receipts:
            raise DomainError(
                "CONFLICT",
                f"Store receipt '{receipt.receipt_id}' already exists.",
            )
        self._receipts[receipt.receipt_id] = receipt


def parse_store_discrepancy(
    request: dict[str, Any],
) -> StoreDiscrepancyDraft:
    """Validate the field shapes of a ``record_store_discrepancy_receipt`` request."""
    return StoreDiscrepancyDraft(
        receipt_id=require_non_empty_str(request, "receipt_id"),
        po_id=require_non_empty_str(request, "po_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        good_each=require_int(request, "good_each", minimum=0),
        damaged_each=require_int(request, "damaged_each", minimum=0),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class StoreDiscrepancyService:
    """Books counted store receipts, conserving every shipped unit."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        orders: PurchaseOrderBook,
        receipts: DiscrepancyReceiptBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._ledger = ledger
        self._orders = orders
        self._receipts = receipts
        self._clock = clock
        self._outbox = outbox

    def record(self, draft: StoreDiscrepancyDraft) -> StoreDiscrepancyReceipt:
        """Validate the count against the dispatch, then book every shipped unit."""
        if self._receipts.has(draft.receipt_id):
            raise DomainError(
                "CONFLICT",
                f"Store receipt '{draft.receipt_id}' already exists.",
            )
        order = self._orders.get(draft.po_id)
        if order.status != PO_STATUS_DISPATCHED:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{order.po_id}' cannot be received "
                f"from status '{order.status}'.",
            )
        shipped_each = order_sku_each(order, draft.sku_id)
        if shipped_each == 0:
            raise DomainError(
                "VALIDATION",
                f"Purchase order '{order.po_id}' has no line for "
                f"sku '{draft.sku_id}'.",
            )
        counted_each = draft.good_each + draft.damaged_each
        if counted_each > shipped_each:
            raise DomainError(
                "VALIDATION",
                f"Counted {counted_each} EACH exceeds the {shipped_each} EACH "
                f"shipped for sku '{draft.sku_id}' on purchase order "
                f"'{order.po_id}'.",
            )
        short_each = shipped_each - counted_each
        loss_each = draft.damaged_each + short_each
        self._ledger.record_all(
            self._movements(
                draft,
                order,
                loss_each,
                self._clock.date_or_clock(draft.occurred_at),
            )
        )
        if loss_each > 0:
            updated = order.with_discrepant_delivery()
        else:
            updated = order.with_delivered()
        self._orders.replace(updated)
        receipt = StoreDiscrepancyReceipt(
            receipt_id=draft.receipt_id,
            po_id=updated.po_id,
            store_id=updated.store_id,
            sku_id=draft.sku_id,
            shipped_each=shipped_each,
            good_each=draft.good_each,
            damaged_each=draft.damaged_each,
            short_each=short_each,
            status=updated.status,
        )
        self._receipts.add(receipt)
        record_order_event(
            self._outbox,
            EVENT_DISCREPANCY_RECORDED,
            updated,
            quantity_each=loss_each,
            amount=updated.pricing.convert(
                loss_each * updated.unit_price_for(draft.sku_id)
            ),
        )
        return receipt

    def _movements(
        self,
        draft: StoreDiscrepancyDraft,
        order: PurchaseOrder,
        loss_each: int,
        occurred_at: str | None,
    ) -> tuple[MovementDraft, ...]:
        """Return the ``IN_TRANSIT`` legs of the count, skipping empty ones."""
        cause_ref = CauseRef(op="record_store_discrepancy_receipt", id=order.po_id)
        drafts: list[MovementDraft] = []
        if draft.good_each > 0:
            drafts.append(
                MovementDraft(
                    movement_id=discrepancy_movement_id(
                        draft.receipt_id, GOOD_LEG
                    ),
                    from_bucket=IN_TRANSIT_BUCKET,
                    to_bucket=store_on_hand_bucket(order.store_id),
                    sku_id=draft.sku_id,
                    quantity_each=draft.good_each,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
            )
        if loss_each > 0:
            drafts.append(
                MovementDraft(
                    movement_id=discrepancy_movement_id(
                        draft.receipt_id, LOSS_LEG
                    ),
                    from_bucket=IN_TRANSIT_BUCKET,
                    to_bucket=LOSS_UNSELLABLE_BUCKET,
                    sku_id=draft.sku_id,
                    quantity_each=loss_each,
                    occurred_at=occurred_at,
                    cause_ref=cause_ref,
                )
            )
        return tuple(drafts)
