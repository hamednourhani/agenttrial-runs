"""Lot-level expiry tracking with FEFO reservation (Part 7).

Every lot carries its own ``available_each`` / ``reserved_each`` /
``expired_each`` counters so lot aggregation never drifts from the ledger:
each lot movement is mirrored by exactly one ledger movement.
"""

from .clock import resolve_as_of_date, resolve_expiry
from .constants import (
    LOSS_EXPIRED,
    PO_STATUS_RESERVED,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .master_data import convert_to_each
from .outbox import EVENT_PO_RESERVED
from .purchasing import build_po, po_line_detail, po_lines, supplier_charges
from .reconciliation import require_unfrozen
from .validation import (
    DomainError,
    optional_str_field,
    require_field,
    require_int_field,
    require_iso_date_field,
    require_str_field,
)


def is_expired(lot, as_of_date):
    """A lot expires on its expiry date, so ``expiry_date <= as_of_date``."""
    return lot["expiry_date"] <= as_of_date


def fefo_sort_key(lot):
    """First-Expired-First-Out ordering, tie-broken by ascending lot id."""
    return (lot["expiry_date"], lot["lot_id"])


class LotRegistry:
    """Registry of lot records grouped by their ``(dc_id, sku_id)`` location."""

    def __init__(self):
        self._lots = {}

    def require_new_lot(self, lot_id):
        """Reject a lot id that is already tracked."""
        if lot_id in self._lots:
            raise DomainError("DUPLICATE_LOT", f"lot '{lot_id}' already exists")

    def add(self, lot):
        """Store a freshly received lot record."""
        self._lots[lot["lot_id"]] = lot
        return lot

    def get_lot(self, lot_id):
        """Return the mutable lot record for ``lot_id``, or ``None``."""
        return self._lots.get(lot_id)

    def lots_for(self, dc_id, sku_id):
        """Return the mutable lot records tracked at ``(dc_id, sku_id)``."""
        return [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
        ]

    def live_lots(self, dc_id, sku_id, as_of_date=None):
        """Lots holding available stock, minus expired ones when dating."""
        return sorted(
            (
                lot
                for lot in self.lots_for(dc_id, sku_id)
                if lot["available_each"] > 0
                and (as_of_date is None or not is_expired(lot, as_of_date))
            ),
            key=fefo_sort_key,
        )


class LotAllocationRegistry:
    """Per-PO record of FEFO lot reservations, restorable on release."""

    def __init__(self, lots):
        self._lots = lots
        self._allocations = {}

    def record(self, po_id, allocations):
        """Remember the ``(lot_id, quantity_each)`` reservations of a PO."""
        self._allocations[po_id] = [
            (allocation["lot_id"], allocation["quantity_each"])
            for allocation in allocations
        ]

    def has(self, po_id):
        """Report whether a PO holds a FEFO lot allocation."""
        return po_id in self._allocations

    def release(self, po_id):
        """Return a PO's lot reservations to available; return total Each."""
        allocations = self._allocations.pop(po_id, None)
        if not allocations:
            return 0
        restored = 0
        for lot_id, quantity_each in allocations:
            lot = self._lots.get_lot(lot_id)
            if lot is None:
                continue
            lot["reserved_each"] -= quantity_each
            lot["available_each"] += quantity_each
            restored += quantity_each
        return restored


class LotService:
    """Lot receipts, FEFO store-PO reservation and expiry quarantine."""

    def __init__(
        self,
        master_data,
        ledger,
        freezes,
        replenishment,
        lots,
        lot_allocations,
        clock,
        outbox,
    ):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._replenishment = replenishment
        self._lots = lots
        self._lot_allocations = lot_allocations
        self._clock = clock
        self._outbox = outbox

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------
    def receive_lot(self, request):
        lot_id = require_str_field(request, "lot_id")
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")
        expiry_date = require_iso_date_field(request, "expiry_date")
        supplier_id = optional_str_field(request, "supplier_id")

        self._lots.require_new_lot(lot_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        pack = self._master.resolve_pack(sku, supplier_id)
        require_unfrozen(self._freezes, dc_id, sku_id)
        quantity_each = convert_to_each(pack, quantity, unit)

        self._ledger.record_inbound(
            f"LOT:{lot_id}:RECEIVE", dc_id, sku_id, quantity_each
        )
        lot = self._lots.add(
            {
                "lot_id": lot_id,
                "dc_id": dc_id,
                "sku_id": sku_id,
                "expiry_date": expiry_date,
                "available_each": quantity_each,
                "reserved_each": 0,
                "expired_each": 0,
            }
        )
        return {
            "lot_id": lot["lot_id"],
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": lot["available_each"],
            "reserved_each": lot["reserved_each"],
            "expired_each": lot["expired_each"],
        }

    def reserve_fefo_po(self, request):
        po_id = require_str_field(request, "po_id")
        store_id = require_str_field(request, "store_id")
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")
        unit_price = require_int_field(request, "unit_price", minimum=0)
        as_of_date = resolve_as_of_date(request, self._clock)
        expires_at = resolve_expiry(request, self._clock)

        self._replenishment.require_po_unique(po_id)
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        require_unfrozen(self._freezes, dc_id, sku_id)
        quantity_each = convert_to_each(sku, quantity, unit)
        self._master.require_order_multiple(sku_id, quantity_each)

        total_cost = quantity_each * unit_price
        detail = po_line_detail(sku_id, sku["supplier_id"], quantity_each)
        charges = supplier_charges([detail], unit_price)
        self._master.require_credit_available(store_id, charges)

        # Everything below is applied only once the full plan is known to fit,
        # so a rejected reservation leaves no trace anywhere.
        plan = self._plan_fefo(dc_id, sku_id, quantity_each, as_of_date)
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        allocations = []
        for lot, allocated_each in plan:
            lot["available_each"] -= allocated_each
            lot["reserved_each"] += allocated_each
            self._ledger.record_internal(
                f"PO:{po_id}:RESERVE",
                available_bucket,
                reserved_bucket,
                sku_id,
                allocated_each,
            )
            allocations.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": allocated_each,
                }
            )

        self._replenishment.charge_po_credit(po_id, store_id, charges)
        self._lot_allocations.record(po_id, allocations)
        self._replenishment.add_po(
            build_po(
                po_id,
                store_id,
                dc_id,
                PO_STATUS_RESERVED,
                total_cost,
                po_lines([detail]),
            ),
            unit_price,
        )
        self._replenishment.record_line_details(po_id, [detail])
        self._replenishment.set_po_expiry(po_id, expires_at)
        self._outbox.emit(
            EVENT_PO_RESERVED,
            po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
        )
        return {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": allocations,
        }

    def quarantine_expired_lots(self, request):
        dc_id = require_str_field(request, "dc_id")
        sku_id = require_str_field(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self._clock)

        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        available_bucket = dc_available_bucket(dc_id)
        quarantined = []
        quarantined_each = 0
        for lot in self._expired_lots_with_stock(dc_id, sku_id, as_of_date):
            moved_each = lot["available_each"]
            self._ledger.record_internal(
                f"LOT:{lot['lot_id']}:QUARANTINE",
                available_bucket,
                LOSS_EXPIRED,
                sku_id,
                moved_each,
            )
            lot["available_each"] = 0
            lot["expired_each"] += moved_each
            quarantined.append(
                {"lot_id": lot["lot_id"], "quarantined_each": moved_each}
            )
            quarantined_each += moved_each

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_each,
            "lots": quarantined,
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _expired_lots_with_stock(self, dc_id, sku_id, as_of_date):
        """Expired lots still holding available stock, sorted by lot id."""
        return sorted(
            (
                lot
                for lot in self._lots.lots_for(dc_id, sku_id)
                if lot["available_each"] > 0 and is_expired(lot, as_of_date)
            ),
            key=lambda lot: lot["lot_id"],
        )

    def _plan_fefo(self, dc_id, sku_id, quantity_each, as_of_date):
        """Allocate ``quantity_each`` across eligible lots, earliest expiry first."""
        plan = []
        remaining = quantity_each
        for lot in self._lots.live_lots(dc_id, sku_id, as_of_date):
            if remaining == 0:
                break
            allocated_each = min(lot["available_each"], remaining)
            plan.append((lot, allocated_each))
            remaining -= allocated_each
        if remaining > 0:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"eligible lot stock at dc '{dc_id}' for sku '{sku_id}' is short "
                f"by {remaining} each",
            )
        return plan
