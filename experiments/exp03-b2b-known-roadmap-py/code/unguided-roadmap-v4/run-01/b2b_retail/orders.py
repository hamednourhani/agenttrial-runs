"""Store replenishment purchase orders with credit, routing and splitting."""

from .errors import DomainError
from .ledger import dc_available, dc_reserved
from .validation import (
    optional_supplier_id,
    optional_ttl_expiry,
    require_int,
    require_positive_int,
    require_str,
    require_unit,
)

RESERVED = "RESERVED"
DISPATCHED = "DISPATCHED"
BACKORDERED = "BACKORDERED"
STAGED = "STAGED"
SPLIT = "SPLIT"
RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
DELIVERED = "DELIVERED"
DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
CANCELLED = "CANCELLED"
EXPIRED = "EXPIRED"
PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"


def spread_quantities(sku_suppliers, sku_quantities):
    """Distribute per-SKU EACH quantities across each SKU's suppliers.

    ``sku_suppliers`` maps ``sku_id -> {supplier_id: quantity_each}`` in
    first-seen order.  ``sku_quantities`` maps ``sku_id -> quantity_each`` to
    distribute.  Returns ``{supplier_id: quantity_each}``.
    """
    totals = {}
    for sku_id, breakdown in sku_suppliers.items():
        remaining = sku_quantities.get(sku_id, 0)
        if remaining <= 0:
            continue
        for supplier_id, quantity_each in breakdown.items():
            if remaining <= 0:
                break
            take = min(quantity_each, remaining)
            if take <= 0:
                continue
            totals[supplier_id] = totals.get(supplier_id, 0) + take
            remaining -= take
    return totals


def _subset_suppliers(sku_suppliers, sku_quantities):
    """Return the ``sku_suppliers`` breakdown consumed by ``sku_quantities``."""
    subset = {}
    for sku_id, target in sku_quantities.items():
        breakdown = sku_suppliers.get(sku_id) or {}
        remaining = target
        parts = {}
        for supplier_id, quantity_each in breakdown.items():
            if remaining <= 0:
                break
            take = min(quantity_each, remaining)
            if take <= 0:
                continue
            parts[supplier_id] = parts.get(supplier_id, 0) + take
            remaining -= take
        if parts:
            subset[sku_id] = parts
    return subset


def quantities_to_cost(quantities, unit_price):
    """Return ``{supplier_id: cost}`` for per-supplier EACH quantities."""
    return {
        supplier_id: quantity_each * unit_price
        for supplier_id, quantity_each in quantities.items()
        if quantity_each > 0
    }


def _copy_po(po):
    copy = {
        "po_id": po["po_id"],
        "store_id": po["store_id"],
        "dc_id": po["dc_id"],
        "status": po["status"],
        "total_cost": po["total_cost"],
        "lines": [
            {"sku_id": line["sku_id"], "quantity_each": line["quantity_each"]}
            for line in po["lines"]
        ],
    }
    if po.get("children") is not None:
        copy["children"] = list(po["children"])
    if po.get("staged_po_id") is not None:
        copy["staged_po_id"] = po["staged_po_id"]
    if po.get("remaining_backorder_each") is not None:
        copy["remaining_backorder_each"] = po["remaining_backorder_each"]
    return copy


class OrderBook:
    """Synchronous store replenishment PO submission and lookup."""

    def __init__(
        self, master, ledger, reconciliation, clock=None, outbox=None
    ):
        self.master = master
        self.ledger = ledger
        self.reconciliation = reconciliation
        self.clock = clock
        self.outbox = outbox
        self.pos = {}

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------
    def _emit_reserved(self, po, quantity_each, amount, entity_id=None):
        if self.outbox is None:
            return
        self.outbox.append_po(
            "PO_RESERVED",
            po,
            quantity_each,
            amount,
            entity_id=entity_id,
        )

    # ------------------------------------------------------------------
    # internal accessors used by downstream modules
    # ------------------------------------------------------------------
    def get_po_record(self, po_id):
        po = self.pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", f"unknown po_id: {po_id}")
        return po

    def set_status(self, po_id, status):
        po = self.get_po_record(po_id)
        po["status"] = status
        return po

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------
    def _is_frozen_any(self, dc_id, sku_ids):
        return any(self.reconciliation.is_frozen(dc_id, sku_id) for sku_id in sku_ids)

    def _can_fulfill_fully(self, dc_id, aggregated):
        for sku_id, requested_each in aggregated.items():
            if self.ledger.balance(dc_available(dc_id), sku_id) < requested_each:
                return False
        return True

    def _floor_immediate(self, sku_id, available, requested_each):
        """Return the largest order-multiple-respecting immediate quantity."""
        mult = self.master.get_order_multiple(sku_id)
        raw = min(max(0, available), requested_each)
        return (raw // mult) * mult

    def _immediate_fulfillable(self, dc_id, aggregated):
        total = 0
        for sku_id, requested_each in aggregated.items():
            available = self.ledger.balance(dc_available(dc_id), sku_id)
            total += self._floor_immediate(sku_id, available, requested_each)
        return total

    def _reserve(self, dc_id, po_id, lines):
        for line in lines:
            movement_id = self.ledger.next_movement_id(f"PO:{po_id}")
            self.ledger.apply(
                movement_id,
                dc_available(dc_id),
                dc_reserved(dc_id),
                line["sku_id"],
                line["quantity_each"],
            )

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def submit_po(self, request):
        po_id = require_str(request, "po_id")
        store_id = require_str(request, "store_id")
        unit_price = require_int(request, "unit_price", minimum=0)
        raw_lines = request.get("lines")

        allow_split = request.get("allow_split", False)
        if "allow_split" in request and type(allow_split) is not bool:
            raise DomainError("VALIDATION_ERROR", "allow_split must be a boolean")

        # Release 8 - optional reservation TTL.
        expires_at = optional_ttl_expiry(request, self.clock)

        if po_id in self.pos:
            raise DomainError("DUPLICATE", f"po_id already exists: {po_id}")
        self.master.get_store(store_id)

        if not isinstance(raw_lines, list) or not raw_lines:
            raise DomainError("VALIDATION_ERROR", "lines must be a non-empty list")

        # Aggregate repeated SKUs into a single line, preserving first-seen order.
        aggregated = {}
        sku_suppliers = {}
        for index, line in enumerate(raw_lines):
            if not isinstance(line, dict):
                raise DomainError(
                    "VALIDATION_ERROR", f"lines[{index}] must be an object"
                )
            sku_id = require_str(line, "sku_id", label=f"lines[{index}].sku_id")
            quantity = require_positive_int(
                line, "quantity", label=f"lines[{index}].quantity"
            )
            unit = require_unit(line, label=f"lines[{index}].unit")
            supplier_id = optional_supplier_id(
                line, label=f"lines[{index}].supplier_id"
            )
            sku = self.master.get_sku(sku_id)
            quantity_each = self.master.to_each(
                sku, quantity, unit, supplier_id=supplier_id
            )
            # Release 10 - a line's supplier is line.supplier_id when given,
            # otherwise the SKU's default registered supplier.
            effective_supplier = supplier_id or sku["supplier_id"]
            aggregated[sku_id] = aggregated.get(sku_id, 0) + quantity_each
            breakdown = sku_suppliers.setdefault(sku_id, {})
            breakdown[effective_supplier] = (
                breakdown.get(effective_supplier, 0) + quantity_each
            )

        # Order multiple invariant (applies atomically to every SKU's total).
        for sku_id, quantity_each in aggregated.items():
            mult = self.master.get_order_multiple(sku_id)
            if quantity_each % mult != 0:
                raise DomainError(
                    "VALIDATION_ERROR",
                    f"quantity_each {quantity_each} for {sku_id} must be a "
                    f"multiple of {mult}",
                )

        aggregated_lines = [
            {"sku_id": sku_id, "quantity_each": quantity_each}
            for sku_id, quantity_each in aggregated.items()
        ]
        total_requested_each = sum(aggregated.values())
        total_cost = total_requested_each * unit_price
        # Release 10 - cost summed separately per supplier.
        cost_by_supplier = quantities_to_cost(
            spread_quantities(sku_suppliers, aggregated), unit_price
        )

        # --------------------------------------------------------------
        # DC selection (explicit or affinity-routed)
        # --------------------------------------------------------------
        raw_dc = request.get("dc_id")
        if "dc_id" in request and raw_dc is not None:
            dc_id = require_str(request, "dc_id")
            self.master.get_dc(dc_id)
        else:
            affinity = self.master.get_store_affinity(store_id)
            if not affinity:
                raise DomainError(
                    "NO_AFFINITY",
                    f"store {store_id} has no DC affinity configured",
                )
            if allow_split:
                # Pick the non-frozen DC able to immediately fulfil the most EACH.
                chosen = None
                best_total = -1
                for candidate in affinity:
                    if self._is_frozen_any(candidate, aggregated):
                        continue
                    fulfillable = self._immediate_fulfillable(candidate, aggregated)
                    if fulfillable > best_total:
                        best_total = fulfillable
                        chosen = candidate
                if chosen is None:
                    raise DomainError(
                        "LOCATION_FROZEN",
                        "no eligible non-frozen DC available for order",
                    )
                dc_id = chosen
            else:
                chosen = None
                for candidate in affinity:
                    if self._is_frozen_any(candidate, aggregated):
                        continue
                    if self._can_fulfill_fully(candidate, aggregated):
                        chosen = candidate
                        break
                if chosen is None:
                    raise DomainError(
                        "INSUFFICIENT_STOCK",
                        "no eligible DC can fulfil the order",
                    )
                dc_id = chosen

        # Freeze invariant: any frozen SKU at the chosen DC rejects atomically.
        if self._is_frozen_any(dc_id, aggregated):
            raise DomainError(
                "LOCATION_FROZEN", f"sku location frozen at {dc_id}"
            )

        # Credit invariant: every touched (store, supplier) bucket must have
        # headroom for the full requested cost before anything is charged.
        self.master.credit.check(store_id, cost_by_supplier)

        # --------------------------------------------------------------
        # All-or-nothing reservation (no splitting)
        # --------------------------------------------------------------
        if not allow_split:
            for sku_id, quantity_each in aggregated.items():
                if self.ledger.balance(dc_available(dc_id), sku_id) < quantity_each:
                    raise DomainError(
                        "INSUFFICIENT_STOCK",
                        f"insufficient available stock for {sku_id} in {dc_id}",
                    )
            self._reserve(dc_id, po_id, aggregated_lines)
            self.master.credit.charge(store_id, cost_by_supplier)
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": RESERVED,
                "total_cost": total_cost,
                "lines": aggregated_lines,
                "unit_price": unit_price,
                "expires_at": expires_at,
                "sku_suppliers": sku_suppliers,
                "credit_charges": dict(cost_by_supplier),
            }
            self.pos[po_id] = po
            self._emit_reserved(po, total_requested_each, total_cost)
            return _copy_po(po)

        # --------------------------------------------------------------
        # Splitting / backorder handling
        # --------------------------------------------------------------
        immediate_lines = []
        backorder_lines = []
        immediate_each_total = 0
        backorder_each_total = 0
        for sku_id, requested_each in aggregated.items():
            available = self.ledger.balance(dc_available(dc_id), sku_id)
            immediate = self._floor_immediate(sku_id, available, requested_each)
            backorder = requested_each - immediate
            if immediate > 0:
                immediate_lines.append(
                    {"sku_id": sku_id, "quantity_each": immediate}
                )
                immediate_each_total += immediate
            if backorder > 0:
                backorder_lines.append(
                    {"sku_id": sku_id, "quantity_each": backorder}
                )
                backorder_each_total += backorder

        if backorder_each_total == 0:
            # Full availability: single RESERVED PO.
            self._reserve(dc_id, po_id, aggregated_lines)
            self.master.credit.charge(store_id, cost_by_supplier)
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": RESERVED,
                "total_cost": total_cost,
                "lines": aggregated_lines,
                "unit_price": unit_price,
                "expires_at": expires_at,
                "sku_suppliers": sku_suppliers,
                "credit_charges": dict(cost_by_supplier),
            }
            self.pos[po_id] = po
            self._emit_reserved(po, total_requested_each, total_cost)
            return _copy_po(po)

        if immediate_each_total == 0:
            # Zero availability: single BACKORDERED PO, no ledger or credit moves.
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": BACKORDERED,
                "total_cost": 0,
                "lines": aggregated_lines,
                "unit_price": unit_price,
                "expires_at": expires_at,
                "sku_suppliers": sku_suppliers,
                "credit_charges": {},
            }
            self.pos[po_id] = po
            # Nothing was reserved or charged, so no PO_RESERVED event is
            # appended (mirrors the backordered ``-B`` split child).
            return _copy_po(po)

        # Partial availability: deterministic SPLIT into A (reserved) and B.
        child_a_id = f"{po_id}-A"
        child_b_id = f"{po_id}-B"
        if child_a_id in self.pos or child_b_id in self.pos:
            raise DomainError(
                "DUPLICATE", f"split child po_id already exists for {po_id}"
            )
        immediate_quantities = {
            line["sku_id"]: line["quantity_each"] for line in immediate_lines
        }
        backorder_quantities = {
            line["sku_id"]: line["quantity_each"] for line in backorder_lines
        }
        # Only the immediately reserved portion of each supplier is charged.
        immediate_charges = quantities_to_cost(
            spread_quantities(sku_suppliers, immediate_quantities), unit_price
        )
        immediate_cost = immediate_each_total * unit_price
        backorder_cost = backorder_each_total * unit_price
        self._reserve(dc_id, child_a_id, immediate_lines)
        self.master.credit.charge(store_id, immediate_charges)

        child_a = {
            "po_id": child_a_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": RESERVED,
            "total_cost": immediate_cost,
            "lines": immediate_lines,
            "unit_price": unit_price,
            "expires_at": expires_at,
            "sku_suppliers": _subset_suppliers(sku_suppliers, immediate_quantities),
            "credit_charges": dict(immediate_charges),
        }
        child_b = {
            "po_id": child_b_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": BACKORDERED,
            "total_cost": backorder_cost,
            "lines": backorder_lines,
            "unit_price": unit_price,
            "expires_at": expires_at,
            "sku_suppliers": _subset_suppliers(
                sku_suppliers, backorder_quantities
            ),
            "credit_charges": {},
        }
        root = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": SPLIT,
            "total_cost": immediate_cost,
            "lines": aggregated_lines,
            "children": [child_a_id, child_b_id],
            "unit_price": unit_price,
            "expires_at": expires_at,
            "sku_suppliers": sku_suppliers,
            "credit_charges": {},
        }
        self.pos[child_a_id] = child_a
        self.pos[child_b_id] = child_b
        self.pos[po_id] = root
        # Release 11 - the reserved portion is the ``-A`` child.
        self._emit_reserved(
            child_a, immediate_each_total, immediate_cost, entity_id=child_a_id
        )
        return _copy_po(root)

    def get_po(self, request):
        po_id = require_str(request, "po_id")
        return _copy_po(self.get_po_record(po_id))
