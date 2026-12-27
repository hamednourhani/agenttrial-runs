"""Lot-level expiry tracking and First-Expired-First-Out (FEFO) reservation.

Lots track DC inventory at ``(dc_id, sku_id)`` granularity with an expiry date.
A lot is *expired* on ``as_of_date`` iff ``expiry_date <= as_of_date`` and
*eligible* for reservation iff ``expiry_date > as_of_date``.  Expired stock is
quarantined into the ``LOSS:EXPIRED`` bucket.

Every lot state change is mirrored by an append-only ledger movement so the
bucket balances and the lot ledger can never drift apart.
"""

from .clock import resolve_as_of_date, resolve_ttl_days
from .constants import (
    EXTERNAL_VENDOR,
    LOSS_EXPIRED,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    VALIDATION_ERROR,
)
from .outbox import PO_RESERVED
from .validation import (
    optional_non_empty_str,
    require_iso_date,
    require_non_empty_str,
    require_strict_int,
    require_unit,
)


class LotRegistry:
    """In-memory registry of tracked lots keyed by unique ``lot_id``."""

    def __init__(self):
        self._lots = {}

    # -------------------------------------------------------------- lookups
    def exists(self, lot_id):
        return lot_id in self._lots

    def get(self, lot_id):
        return self._lots.get(lot_id)

    def lots_for(self, dc_id, sku_id):
        """Live lot dicts at ``(dc_id, sku_id)`` (mutation-safe internal view)."""
        return [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
        ]

    def add(self, lot):
        self._lots[lot["lot_id"]] = lot
        return lot


class LotsEngine:
    """Lot intake, FEFO reservation and expiry quarantine (per system instance)."""

    def __init__(
        self,
        master,
        ledger,
        freeze_registry,
        replenishment,
        lot_registry,
        clock,
        credit,
        outbox,
    ):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry
        self._replenishment = replenishment
        self._lots = lot_registry
        self._clock = clock
        self._credit = credit
        self._outbox = outbox

    # ----------------------------------------------------------- operations
    def receive_lot(self, request):
        lot_id = require_non_empty_str(request, "lot_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")
        supplier_id = optional_non_empty_str(request, "supplier_id")
        expiry_date = require_iso_date(request, "expiry_date")

        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        if self._lots.exists(lot_id):
            raise ApiError(DUPLICATE_ID, "lot already exists: {}".format(lot_id))
        if self._freeze.is_frozen(dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(dc_id, sku_id),
            )

        quantity_each = self._master.quantity_each(sku, quantity, unit, supplier_id)
        movement_id = self._ledger.unique_movement_id("LOT:{}".format(lot_id))
        self._ledger.record(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available_bucket(dc_id),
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
        self._lots.add(lot)
        return {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": quantity_each,
            "reserved_each": 0,
            "expired_each": 0,
        }

    def reserve_fefo_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        store_id = require_non_empty_str(request, "store_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", minimum=1)
        unit = require_unit(request, "unit")
        unit_price = require_strict_int(request, "unit_price", minimum=0)
        supplier_id = optional_non_empty_str(request, "supplier_id")
        as_of_date = resolve_as_of_date(request, self._clock)
        expires_at = resolve_ttl_days(request, self._clock)

        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        if self._replenishment.po_exists(po_id):
            raise ApiError(DUPLICATE_ID, "po already exists: {}".format(po_id))
        if self._freeze.is_frozen(dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(dc_id, sku_id),
            )

        quantity_each = self._master.quantity_each(sku, quantity, unit, supplier_id)
        supplier = self._master.line_supplier_id(sku, supplier_id)
        order_multiple = self._master.order_multiple_each(sku_id)
        if quantity_each % order_multiple != 0:
            raise ApiError(
                VALIDATION_ERROR,
                "quantity_each {} for sku {} must be a multiple of "
                "order_multiple_each {}".format(quantity_each, sku_id, order_multiple),
            )
        total_cost = quantity_each * unit_price

        # --- credit invariant (checked before any state change)
        self._credit.require_headroom(store_id, supplier, total_cost)

        # --- lot invariant: FEFO over eligible (non-expired) lots only
        eligible = sorted(
            (
                lot
                for lot in self._lots.lots_for(dc_id, sku_id)
                if lot["available_each"] > 0 and lot["expiry_date"] > as_of_date
            ),
            key=lambda lot: (lot["expiry_date"], lot["lot_id"]),
        )
        plan = []
        remaining = quantity_each
        for lot in eligible:
            if remaining <= 0:
                break
            take = min(lot["available_each"], remaining)
            plan.append((lot, take))
            remaining -= take
        if remaining > 0:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient eligible lot stock for sku {} in dc {} on {} "
                "(short by {} each)".format(sku_id, dc_id, as_of_date, remaining),
            )

        # --- ledger sanity: the AVAILABLE bucket must back the allocation
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        if self._ledger.balance(available_bucket, sku_id) < quantity_each:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient available stock for sku {} in dc {} (have {}, need {})".format(
                    sku_id, dc_id, self._ledger.balance(available_bucket, sku_id), quantity_each
                ),
            )

        # --- commit: lot consumption + one ledger movement per consumed lot
        for lot, take in plan:
            movement_id = self._ledger.unique_movement_id(
                "FEFO:{}:{}".format(po_id, lot["lot_id"])
            )
            self._ledger.record(
                movement_id, available_bucket, reserved_bucket, sku_id, take
            )
            lot["available_each"] -= take
            lot["reserved_each"] += take

        lot_allocations = [
            {
                "lot_id": lot["lot_id"],
                "expiry_date": lot["expiry_date"],
                "quantity_each": take,
            }
            for lot, take in plan
        ]

        self._credit.charge(store_id, supplier, total_cost)
        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._replenishment.put_po(po)
        self._replenishment.record_po_charge(
            po_id,
            {supplier: total_cost},
            {sku_id: [(supplier, quantity_each)]},
        )
        self._replenishment.set_lot_allocations(po_id, lot_allocations)
        self._replenishment.set_po_expires_at(po_id, expires_at)
        self._replenishment.record_unit_price(po_id, unit_price)
        self._outbox.append(
            PO_RESERVED,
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
            "status": "RESERVED",
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": [dict(row) for row in lot_allocations],
        }

    def quarantine_expired_lots(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        as_of_date = resolve_as_of_date(request, self._clock)

        self._master.require_dc(dc_id)
        self._master.require_sku(sku_id)

        expired = sorted(
            (
                lot
                for lot in self._lots.lots_for(dc_id, sku_id)
                if lot["available_each"] > 0 and lot["expiry_date"] <= as_of_date
            ),
            key=lambda lot: lot["lot_id"],
        )

        total_quarantined = sum(lot["available_each"] for lot in expired)
        available_bucket = dc_available_bucket(dc_id)
        if (
            total_quarantined > 0
            and self._ledger.balance(available_bucket, sku_id) < total_quarantined
        ):
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient available stock to quarantine for sku {} in dc {} "
                "(have {}, need {})".format(
                    sku_id,
                    dc_id,
                    self._ledger.balance(available_bucket, sku_id),
                    total_quarantined,
                ),
            )

        quarantined_lots = []
        for lot in expired:
            moved = lot["available_each"]
            movement_id = self._ledger.unique_movement_id(
                "QUARANTINE:{}".format(lot["lot_id"])
            )
            self._ledger.record(
                movement_id, available_bucket, LOSS_EXPIRED, sku_id, moved
            )
            lot["available_each"] = 0
            lot["expired_each"] += moved
            quarantined_lots.append(
                {"lot_id": lot["lot_id"], "quarantined_each": moved}
            )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": total_quarantined,
            "lots": quarantined_lots,
        }
