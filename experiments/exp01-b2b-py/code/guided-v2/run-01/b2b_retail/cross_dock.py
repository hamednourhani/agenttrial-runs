"""Dock-to-staging cross-docking for inbound supplier deliveries.

A cross-dock routes an inbound supplier receipt straight past
``DC:<dc>:AVAILABLE``: the goods land in ``DC:<dc>:INBOUND_DOCK`` and are
immediately staged in ``DC:<dc>:OUTBOUND_STAGING`` against a ``BACKORDERED``
store purchase order. A fully covered order becomes ``STAGED`` itself; a
partially covered one stays ``BACKORDERED`` and receives a ``STAGED`` child
order ``<target_po_id>-CD-<n>`` for the staged quantity. ``ingest_wms_dispatch``
then ships staged stock into ``IN_TRANSIT``.

Every rule is evaluated before any mutation, so a rejected cross-dock leaves
the ledger, credit, supplier PO and store POs untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .business_clock import BusinessClock
from .credit import CreditBook, CreditCharge
from .errors import DomainError
from .ledger import (
    EXTERNAL_VENDOR_BUCKET,
    MovementDraft,
    StockLedger,
    dc_inbound_dock_bucket,
    dc_outbound_staging_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef, Store
from .outbox import EVENT_PO_STAGED, EventOutbox
from .purchase_orders import (
    PO_STATUS_BACKORDERED,
    PO_STATUS_STAGED,
    PurchaseOrder,
    PurchaseOrderBook,
    PurchaseOrderLine,
    po_line,
)
from .reconciliation import FreezeBook
from .supplier_receiving import (
    RECEIVABLE_SPO_STATUSES,
    GoodsReceiptBook,
    GoodsReceiptNote,
    SupplierPoBook,
    SupplierPurchaseOrder,
)
from .uom import UOM_UNITS, convert_to_each
from .validation import (
    optional_iso_date,
    require_choice,
    require_int,
    require_non_empty_str,
)
from .vendor_packs import VendorPackBook

#: Ledger movement-id legs of a cross-dock receipt, in append order.
CROSS_DOCK_INBOUND_LEG = "INBOUND_DOCK"
CROSS_DOCK_STAGING_LEG = "OUTBOUND_STAGING"


def cross_dock_movement_id(grn_id: str, leg: str) -> str:
    """Return the deterministic ledger movement id of one cross-dock leg."""
    return f"GRN:{grn_id}:{leg}"


@dataclass(frozen=True)
class CrossDockDraft:
    """Validated ``receive_cross_dock`` request fields, still in the request unit.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    grn_id: str
    spo_id: str
    quantity: int
    unit: str
    target_po_id: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class CrossDockResult:
    """An immutable outcome of one succeeded cross-dock receipt."""

    grn_id: str
    spo_id: str
    dc_id: str
    sku_id: str
    target_po_id: str
    staged_po_id: str
    staged_each: int
    remaining_backorder_each: int
    spo_status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "grn_id": self.grn_id,
            "spo_id": self.spo_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "target_po_id": self.target_po_id,
            "staged_po_id": self.staged_po_id,
            "staged_each": self.staged_each,
            "remaining_backorder_each": self.remaining_backorder_each,
            "spo_status": self.spo_status,
        }


def parse_cross_dock(request: dict[str, Any]) -> CrossDockDraft:
    """Validate the field shapes of a ``receive_cross_dock`` request."""
    return CrossDockDraft(
        grn_id=require_non_empty_str(request, "grn_id"),
        spo_id=require_non_empty_str(request, "spo_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
        target_po_id=require_non_empty_str(request, "target_po_id"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


def matching_line(order: PurchaseOrder, sku_id: str) -> PurchaseOrderLine:
    """Return the single line of ``order`` for ``sku_id``; reject zero or many."""
    matches = [line for line in order.lines if line.sku_id == sku_id]
    if len(matches) != 1:
        raise DomainError(
            "VALIDATION",
            f"Purchase order '{order.po_id}' must have exactly one line for "
            f"sku '{sku_id}'.",
        )
    return matches[0]


class CrossDockService:
    """Stages inbound supplier receipts directly onto backordered store POs."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        credit: CreditBook,
        supplier_orders: SupplierPoBook,
        receipts: GoodsReceiptBook,
        orders: PurchaseOrderBook,
        freezes: FreezeBook,
        packs: VendorPackBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._credit = credit
        self._supplier_orders = supplier_orders
        self._receipts = receipts
        self._orders = orders
        self._freezes = freezes
        self._packs = packs
        self._clock = clock
        self._outbox = outbox

    def receive(self, draft: CrossDockDraft) -> CrossDockResult:
        """Validate every cross-dock rule, then stage the receipt atomically."""
        if self._receipts.has(draft.grn_id):
            raise DomainError(
                "CONFLICT", f"Goods receipt '{draft.grn_id}' already exists."
            )
        spo = self._supplier_orders.get(draft.spo_id)
        self._assert_receivable(spo)
        target = self._orders.get(draft.target_po_id)
        self._assert_backordered(target, spo)
        line = matching_line(target, spo.sku_id)
        self._freezes.assert_not_frozen(spo.dc_id, spo.sku_id)
        quantity_each = self._convert(spo, draft)
        self._assert_within_orders(spo, line, quantity_each)
        store = self._catalog.get_store(target.store_id)
        charge = target.pricing.convert(quantity_each * line.unit_price)
        self._credit.assert_can_charge(store, line.supplier_id, charge)
        return self._apply(
            draft, spo, target, line, quantity_each, store, charge
        )

    def _assert_receivable(self, spo: SupplierPurchaseOrder) -> None:
        if spo.status not in RECEIVABLE_SPO_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                f"Supplier purchase order '{spo.spo_id}' cannot be received "
                f"in status '{spo.status}'.",
            )

    def _assert_backordered(
        self, target: PurchaseOrder, spo: SupplierPurchaseOrder
    ) -> None:
        if target.status != PO_STATUS_BACKORDERED:
            raise DomainError(
                "INVALID_STATE",
                f"Purchase order '{target.po_id}' cannot be cross-docked "
                f"in status '{target.status}'.",
            )
        if target.dc_id != spo.dc_id:
            raise DomainError(
                "VALIDATION",
                f"Purchase order '{target.po_id}' is served by DC "
                f"'{target.dc_id}', not '{spo.dc_id}'.",
            )

    def _convert(
        self, spo: SupplierPurchaseOrder, draft: CrossDockDraft
    ) -> int:
        """Convert the requested quantity using the SPO's supplier pack."""
        sku = self._catalog.get_sku(spo.sku_id)
        pack = self._packs.resolve(sku, spo.supplier_id)
        return convert_to_each(pack, draft.quantity, draft.unit)

    def _assert_within_orders(
        self,
        spo: SupplierPurchaseOrder,
        line: PurchaseOrderLine,
        quantity_each: int,
    ) -> None:
        total_received_each = spo.received_each + quantity_each
        if total_received_each > spo.ordered_each:
            raise DomainError(
                "INVALID_STATE",
                f"Cross-docking {quantity_each} would bring supplier purchase "
                f"order '{spo.spo_id}' to {total_received_each} of its "
                f"{spo.ordered_each} ordered EACH.",
            )
        if quantity_each > line.quantity_each:
            raise DomainError(
                "INVALID_STATE",
                f"Cross-docking {quantity_each} EACH exceeds the "
                f"{line.quantity_each} EACH backordered for sku '{line.sku_id}'.",
            )

    def _apply(
        self,
        draft: CrossDockDraft,
        spo: SupplierPurchaseOrder,
        target: PurchaseOrder,
        line: PurchaseOrderLine,
        quantity_each: int,
        store: Store,
        charge: int,
    ) -> CrossDockResult:
        """Book the two dock legs and every state change of a valid cross-dock."""
        dc_id = spo.dc_id
        sku_id = spo.sku_id
        staged_charges = (
            CreditCharge(supplier_id=line.supplier_id, amount=charge),
        )
        self._ledger.record_all(
            self._movements(
                draft,
                dc_id,
                sku_id,
                quantity_each,
                self._clock.date_or_clock(draft.occurred_at),
            )
        )
        updated_spo = spo.with_receipt(quantity_each)
        self._supplier_orders.replace(updated_spo)
        self._credit.charge_all(store, staged_charges)
        remaining_each = line.quantity_each - quantity_each
        if remaining_each == 0:
            staged_po_id = target.po_id
            self._orders.replace(target.with_staged(staged_charges))
        else:
            staged_po_id = self._stage_child(
                target, line, quantity_each, staged_charges
            )
        self._receipts.add(
            GoodsReceiptNote(
                grn_id=draft.grn_id,
                spo_id=updated_spo.spo_id,
                dc_id=dc_id,
                sku_id=sku_id,
                received_each=quantity_each,
                total_received_each=updated_spo.received_each,
                status=updated_spo.status,
            )
        )
        self._outbox.append(
            EVENT_PO_STAGED,
            entity_id=staged_po_id,
            store_id=target.store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=charge,
        )
        return CrossDockResult(
            grn_id=draft.grn_id,
            spo_id=spo.spo_id,
            dc_id=dc_id,
            sku_id=sku_id,
            target_po_id=target.po_id,
            staged_po_id=staged_po_id,
            staged_each=quantity_each,
            remaining_backorder_each=remaining_each,
            spo_status=updated_spo.status,
        )

    @staticmethod
    def _movements(
        draft: CrossDockDraft,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        occurred_at: str | None,
    ) -> tuple[MovementDraft, ...]:
        """Return the vendor -> inbound dock -> outbound staging legs, in order."""
        inbound_dock = dc_inbound_dock_bucket(dc_id)
        cause_ref = CauseRef(op="receive_cross_dock", id=draft.grn_id)
        return (
            MovementDraft(
                movement_id=cross_dock_movement_id(
                    draft.grn_id, CROSS_DOCK_INBOUND_LEG
                ),
                from_bucket=EXTERNAL_VENDOR_BUCKET,
                to_bucket=inbound_dock,
                sku_id=sku_id,
                quantity_each=quantity_each,
                occurred_at=occurred_at,
                cause_ref=cause_ref,
            ),
            MovementDraft(
                movement_id=cross_dock_movement_id(
                    draft.grn_id, CROSS_DOCK_STAGING_LEG
                ),
                from_bucket=inbound_dock,
                to_bucket=dc_outbound_staging_bucket(dc_id),
                sku_id=sku_id,
                quantity_each=quantity_each,
                occurred_at=occurred_at,
                cause_ref=cause_ref,
            ),
        )

    def _stage_child(
        self,
        target: PurchaseOrder,
        line: PurchaseOrderLine,
        quantity_each: int,
        staged_charges: tuple[CreditCharge, ...],
    ) -> str:
        """Reduce ``target``'s backorder and store the staged child order.

        The staged child inherits the target's currency and locked FX rate, so
        its base cost is exactly the base charge the cross-dock booked.
        """
        child_id = self._orders.next_cross_dock_child_id(target.po_id)
        self._orders.replace(
            target.with_partial_cross_dock(line.sku_id, quantity_each)
        )
        self._orders.add(
            PurchaseOrder(
                po_id=child_id,
                store_id=target.store_id,
                dc_id=target.dc_id,
                status=PO_STATUS_STAGED,
                pricing=target.pricing.with_original_total(
                    quantity_each * line.unit_price
                ),
                lines=(
                    po_line(
                        line.sku_id,
                        quantity_each,
                        line.supplier_id,
                        line.unit_price,
                    ),
                ),
                credit_charges=staged_charges,
            )
        )
        return child_id
