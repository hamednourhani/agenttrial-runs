"""Priority fair-share allocation of scarce DC stock across stores.

Allocation is deterministic and integral (whole EACH): when stock is scarce,
the pool is rationed proportionally to tier weights, and any leftover single
units are handed out in ``(-tier_weight, store_id)`` order.
"""

from copy import deepcopy

from .clock import resolve_ttl_days
from .constants import TIER_WEIGHTS, dc_available_bucket, dc_reserved_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    NOT_FOUND,
    VALIDATION_ERROR,
)
from .validation import (
    optional_non_empty_str,
    require_non_empty_str,
    require_strict_int,
    require_unit,
)


class FairShareAllocator:
    """Tier-weighted fair-share rationing (one instance per system)."""

    def __init__(self, master, ledger, freeze_registry, clock):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry
        self._clock = clock
        self._allocations = {}

    # -------------------------------------------------------------- helpers
    def _parse_requests(self, raw_requests, sku):
        if not isinstance(raw_requests, list) or not raw_requests:
            raise ApiError(VALIDATION_ERROR, "requests must be a non-empty list")
        lines = []
        seen = set()
        for index, entry in enumerate(raw_requests):
            if not isinstance(entry, dict):
                raise ApiError(
                    VALIDATION_ERROR, "requests[{}] must be an object".format(index)
                )
            store_id = require_non_empty_str(entry, "store_id")
            store = self._master.require_store(store_id)
            quantity = require_strict_int(entry, "quantity", minimum=1)
            unit = require_unit(entry, "unit")
            supplier_id = optional_non_empty_str(entry, "supplier_id")
            if store_id in seen:
                raise ApiError(
                    VALIDATION_ERROR,
                    "duplicate store_id in requests: {}".format(store_id),
                )
            seen.add(store_id)
            lines.append(
                {
                    "store_id": store_id,
                    "tier": store["tier"],
                    "requested_each": self._master.quantity_each(
                        sku, quantity, unit, supplier_id
                    ),
                }
            )
        return lines

    @staticmethod
    def _ration(lines, available_units):
        """Return ``{store_id: allocated_units}`` for a scarce pool of units.

        All arithmetic happens in whole *units* (multiples of the SKU's
        ``order_multiple_each``), so allocation always lands on order multiples.
        """
        weights = {line["store_id"]: TIER_WEIGHTS[line["tier"]] for line in lines}
        needs = {line["store_id"]: line["requested_units"] for line in lines}
        allocated = {line["store_id"]: 0 for line in lines}
        remaining_pool = available_units if available_units > 0 else 0

        # --- whole-unit weighted rounds over currently unsatisfied stores
        while remaining_pool > 0:
            active = [sid for sid in allocated if needs[sid] > 0]
            if not active:
                break
            active_weight_sum = sum(weights[sid] for sid in active)
            if active_weight_sum <= 0:
                break
            grants = {}
            for sid in active:
                share = (remaining_pool * weights[sid]) // active_weight_sum
                if share > 0:
                    grants[sid] = min(share, needs[sid])
            granted = sum(grants.values())
            if granted == 0:
                break
            for sid, grant in grants.items():
                allocated[sid] += grant
                needs[sid] -= grant
            remaining_pool -= granted

        # --- leftover single units, highest priority / lowest store_id first
        priority_order = sorted(allocated, key=lambda sid: (-weights[sid], sid))
        while remaining_pool > 0:
            progressed = False
            for sid in priority_order:
                if remaining_pool <= 0:
                    break
                if needs[sid] > 0:
                    allocated[sid] += 1
                    needs[sid] -= 1
                    remaining_pool -= 1
                    progressed = True
            if not progressed:
                break
        return allocated

    # ----------------------------------------------------------- operations
    def allocate_fair_share(self, request):
        allocation_id = require_non_empty_str(request, "allocation_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")

        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        if allocation_id in self._allocations:
            raise ApiError(
                DUPLICATE_ID, "allocation already exists: {}".format(allocation_id)
            )
        if self._freeze.is_frozen(dc_id, sku_id):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for sku {}".format(dc_id, sku_id),
            )

        lines = self._parse_requests(request.get("requests"), sku)

        # --- store order rule: every request must land on an order multiple
        multiple = self._master.order_multiple_each(sku_id)
        for line in lines:
            if line["requested_each"] % multiple != 0:
                raise ApiError(
                    VALIDATION_ERROR,
                    "requested_each {} for store {} must be a multiple of "
                    "order_multiple_each {}".format(
                        line["requested_each"], line["store_id"], multiple
                    ),
                )

        available_bucket = dc_available_bucket(dc_id)
        available_each = self._ledger.balance(available_bucket, sku_id)
        total_requested = sum(line["requested_each"] for line in lines)

        if total_requested <= available_each:
            allocated = {
                line["store_id"]: line["requested_each"] for line in lines
            }
        else:
            # --- ration in whole order-multiple units; leftover < mult stays put
            pool_units = available_each // multiple
            unit_lines = [
                {
                    "store_id": line["store_id"],
                    "tier": line["tier"],
                    "requested_units": line["requested_each"] // multiple,
                }
                for line in lines
            ]
            allocated_units = self._ration(unit_lines, pool_units)
            allocated = {
                store_id: allocated_units[store_id] * multiple
                for store_id in allocated_units
            }

        expires_at = resolve_ttl_days(request, self._clock)

        # --- move the granted stock from AVAILABLE into RESERVED
        reserved_bucket = dc_reserved_bucket(dc_id)
        for line in lines:
            granted = allocated[line["store_id"]]
            if granted > 0:
                movement_id = self._ledger.unique_movement_id(
                    "ALLOC:{}:{}".format(allocation_id, line["store_id"])
                )
                self._ledger.record(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    sku_id,
                    granted,
                )

        allocations = [
            {
                "store_id": line["store_id"],
                "tier": line["tier"],
                "requested_each": line["requested_each"],
                "allocated_each": allocated[line["store_id"]],
            }
            for line in lines
        ]
        data = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": sum(item["allocated_each"] for item in allocations),
            "allocations": allocations,
        }
        self._allocations[allocation_id] = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": "ACTIVE",
            "expires_at": expires_at,
            "allocations": deepcopy(allocations),
            "total_allocated_each": data["total_allocated_each"],
        }
        return deepcopy(data)

    # ------------------------------------------------- allocation lifecycle
    def all_records(self):
        """Live internal allocation records (one per allocation id)."""
        return list(self._allocations.values())

    def allocation_record(self, allocation_id):
        return self._allocations.get(allocation_id)

    def release_record(self, record, status):
        """Move reserved stock back to AVAILABLE and set ``record`` status."""
        allocation_id = record["allocation_id"]
        dc_id = record["dc_id"]
        sku_id = record["sku_id"]
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        rows = [
            row
            for row in record.get("allocations", [])
            if row.get("allocated_each", 0) > 0
        ]
        total = sum(row["allocated_each"] for row in rows)
        if total > 0 and self._ledger.balance(reserved_bucket, sku_id) < total:
            raise ApiError(
                INSUFFICIENT_STOCK,
                "insufficient reserved stock for sku {} in dc {} (have {}, need {})".format(
                    sku_id,
                    dc_id,
                    self._ledger.balance(reserved_bucket, sku_id),
                    total,
                ),
            )
        released = 0
        for row in rows:
            quantity_each = row["allocated_each"]
            movement_id = self._ledger.unique_movement_id(
                "ALLOC-RELEASE:{}:{}".format(allocation_id, row["store_id"])
            )
            self._ledger.record(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                quantity_each,
            )
            released += quantity_each
        record["status"] = status
        return released

    def release_allocation(self, request):
        allocation_id = require_non_empty_str(request, "allocation_id")
        record = self._allocations.get(allocation_id)
        if record is None:
            raise ApiError(NOT_FOUND, "unknown allocation: {}".format(allocation_id))
        if record.get("status") != "ACTIVE":
            raise ApiError(
                INVALID_STATE,
                "allocation {} is not active (status {})".format(
                    allocation_id, record.get("status")
                ),
            )
        released = self.release_record(record, "RELEASED")
        return {
            "allocation_id": allocation_id,
            "dc_id": record["dc_id"],
            "sku_id": record["sku_id"],
            "released_each": released,
            "status": "RELEASED",
        }
