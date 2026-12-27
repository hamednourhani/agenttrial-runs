"""Store replenishment Purchase Order (PO) submission engine."""

from copy import deepcopy

from .clock import resolve_ttl_days
from .constants import dc_available_bucket, dc_reserved_bucket
from .errors import (
    ApiError,
    DUPLICATE_ID,
    INSUFFICIENT_STOCK,
    INVALID_STATE,
    NOT_FOUND,
    VALIDATION_ERROR,
)
from .outbox import PO_RESERVED, po_event
from .validation import (
    check_non_empty_str,
    optional_non_empty_str,
    require_non_empty_str,
    require_strict_int,
    require_unit,
)


class ReplenishmentEngine:
    def __init__(
        self, master, ledger, freeze_registry, affinity_router, clock, credit, outbox
    ):
        self._master = master
        self._ledger = ledger
        self._freeze = freeze_registry
        self._router = affinity_router
        self._clock = clock
        self._credit = credit
        self._outbox = outbox
        self._pos = {}
        self._unit_prices = {}
        # Side metadata kept out of the public PO shape.
        self._po_expiries = {}
        self._lot_allocations = {}
        # Per-supplier credit attribution: which buckets a PO charged and how
        # its lines split across suppliers.
        self._po_charged = {}
        self._po_line_suppliers = {}

    # --------------------------------------------------------------- helpers
    def require_po(self, po_id):
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po: {}".format(po_id))
        return po

    # ----------------------------------------------------------- unit prices
    def record_unit_price(self, po_id, unit_price):
        """Remember the unit price a PO (or child PO) was created with."""
        if type(unit_price) is int:
            self._unit_prices[po_id] = unit_price
        return unit_price

    def unit_price_for(self, po_id):
        """Resolve the per-EACH unit price of a PO (``0`` when unknowable)."""
        price = self._unit_prices.get(po_id)
        if price is not None:
            return price
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError(NOT_FOUND, "unknown po: {}".format(po_id))
        total_each = sum(line.get("quantity_each", 0) for line in po.get("lines", []))
        total_cost = po.get("total_cost", 0)
        if total_each > 0 and total_cost % total_each == 0:
            return total_cost // total_each
        return 0

    def po_exists(self, po_id):
        return po_id in self._pos

    def put_po(self, po):
        """Store a fully-formed PO (used by FEFO lot reservation)."""
        self._pos[po["po_id"]] = po
        return po

    # ------------------------------------------------ side metadata (TTL/lots)
    def set_po_expires_at(self, po_id, expires_at):
        """Remember a PO's reservation expiry (never part of the PO shape)."""
        if expires_at is not None:
            self._po_expiries[po_id] = expires_at
        return expires_at

    def po_expires_at(self, po_id):
        return self._po_expiries.get(po_id)

    def set_lot_allocations(self, po_id, rows):
        self._lot_allocations[po_id] = [dict(row) for row in rows]
        return self._lot_allocations[po_id]

    def lot_allocations_for(self, po_id):
        return self._lot_allocations.get(po_id) or []

    def all_pos(self):
        """Read-only view of every stored PO (root and child)."""
        return list(self._pos.values())

    # -------------------------------------------- per-supplier attribution
    def record_po_charge(self, po_id, costs, line_suppliers=None):
        """Remember which supplier buckets a PO charged (and its line split)."""
        self._po_charged[po_id] = {
            supplier_id: cost for supplier_id, cost in costs.items() if cost
        }
        if line_suppliers is not None:
            self.set_po_line_suppliers(po_id, line_suppliers)
        return self._po_charged[po_id]

    def add_po_charge(self, po_id, costs):
        """Accumulate an incremental charge (cross-dock staging) on a PO."""
        charged = self._po_charged.setdefault(po_id, {})
        for supplier_id, cost in costs.items():
            if not cost:
                continue
            charged[supplier_id] = charged.get(supplier_id, 0) + cost
        return charged

    def po_charge(self, po_id):
        """Copy of ``{supplier_id: charged cost}`` for a PO."""
        return dict(self._po_charged.get(po_id) or {})

    def set_po_line_suppliers(self, po_id, line_suppliers):
        """Record ``{sku_id: [(supplier_id, quantity_each), ...]}`` for a PO."""
        self._po_line_suppliers[po_id] = {
            sku_id: list(entries)
            for sku_id, entries in line_suppliers.items()
            if entries
        }
        return self._po_line_suppliers[po_id]

    def po_line_suppliers(self, po_id):
        """Copy of ``{sku_id: [(supplier_id, quantity_each), ...]}`` for a PO."""
        return {
            sku_id: list(entries)
            for sku_id, entries in (self._po_line_suppliers.get(po_id) or {}).items()
        }

    @staticmethod
    def supplier_quantities(line_suppliers):
        """Total EACH per supplier for a ``{sku: [(supplier, each)]}`` map."""
        quantities = {}
        for entries in line_suppliers.values():
            for supplier_id, quantity_each in entries:
                if quantity_each <= 0:
                    continue
                quantities[supplier_id] = (
                    quantities.get(supplier_id, 0) + quantity_each
                )
        return quantities

    @staticmethod
    def supplier_costs(line_suppliers, unit_price):
        """Cost per supplier bucket for a ``{sku: [(supplier, each)]}`` map."""
        costs = {}
        for supplier_id, quantity_each in ReplenishmentEngine.supplier_quantities(
            line_suppliers
        ).items():
            costs[supplier_id] = quantity_each * unit_price
        return costs

    @staticmethod
    def allocate_across_suppliers(entries, quantity_each):
        """Split ``quantity_each`` over ordered ``(supplier_id, each)`` entries."""
        remaining = quantity_each
        taken = []
        for supplier_id, available in entries:
            if remaining <= 0:
                break
            take = min(available, remaining)
            if take > 0:
                taken.append((supplier_id, take))
            remaining -= take
        return taken, remaining

    @staticmethod
    def subtract_suppliers(entries, taken):
        """Ordered ``(supplier_id, each)`` entries left after removing ``taken``."""
        left = {}
        for supplier_id, quantity_each in entries:
            left[supplier_id] = left.get(supplier_id, 0) + quantity_each
        for supplier_id, quantity_each in taken:
            left[supplier_id] = left.get(supplier_id, 0) - quantity_each
        return [
            (supplier_id, left[supplier_id])
            for supplier_id, _quantity in entries
            if left.get(supplier_id, 0) > 0
        ]

    def parse_lines_detailed(self, raw_lines):
        """Validate PO lines -> ``(aggregated, {sku: [(supplier, each)]})``."""
        if not isinstance(raw_lines, list) or not raw_lines:
            raise ApiError(VALIDATION_ERROR, "lines must be a non-empty list")
        aggregated = {}
        line_suppliers = {}
        for index, line in enumerate(raw_lines):
            if not isinstance(line, dict):
                raise ApiError(VALIDATION_ERROR, "line {} must be an object".format(index))
            sku_id = require_non_empty_str(line, "sku_id")
            quantity = require_strict_int(line, "quantity", minimum=1)
            unit = require_unit(line, "unit")
            supplier_id = optional_non_empty_str(line, "supplier_id")
            sku = self._master.require_sku(sku_id)
            quantity_each = self._master.quantity_each(
                sku, quantity, unit, supplier_id
            )
            supplier = self._master.line_supplier_id(sku, supplier_id)
            aggregated[sku_id] = aggregated.get(sku_id, 0) + quantity_each
            entries = line_suppliers.setdefault(sku_id, [])
            for position, (existing, existing_each) in enumerate(entries):
                if existing == supplier:
                    entries[position] = (existing, existing_each + quantity_each)
                    break
            else:
                entries.append((supplier, quantity_each))
        return aggregated, line_suppliers

    def parse_lines(self, raw_lines):
        return self.parse_lines_detailed(raw_lines)[0]

    def default_supplier_entries(self, sku_id, quantity_each):
        """Fallback supplier attribution: the SKU's default registered supplier."""
        sku = self._master.require_sku(sku_id)
        return [(sku["supplier_id"], quantity_each)]

    def _enforce_order_multiples(self, aggregated):
        """Every aggregated SKU quantity must honour its ``order_multiple_each``."""
        for sku_id, quantity_each in aggregated.items():
            multiple = self._master.order_multiple_each(sku_id)
            if quantity_each % multiple != 0:
                raise ApiError(
                    VALIDATION_ERROR,
                    "quantity_each {} for sku {} must be a multiple of "
                    "order_multiple_each {}".format(quantity_each, sku_id, multiple),
                )

    def _immediate_quantity(self, sku_id, requested_each, available_each):
        """Reservable quantity, floored to the SKU's ``order_multiple_each``."""
        multiple = self._master.order_multiple_each(sku_id)
        immediate = min(max(0, available_each), requested_each)
        return (immediate // multiple) * multiple

    def _skus_frozen(self, dc_id, sku_ids):
        return any(self._freeze.is_frozen(dc_id, sku_id) for sku_id in sku_ids)

    def _select_fulfill_dc(self, priority, aggregated):
        """First DC with no frozen SKU that can fulfil every line in full."""
        saw_non_frozen = False
        for dc_id in priority:
            if self._skus_frozen(dc_id, aggregated):
                continue
            saw_non_frozen = True
            available_bucket = dc_available_bucket(dc_id)
            if all(
                self._ledger.balance(available_bucket, sku_id) >= quantity_each
                for sku_id, quantity_each in aggregated.items()
            ):
                return dc_id, saw_non_frozen
        return None, saw_non_frozen

    def _select_split_dc(self, priority, aggregated):
        """Non-frozen DC that can immediately fulfil the largest total Each."""
        best_dc = None
        best_total = -1
        for dc_id in priority:
            if self._skus_frozen(dc_id, aggregated):
                continue
            available_bucket = dc_available_bucket(dc_id)
            total = 0
            for sku_id, quantity_each in aggregated.items():
                available = self._ledger.balance(available_bucket, sku_id)
                total += self._immediate_quantity(sku_id, quantity_each, available)
            if total > best_total:
                best_dc = dc_id
                best_total = total
        return best_dc

    def _reserve(self, po_id, dc_id, lines):
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        for line in lines:
            movement_id = self._ledger.unique_movement_id(
                "PO:{}:{}".format(po_id, line["sku_id"])
            )
            self._ledger.record(
                movement_id,
                available_bucket,
                reserved_bucket,
                line["sku_id"],
                line["quantity_each"],
            )

    # ------------------------------------------------------------ operations
    def submit_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        store_id = require_non_empty_str(request, "store_id")
        raw_dc_id = request.get("dc_id")
        dc_id = None
        if raw_dc_id is not None:
            dc_id = check_non_empty_str(raw_dc_id, "dc_id")
        unit_price = require_strict_int(request, "unit_price", minimum=0)
        allow_split = request.get("allow_split", False)
        if type(allow_split) is not bool:
            raise ApiError(VALIDATION_ERROR, "allow_split must be a boolean")
        raw_lines = request.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            raise ApiError(VALIDATION_ERROR, "lines must be a non-empty list")

        self._master.require_store(store_id)
        if dc_id is not None:
            self._master.require_dc(dc_id)
        if self.po_exists(po_id):
            raise ApiError(DUPLICATE_ID, "po already exists: {}".format(po_id))

        # --- validate and aggregate lines (first-seen SKU order preserved)
        aggregated, line_suppliers = self.parse_lines_detailed(raw_lines)
        # --- store order rule: aggregated quantities must honour order multiples
        self._enforce_order_multiples(aggregated)

        # --- resolve the target DC (explicit or via store affinity)
        chosen_dc = dc_id
        if chosen_dc is None:
            priority = self._router.priority_for(store_id)
            if not priority:
                raise ApiError(
                    VALIDATION_ERROR,
                    "store {} has no dc affinity configured".format(store_id),
                )
            if allow_split:
                chosen_dc = self._select_split_dc(priority, aggregated)
                if chosen_dc is None:
                    raise ApiError(
                        INVALID_STATE,
                        "no eligible non-frozen dc for store {}".format(store_id),
                    )
            else:
                chosen_dc, saw_non_frozen = self._select_fulfill_dc(priority, aggregated)
                if chosen_dc is None:
                    if saw_non_frozen:
                        raise ApiError(
                            INSUFFICIENT_STOCK,
                            "no affinity dc can fulfil all lines for store {}".format(store_id),
                        )
                    raise ApiError(
                        INVALID_STATE,
                        "all affinity dcs are frozen for store {}".format(store_id),
                    )

        # --- freeze invariant: reject if any PO SKU is frozen at the chosen DC
        if self._skus_frozen(chosen_dc, aggregated):
            raise ApiError(
                INVALID_STATE,
                "dc {} is frozen for one or more skus on po {}".format(chosen_dc, po_id),
            )

        total_each = sum(aggregated.values())
        total_cost = total_each * unit_price

        # --- credit invariant: the full requested cost is checked per touched
        # supplier bucket, atomically, before any state change (even when
        # ``allow_split`` will only charge the immediately reserved portion).
        supplier_costs = self.supplier_costs(line_suppliers, unit_price)
        self._credit.require_headroom_costs(store_id, supplier_costs)

        expires_at = resolve_ttl_days(request, self._clock)

        if not allow_split:
            po = self._commit_single_reserved(
                po_id,
                store_id,
                chosen_dc,
                aggregated,
                total_cost,
                expires_at,
                line_suppliers=line_suppliers,
                unit_price=unit_price,
            )
            self.record_unit_price(po_id, unit_price)
            po_event(
                self._outbox,
                PO_RESERVED,
                self._pos[po_id],
                total_each,
                total_cost,
            )
            return po
        po = self._commit_split(
            po_id,
            store_id,
            chosen_dc,
            aggregated,
            unit_price,
            expires_at,
            line_suppliers=line_suppliers,
        )
        self.record_unit_price(po_id, unit_price)
        for suffix in ("-A", "-B"):
            child_id = "{}{}".format(po_id, suffix)
            if self.po_exists(child_id):
                self.record_unit_price(child_id, unit_price)
        # --- outbox: the PO that actually reserved stock is the ``-A`` child
        # on a partial split, the root itself when everything was reserved,
        # and an empty (0 qty / 0 cost) reservation when fully backordered.
        if po["status"] == "SPLIT":
            child_a = self._pos["{}-A".format(po_id)]
            reserved_each = sum(
                line["quantity_each"] for line in child_a.get("lines", [])
            )
            po_event(
                self._outbox,
                PO_RESERVED,
                child_a,
                reserved_each,
                child_a.get("total_cost", 0),
            )
        elif po["status"] == "RESERVED":
            reserved = self._pos[po_id]
            reserved_each = sum(
                line["quantity_each"] for line in reserved.get("lines", [])
            )
            po_event(
                self._outbox,
                PO_RESERVED,
                reserved,
                reserved_each,
                reserved.get("total_cost", 0),
            )
        else:
            po_event(self._outbox, PO_RESERVED, self._pos[po_id], 0, 0)
        return po

    def _commit_single_reserved(
        self,
        po_id,
        store_id,
        dc_id,
        aggregated,
        total_cost,
        expires_at=None,
        line_suppliers=None,
        unit_price=0,
    ):
        available_bucket = dc_available_bucket(dc_id)
        for sku_id, quantity_each in aggregated.items():
            available = self._ledger.balance(available_bucket, sku_id)
            if available < quantity_each:
                raise ApiError(
                    INSUFFICIENT_STOCK,
                    "insufficient available stock for sku {} in dc {} (have {}, need {})".format(
                        sku_id, dc_id, available, quantity_each
                    ),
                )
        if line_suppliers is None:
            line_suppliers = {
                sku_id: self.default_supplier_entries(sku_id, quantity_each)
                for sku_id, quantity_each in aggregated.items()
            }
        lines = [
            {"sku_id": sku_id, "quantity_each": quantity_each}
            for sku_id, quantity_each in aggregated.items()
        ]
        self._reserve(po_id, dc_id, lines)
        costs = self.supplier_costs(line_suppliers, unit_price)
        self._credit.charge_costs(store_id, costs)
        self.record_po_charge(po_id, costs, line_suppliers)
        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": lines,
        }
        self._pos[po_id] = po
        self.set_po_expires_at(po_id, expires_at)
        return deepcopy(po)

    def _commit_split(
        self,
        po_id,
        store_id,
        dc_id,
        aggregated,
        unit_price,
        expires_at=None,
        line_suppliers=None,
    ):
        available_bucket = dc_available_bucket(dc_id)
        line_suppliers = line_suppliers or {}
        immediate_lines = []
        backorder_lines = []
        immediate_suppliers = {}
        backorder_suppliers = {}
        immediate_each = 0
        backorder_each = 0
        for sku_id, quantity_each in aggregated.items():
            entries = line_suppliers.get(sku_id) or self.default_supplier_entries(
                sku_id, quantity_each
            )
            available = self._ledger.balance(available_bucket, sku_id)
            immediate = self._immediate_quantity(sku_id, quantity_each, available)
            taken, _unallocated = self.allocate_across_suppliers(entries, immediate)
            shortfall = quantity_each - immediate
            if immediate > 0:
                immediate_lines.append({"sku_id": sku_id, "quantity_each": immediate})
                immediate_suppliers[sku_id] = taken
                immediate_each += immediate
            if shortfall > 0:
                backorder_lines.append({"sku_id": sku_id, "quantity_each": shortfall})
                backorder_suppliers[sku_id] = self.subtract_suppliers(entries, taken)
                backorder_each += shortfall

        full_lines = [
            {"sku_id": sku_id, "quantity_each": quantity_each}
            for sku_id, quantity_each in aggregated.items()
        ]
        immediate_cost = immediate_each * unit_price
        backorder_cost = backorder_each * unit_price

        # --- full availability: behave like a normal single reserved PO
        if backorder_each == 0:
            return self._commit_single_reserved(
                po_id,
                store_id,
                dc_id,
                aggregated,
                immediate_cost,
                expires_at,
                line_suppliers=line_suppliers
                or {
                    sku_id: self.default_supplier_entries(sku_id, quantity_each)
                    for sku_id, quantity_each in aggregated.items()
                },
                unit_price=unit_price,
            )

        # --- zero availability: single fully backordered PO, no side effects
        if immediate_each == 0:
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "BACKORDERED",
                "total_cost": 0,
                "lines": full_lines,
            }
            self._pos[po_id] = po
            self.record_po_charge(po_id, {}, backorder_suppliers)
            return deepcopy(po)

        # --- partial availability: deterministic split into child POs
        po_a_id = "{}-A".format(po_id)
        po_b_id = "{}-B".format(po_id)
        if self.po_exists(po_a_id) or self.po_exists(po_b_id):
            raise ApiError(DUPLICATE_ID, "child po already exists for: {}".format(po_id))

        self._reserve(po_a_id, dc_id, immediate_lines)
        costs_a = self.supplier_costs(immediate_suppliers, unit_price)
        self._credit.charge_costs(store_id, costs_a)

        child_a = {
            "po_id": po_a_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": immediate_cost,
            "lines": immediate_lines,
        }
        self.set_po_expires_at(po_a_id, expires_at)
        child_b = {
            "po_id": po_b_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "BACKORDERED",
            "total_cost": backorder_cost,
            "lines": backorder_lines,
        }
        root = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "SPLIT",
            "children": [po_a_id, po_b_id],
            "total_cost": immediate_cost,
            "lines": full_lines,
        }
        self._pos[po_a_id] = child_a
        self._pos[po_b_id] = child_b
        self._pos[po_id] = root
        self.record_po_charge(po_a_id, costs_a, immediate_suppliers)
        self.record_po_charge(po_b_id, {}, backorder_suppliers)
        self.record_po_charge(po_id, {}, line_suppliers)
        return deepcopy(root)

    def get_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        return deepcopy(self.require_po(po_id))
