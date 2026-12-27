"""Batch / FEFO lot tracking for DC inventory.

Lots carry their own ``available_each`` / ``reserved_each`` / ``expired_each``
counters; every lot-driven stock move also appends a ledger movement so the
ledger remains the system of record for balances.
"""

from .errors import DomainError
from .ledger import EXTERNAL_VENDOR, dc_available, dc_reserved
from .orders import RESERVED
from .validation import (
    optional_supplier_id,
    optional_ttl_expiry,
    require_date,
    require_int,
    require_positive_int,
    require_str,
    require_unit,
    resolve_as_of_date,
)

LOSS_EXPIRED = "LOSS:EXPIRED"


def _copy_lot(lot):
    return {
        "lot_id": lot["lot_id"],
        "dc_id": lot["dc_id"],
        "sku_id": lot["sku_id"],
        "expiry_date": lot["expiry_date"],
        "available_each": lot["available_each"],
        "reserved_each": lot["reserved_each"],
        "expired_each": lot["expired_each"],
    }


class LotService:
    """Expiry-aware lot registry with FEFO reservation and quarantine."""

    def __init__(
        self, master, ledger, reconciliation, orders, clock=None, outbox=None
    ):
        self.master = master
        self.ledger = ledger
        self.reconciliation = reconciliation
        self.orders = orders
        self.clock = clock
        self.outbox = outbox
        self.lots = {}

    # ------------------------------------------------------------------
    # internal helpers used by the ATP query
    # ------------------------------------------------------------------
    def lots_for(self, dc_id, sku_id):
        """Return the lot records held at ``(dc_id, sku_id)``."""
        return [
            lot
            for lot in self.lots.values()
            if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
        ]

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def receive_lot(self, request):
        lot_id = require_str(request, "lot_id")
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)
        expiry_date = require_date(request, "expiry_date")
        supplier_id = optional_supplier_id(request)

        if lot_id in self.lots:
            raise DomainError("DUPLICATE", f"lot_id already exists: {lot_id}")
        self.master.get_dc(dc_id)
        sku = self.master.get_sku(sku_id)
        if self.reconciliation.is_frozen(dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN", f"sku {sku_id} is frozen at {dc_id}"
            )

        quantity_each = self.master.to_each(
            sku, quantity, unit, supplier_id=supplier_id
        )
        movement_id = self.ledger.next_movement_id(f"LOT:{lot_id}")
        self.ledger.apply(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available(dc_id),
            sku_id,
            quantity_each,
        )

        lot = {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": quantity_each,
            "reserved_each": 0,
            "expired_each": 0,
        }
        self.lots[lot_id] = lot
        return _copy_lot(lot)

    def reserve_fefo_po(self, request):
        po_id = require_str(request, "po_id")
        store_id = require_str(request, "store_id")
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        quantity = require_positive_int(request, "quantity")
        unit = require_unit(request)
        unit_price = require_int(request, "unit_price", minimum=0)
        as_of_date = resolve_as_of_date(request, self.clock)
        expires_at = optional_ttl_expiry(request, self.clock)
        requested_supplier_id = optional_supplier_id(request)

        if po_id in self.orders.pos:
            raise DomainError("DUPLICATE", f"po_id already exists: {po_id}")
        self.master.get_store(store_id)
        self.master.get_dc(dc_id)
        sku = self.master.get_sku(sku_id)
        if self.reconciliation.is_frozen(dc_id, sku_id):
            raise DomainError(
                "LOCATION_FROZEN", f"sku {sku_id} is frozen at {dc_id}"
            )

        quantity_each = self.master.to_each(
            sku, quantity, unit, supplier_id=requested_supplier_id
        )
        supplier_id = requested_supplier_id or sku["supplier_id"]
        mult = self.master.get_order_multiple(sku_id)
        if quantity_each % mult != 0:
            raise DomainError(
                "VALIDATION_ERROR",
                f"quantity_each {quantity_each} for {sku_id} must be a "
                f"multiple of {mult}",
            )
        total_cost = quantity_each * unit_price

        # Credit invariant: charge the (store, supplier) bucket.
        charges = {supplier_id: total_cost}
        self.master.credit.check(store_id, charges)

        # Lot invariant: only non-expired lots with stock, FEFO ordering.
        candidates = sorted(
            (
                lot
                for lot in self.lots_for(dc_id, sku_id)
                if lot["available_each"] > 0 and lot["expiry_date"] > as_of_date
            ),
            key=lambda lot: (lot["expiry_date"], lot["lot_id"]),
        )

        # Plan the whole allocation before mutating anything (atomicity).
        plan = []
        remaining = quantity_each
        for lot in candidates:
            if remaining <= 0:
                break
            take = min(lot["available_each"], remaining)
            plan.append((lot, take))
            remaining -= take
        if remaining > 0:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"insufficient eligible lot stock for {sku_id} in {dc_id}",
            )

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        lot_allocations = []
        for lot, take in plan:
            lot["available_each"] -= take
            lot["reserved_each"] += take
            movement_id = self.ledger.next_movement_id(f"PO:{po_id}")
            self.ledger.apply(
                movement_id, available_bucket, reserved_bucket, sku_id, take
            )
            lot_allocations.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": take,
                }
            )

        self.master.credit.charge(store_id, charges)
        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": RESERVED,
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
            "unit_price": unit_price,
            "expires_at": expires_at,
            "lot_allocations": lot_allocations,
            "sku_suppliers": {sku_id: {supplier_id: quantity_each}},
            "credit_charges": dict(charges),
        }
        self.orders.pos[po_id] = po
        if self.outbox is not None:
            self.outbox.append(
                "PO_RESERVED",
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
            "status": RESERVED,
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": lot_allocations,
        }

    def quarantine_expired_lots(self, request):
        dc_id = require_str(request, "dc_id")
        sku_id = require_str(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self.clock)

        self.master.get_dc(dc_id)
        self.master.get_sku(sku_id)

        expired_lots = sorted(
            (
                lot
                for lot in self.lots_for(dc_id, sku_id)
                if lot["expiry_date"] <= as_of_date and lot["available_each"] > 0
            ),
            key=lambda lot: lot["lot_id"],
        )

        available_bucket = dc_available(dc_id)
        quarantined_total = 0
        quarantined_lots = []
        for lot in expired_lots:
            moved = lot["available_each"]
            movement_id = self.ledger.next_movement_id(
                f"LOT:{lot['lot_id']}:EXPIRED"
            )
            self.ledger.apply(
                movement_id, available_bucket, LOSS_EXPIRED, sku_id, moved
            )
            lot["available_each"] = 0
            lot["expired_each"] += moved
            quarantined_total += moved
            quarantined_lots.append(
                {"lot_id": lot["lot_id"], "quarantined_each": moved}
            )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_total,
            "lots": quarantined_lots,
        }
