"""Dock-to-staging cross-docking: inbound supplier stock fulfils backordered POs.

Cross-docked stock travels `EXTERNAL_VENDOR -> DC:<dc>:INBOUND_DOCK ->
DC:<dc>:OUTBOUND_STAGING` and never touches `DC:<dc>:AVAILABLE`, so a backordered
store PO can be staged straight off a supplier delivery. Staged stock is then
picked up by the ordinary `ingest_wms_dispatch` flow.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from b2b_retail.credit import CreditBook, CreditCharge
from b2b_retail.errors import (
    duplicate_id,
    invalid_request,
    invalid_state,
    location_frozen,
    over_receipt,
    over_receipt_line,
)
from b2b_retail.inbound import (
    GoodsReceiptBook,
    GoodsReceiptNote,
    SupplierPo,
    SupplierPoBook,
    receipt_status,
    require_receivable,
)
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.master_data import MasterData
from b2b_retail.outbox import EVENT_PO_STAGED, EventOutbox
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.replenishment import (
    PO_STATUS_BACKORDERED,
    PO_STATUS_STAGED,
    PoLine,
    PurchaseOrder,
    PurchaseOrderBook,
    base_charges,
    supplier_charges,
    total_each,
)
from b2b_retail.uom import convert_to_each
from b2b_retail.vendor_packs import VendorPackService

# A partial cross-dock stages its own child PO, named `<target_po_id>-CD-<n>`.
CROSS_DOCK_CHILD_INFIX = "-CD-"
# Only a backordered store PO can be fulfilled by cross-docking.
BACKORDERED_STATUSES: tuple[str, ...] = (PO_STATUS_BACKORDERED,)


@dataclass(frozen=True)
class CrossDockDraft:
    """A shape-validated `receive_cross_dock` request, before business rules."""

    grn_id: str
    spo_id: str
    quantity: int
    unit: str
    target_po_id: str


@dataclass(frozen=True)
class CrossDockReceipt:
    """The immutable outcome of one successful cross-dock receipt."""

    grn_id: str
    spo_id: str
    dc_id: str
    sku_id: str
    target_po_id: str
    staged_po_id: str
    staged_each: int
    remaining_backorder_each: int
    spo_status: str

    def to_dict(self) -> dict[str, Any]:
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


class CrossDockBook:
    """Owns the partial cross-dock child sequence per target PO; one per system."""

    def __init__(self) -> None:
        self._partial_count: dict[str, int] = {}

    def next_child_id(self, target_po_id: str) -> str:
        """Return the id the next partial cross-dock of `target_po_id` would use."""
        return (
            f"{target_po_id}{CROSS_DOCK_CHILD_INFIX}"
            f"{self._partial_count.get(target_po_id, 0) + 1}"
        )

    def note_partial(self, target_po_id: str) -> None:
        """Advance the partial sequence once a partial cross-dock has succeeded."""
        self._partial_count[target_po_id] = (
            self._partial_count.get(target_po_id, 0) + 1
        )


class CrossDockService:
    """Stages inbound supplier stock directly against backordered store POs."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        supplier_orders: SupplierPoBook,
        receipts: GoodsReceiptBook,
        purchase_orders: PurchaseOrderBook,
        credit: CreditBook,
        freezes: FreezeRegistry,
        vendor_packs: VendorPackService,
        partials: CrossDockBook,
        outbox: EventOutbox,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._supplier_orders = supplier_orders
        self._receipts = receipts
        self._purchase_orders = purchase_orders
        self._credit = credit
        self._freezes = freezes
        self._vendor_packs = vendor_packs
        self._partials = partials
        self._outbox = outbox

    def receive(
        self, draft: CrossDockDraft, *, stamp: MovementStamp
    ) -> CrossDockReceipt:
        """Stage a supplier delivery against one backordered store PO.

        Every rule is checked before the ledger, credit, supplier PO or store PO
        is touched, so a rejection changes nothing. The staged movements are
        attributed to the receiving GRN.
        """
        if self._receipts.exists(draft.grn_id):
            raise duplicate_id("grn", draft.grn_id)
        order = self._supplier_orders.require(draft.spo_id)
        require_receivable(order)
        target = self._purchase_orders.require(draft.target_po_id)
        _require_backordered(target)
        target_line_index = _target_line_index(target, order)
        self._require_unfrozen(order)
        quantity_each = self._quantity_each(order, draft)
        total_received_each = order.received_each + quantity_each
        if total_received_each > order.ordered_each:
            raise over_receipt(
                order.spo_id, order.ordered_each, order.received_each, quantity_each
            )
        target_line_each = target.lines[target_line_index].quantity_each
        if quantity_each > target_line_each:
            raise over_receipt_line(
                target.po_id, order.sku_id, target_line_each, quantity_each
            )
        store = self._master_data.require_store(target.store_id)
        # The staged stock is billed at the target line's own price and converted
        # with the rate the target PO locked, so cancelling the staged PO refunds
        # exactly the bucket this cross-dock charged.
        line_price = target.lines[target_line_index].unit_price
        charge = target.money.base_amount(quantity_each * line_price)
        # Cross-docked stock belongs to the supplier PO's supplier, so the charge
        # — and the refund the staged PO later reverses — lives in its bucket.
        charges = base_charges(
            supplier_charges(
                (
                    PoLine(
                        sku_id=order.sku_id,
                        quantity_each=quantity_each,
                        supplier_id=order.supplier_id,
                        unit_price=line_price,
                    ),
                )
            ),
            target.money.fx_rate_ppm,
        )
        self._credit.require_charges(store, charges)
        full = quantity_each == target_line_each
        child_id = (
            target.po_id if full else self._partials.next_child_id(target.po_id)
        )
        if not full and self._purchase_orders.exists(child_id):
            raise duplicate_id("po", child_id)
        spo_status = receipt_status(order.ordered_each, total_received_each)
        self._ledger.record_cross_dock(
            order.dc_id,
            order.sku_id,
            quantity_each,
            meta=stamp.for_entity(draft.grn_id),
        )
        self._supplier_orders.replace(
            replace(order, received_each=total_received_each, status=spo_status)
        )
        self._receipts.add(
            GoodsReceiptNote(
                grn_id=draft.grn_id,
                spo_id=order.spo_id,
                dc_id=order.dc_id,
                sku_id=order.sku_id,
                received_each=quantity_each,
                total_received_each=total_received_each,
                status=spo_status,
            )
        )
        self._credit.charge_all(store.store_id, charges)
        remaining_backorder_each = self._stage(
            target, target_line_index, order, quantity_each, full, child_id, charges
        )
        self._outbox.append(
            event_type=EVENT_PO_STAGED,
            entity_id=child_id,
            store_id=store.store_id,
            dc_id=order.dc_id,
            sku_id=order.sku_id,
            quantity_each=quantity_each,
            amount=charge,
        )
        return CrossDockReceipt(
            grn_id=draft.grn_id,
            spo_id=order.spo_id,
            dc_id=order.dc_id,
            sku_id=order.sku_id,
            target_po_id=target.po_id,
            staged_po_id=child_id,
            staged_each=quantity_each,
            remaining_backorder_each=remaining_backorder_each,
            spo_status=spo_status,
        )

    def _stage(
        self,
        target: PurchaseOrder,
        target_line_index: int,
        order: SupplierPo,
        quantity_each: int,
        full: bool,
        child_id: str,
        charges: tuple[CreditCharge, ...],
    ) -> int:
        """Apply the store-PO side of a cross-dock and return the EACH still owed.

        A full cross-dock (the whole backordered line) stages `target` itself; a
        partial one stages a `-CD-<n>` child and shrinks the target's line. The
        staged PO carries the credit charge this cross-dock booked, so a later
        cancellation or expiry refunds exactly that `(store, supplier)` bucket.
        """
        if full:
            self._purchase_orders.replace(
                replace(target, status=PO_STATUS_STAGED, credit_charges=charges)
            )
            return 0
        line_price = target.lines[target_line_index].unit_price
        remaining_line_each = (
            target.lines[target_line_index].quantity_each - quantity_each
        )
        lines = tuple(
            replace(line, quantity_each=remaining_line_each)
            if index == target_line_index
            else line
            for index, line in enumerate(target.lines)
        )
        remaining_backorder_each = total_each(lines)
        staged_original_cost = quantity_each * line_price
        self._purchase_orders.add(
            PurchaseOrder(
                po_id=child_id,
                store_id=target.store_id,
                dc_id=target.dc_id,
                status=PO_STATUS_STAGED,
                total_cost=target.money.base_amount(staged_original_cost),
                lines=(
                    PoLine(
                        sku_id=order.sku_id,
                        quantity_each=quantity_each,
                        supplier_id=order.supplier_id,
                        unit_price=line_price,
                    ),
                ),
                credit_charges=charges,
                money=target.money,
                original_total_cost=staged_original_cost,
            )
        )
        remaining_original_cost = remaining_backorder_each * line_price
        self._purchase_orders.replace(
            replace(
                target,
                status=PO_STATUS_BACKORDERED,
                lines=lines,
                # A PO that was never priced (a wholly backordered root) stays
                # unpriced; a priced backorder is re-priced on what is left, in
                # the currency and at the rate the target PO locked.
                total_cost=(
                    target.money.base_amount(remaining_original_cost)
                    if target.total_cost > 0
                    else 0
                ),
                original_total_cost=(
                    remaining_original_cost if target.total_cost > 0 else 0
                ),
            )
        )
        self._partials.note_partial(target.po_id)
        return remaining_backorder_each

    def _quantity_each(self, order: SupplierPo, draft: CrossDockDraft) -> int:
        """Convert the receipt's quantity to EACH with the SPO's supplier pack."""
        sku = self._master_data.require_sku(order.sku_id)
        pack = self._vendor_packs.resolve(sku, order.supplier_id)
        return convert_to_each(pack, draft.quantity, draft.unit)

    def _require_unfrozen(self, order: SupplierPo) -> None:
        """Reject a cross-dock touching a `(dc_id, sku_id)` frozen after drift."""
        if self._freezes.is_frozen(order.dc_id, order.sku_id):
            raise location_frozen(order.dc_id, order.sku_id)


def _require_backordered(target: PurchaseOrder) -> None:
    """Reject a target PO that is not waiting on a backorder."""
    if target.status not in BACKORDERED_STATUSES:
        raise invalid_state("po", target.po_id, target.status, BACKORDERED_STATUSES)


def _target_line_index(target: PurchaseOrder, order: SupplierPo) -> int:
    """Locate the single line of `target` matching the supplier PO's location.

    The line must sit at the supplier PO's DC and be the only one for its SKU,
    so a cross-dock always has exactly one backordered line to fulfil.
    """
    if target.dc_id != order.dc_id:
        raise invalid_request(
            f"Purchase order '{target.po_id}' is held at DC {target.dc_id}, "
            f"not at DC {order.dc_id}."
        )
    matching = [
        index for index, line in enumerate(target.lines) if line.sku_id == order.sku_id
    ]
    if len(matching) != 1:
        raise invalid_request(
            f"Purchase order '{target.po_id}' must have exactly one line for "
            f"SKU {order.sku_id}; found {len(matching)}."
        )
    return matching[0]
