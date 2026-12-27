"""Store replenishment PO submission engine (Part 3).

Supports per-supplier cumulative store credit, DC affinity routing,
split/backorder handling and reservation of DC stock against the
append-only ledger.
"""

import copy

from .clock import resolve_expiry
from .constants import (
    PO_STATUS_BACKORDERED,
    PO_STATUS_RESERVED,
    PO_STATUS_SPLIT,
    dc_available_bucket,
    dc_reserved_bucket,
)
from .ledger import move_lines
from .master_data import convert_to_each
from .outbox import EVENT_PO_RESERVED, details_sku_id
from .reconciliation import require_unfrozen
from .validation import (
    DomainError,
    optional_bool_field,
    optional_str_field,
    require_dict,
    require_field,
    require_int_field,
    require_lookup,
    require_non_empty_str,
    require_str_field,
    require_unique,
)


def po_line_detail(sku_id, supplier_id, quantity_each):
    """One supplier-aware PO line: sku, sourcing supplier and Each quantity."""
    return {
        "sku_id": sku_id,
        "supplier_id": supplier_id,
        "quantity_each": quantity_each,
    }


def detail_each(details):
    """Total Each across supplier-aware line details."""
    return sum(detail["quantity_each"] for detail in details)


def supplier_charges(details, unit_price):
    """Cost per supplier for ``details``, omitting suppliers that owe nothing."""
    charges = {}
    for detail in details:
        cost = detail["quantity_each"] * unit_price
        if not cost:
            continue
        supplier_id = detail["supplier_id"]
        charges[supplier_id] = charges.get(supplier_id, 0) + cost
    return charges


def sku_totals(details):
    """Total Each per SKU across ``details``, in first-seen SKU order."""
    totals = {}
    for detail in details:
        sku_id = detail["sku_id"]
        totals[sku_id] = totals.get(sku_id, 0) + detail["quantity_each"]
    return list(totals.items())


def ledger_entries(details):
    """``(sku_id, quantity_each)`` pairs for a ledger movement of ``details``."""
    return [(detail["sku_id"], detail["quantity_each"]) for detail in details]


def po_lines(details):
    """Render line details into the public PO line dictionaries.

    Public PO lines fold repeated SKUs into one line per SKU (first-seen
    order), while supplier-aware details keep the per-supplier split that
    drives credit.
    """
    return [
        {"sku_id": sku_id, "quantity_each": quantity_each}
        for sku_id, quantity_each in sku_totals(details)
    ]


def po_line_entries(po):
    """Render a PO's lines as ``(sku_id, quantity_each)`` pairs."""
    return [(line["sku_id"], line["quantity_each"]) for line in po["lines"]]


def po_total_each(po):
    """Total Each ordered across every line of a PO."""
    return sum(line["quantity_each"] for line in po["lines"])


def build_po(po_id, store_id, dc_id, status, total_cost, lines):
    """Construct a store replenishment PO record for every PO producer."""
    return {
        "po_id": po_id,
        "store_id": store_id,
        "dc_id": dc_id,
        "status": status,
        "total_cost": total_cost,
        "lines": lines,
    }


class ReplenishmentService:
    """Synchronous PO submission with credit, routing, splitting and reservation."""

    def __init__(self, master_data, ledger, freezes, clock, outbox):
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._clock = clock
        self._outbox = outbox
        self._pos = {}
        self._unit_prices = {}
        self._expiries = {}
        self._affinities = {}
        self._dispatched_shipments = {}
        self._pending_receipts = {}
        # Supplier-aware line details, since public PO lines carry no supplier.
        self._line_details = {}
        # Credit charged per PO, split by the supplier bucket it hit.
        self._credit_charges = {}

    # ------------------------------------------------------------------
    # Store-to-DC affinity configuration
    # ------------------------------------------------------------------
    def set_store_dc_affinity(self, request):
        store_id = require_str_field(request, "store_id")
        self._master.require_store(store_id)
        priority = self._parse_dc_priority(require_field(request, "dc_priority"))
        self._affinities[store_id] = priority
        return {"store_id": store_id, "dc_priority": list(priority)}

    # ------------------------------------------------------------------
    # PO submission
    # ------------------------------------------------------------------
    def submit_po(self, request):
        po_id = require_str_field(request, "po_id")
        store_id = require_str_field(request, "store_id")
        requested_dc = optional_str_field(request, "dc_id")
        unit_price = require_int_field(request, "unit_price", minimum=0)
        raw_lines = require_field(request, "lines")
        allow_split = optional_bool_field(request, "allow_split")
        expires_at = resolve_expiry(request, self._clock)

        self.require_po_unique(po_id)
        self._master.require_store(store_id)
        if requested_dc is not None:
            self._master.require_dc(requested_dc)
        details = self.aggregate_lines(raw_lines)
        for sku_id, quantity_each in sku_totals(details):
            self._master.require_order_multiple(sku_id, quantity_each)

        # Every touched supplier bucket must fit the full requested cost before
        # any of them is charged.
        self._master.require_credit_available(
            store_id, supplier_charges(details, unit_price)
        )

        if allow_split:
            dc_id = self._choose_split_dc(store_id, requested_dc, details)
            return self._submit_split(
                po_id, store_id, dc_id, unit_price, details, expires_at
            )

        dc_id = self._choose_full_dc(store_id, requested_dc, details)
        return self.reserve_po(
            po_id, store_id, dc_id, unit_price, details, expires_at
        )

    def get_po(self, request):
        po_id = require_str_field(request, "po_id")
        return copy.deepcopy(self.require_po(po_id))

    # ------------------------------------------------------------------
    # Internal accessors used by the shipping, lot and ATP services
    # ------------------------------------------------------------------
    def require_po(self, po_id):
        return require_lookup(self._pos, po_id, "PO")

    def find_po(self, po_id):
        """Return the stored PO record for ``po_id``, or ``None`` when unknown."""
        return self._pos.get(po_id)

    def require_po_unique(self, po_id):
        """Reject a PO id already claimed by any store replenishment PO."""
        require_unique(self._pos, po_id, "PO", "DUPLICATE_PO")

    def has_po(self, po_id):
        """Report whether a store replenishment PO already claims ``po_id``."""
        return po_id in self._pos

    def all_pos(self):
        """Every stored PO record, in insertion order."""
        return list(self._pos.values())

    def child_pos(self, root):
        """The child PO records of a split root, in child order."""
        return [self._pos[child_id] for child_id in root.get("children", ())]

    def child_root(self, po_id):
        """The split root whose children include ``po_id``, or ``None``."""
        for po in self._pos.values():
            if po_id in po.get("children", ()):
                return po
        return None

    def add_po(self, po, unit_price=None):
        """Register every store replenishment PO, whatever produced it."""
        self.require_po_unique(po["po_id"])
        self._pos[po["po_id"]] = po
        if unit_price is not None:
            self._unit_prices[po["po_id"]] = unit_price
        return po

    def unit_price(self, po_id):
        """Return the unit price a PO was submitted at."""
        self.require_po(po_id)
        unit_price = self._unit_prices.get(po_id)
        if unit_price is None:
            raise DomainError(
                "NO_UNIT_PRICE", f"PO '{po_id}' has no recorded unit price"
            )
        return unit_price

    def set_po_status(self, po_id, status):
        self.require_po(po_id)["status"] = status

    # ------------------------------------------------------------------
    # Supplier-aware line details and per-supplier credit charges
    # ------------------------------------------------------------------
    def record_line_details(self, po_id, details):
        """Remember which supplier each stored line of a PO was sourced from."""
        self._line_details[po_id] = [dict(detail) for detail in details]

    def line_details(self, po_id):
        """Supplier-aware line details of a PO (empty when none were recorded)."""
        return [dict(detail) for detail in self._line_details.get(po_id, ())]

    def charge_po_credit(self, po_id, store_id, charges):
        """Charge a PO's per-supplier credit and remember what was charged."""
        if not charges:
            return
        self._master.charge_credit(store_id, charges)
        recorded = self._credit_charges.setdefault(po_id, {})
        for supplier_id, amount in charges.items():
            recorded[supplier_id] = recorded.get(supplier_id, 0) + amount

    def refund_po_credit(self, po, charges=None):
        """Refund a PO's credit per supplier bucket and return the refund.

        ``charges`` omitted refunds everything the PO was originally charged
        (cancellation, amendment-to-zero, expiry); an explicit mapping refunds
        just that portion (partial amendment) and shrinks the recorded charge.
        """
        if charges is None:
            return self._master.refund_credit(
                po["store_id"], self._credit_charges.pop(po["po_id"], {})
            )
        refunded = self._master.refund_credit(po["store_id"], charges)
        recorded = self._credit_charges.get(po["po_id"])
        if recorded is not None:
            for supplier_id, amount in charges.items():
                remaining = max(0, recorded.get(supplier_id, 0) - amount)
                if remaining:
                    recorded[supplier_id] = remaining
                else:
                    recorded.pop(supplier_id, None)
        return refunded

    # ------------------------------------------------------------------
    # Reservation TTL tracked per PO, outside the public PO record
    # ------------------------------------------------------------------
    def set_po_expiry(self, po_id, expires_at):
        """Record when a PO's reservation lapses (``None`` means never)."""
        self.require_po(po_id)
        if expires_at is not None:
            self._expiries[po_id] = expires_at

    def po_expires_at(self, po_id):
        """Expiry date of a PO's reservation, or ``None`` when it never lapses."""
        return self._expiries.get(po_id)

    # ------------------------------------------------------------------
    # Shipment state tracked per PO: dispatched and out-of-order receipts
    # ------------------------------------------------------------------
    def record_dispatch_shipment(self, po_id, shipment_id):
        """Remember the shipment a PO was dispatched under."""
        self.require_po(po_id)
        self._dispatched_shipments[po_id] = shipment_id

    def dispatched_shipment_id(self, po_id):
        """Return the shipment id a dispatched PO left the DC under."""
        shipment_id = self._dispatched_shipments.get(po_id)
        if shipment_id is None:
            raise DomainError(
                "NO_DISPATCH_RECORD", f"PO '{po_id}' has no recorded dispatch"
            )
        return shipment_id

    def record_pending_receipt(self, po_id, shipment_id):
        """Remember a store receipt that arrived before its dispatch."""
        self.require_po(po_id)
        self._pending_receipts[po_id] = shipment_id

    def pending_receipt_shipment_id(self, po_id):
        """Return the shipment id of a PO's pending (out-of-order) receipt."""
        shipment_id = self._pending_receipts.get(po_id)
        if shipment_id is None:
            raise DomainError(
                "NO_PENDING_RECEIPT", f"PO '{po_id}' has no pending store receipt"
            )
        return shipment_id

    def clear_pending_receipt(self, po_id):
        """Drop a pending receipt once the matching dispatch has converged."""
        self._pending_receipts.pop(po_id, None)

    def backordered_each(self, dc_id, sku_id):
        """Open backordered Each for a SKU routed to ``dc_id`` (root or child)."""
        total = 0
        for po in self._pos.values():
            if po["status"] != PO_STATUS_BACKORDERED or po["dc_id"] != dc_id:
                continue
            total += sum(
                line["quantity_each"]
                for line in po["lines"]
                if line["sku_id"] == sku_id
            )
        return total

    # ------------------------------------------------------------------
    # DC selection
    # ------------------------------------------------------------------
    def _choose_full_dc(self, store_id, requested_dc, details):
        """Pick the DC for an all-or-nothing submission."""
        if requested_dc is not None:
            self._require_unfrozen(requested_dc, details)
            self._require_full_stock(requested_dc, details)
            return requested_dc

        sku_ids = [sku_id for sku_id, _ in sku_totals(details)]
        for dc_id in self._require_affinity(store_id):
            if self._freezes.any_frozen(dc_id, sku_ids):
                continue
            if self._has_full_stock(dc_id, details):
                return dc_id
        raise DomainError(
            "NO_ELIGIBLE_DC",
            f"no eligible dc can fulfil every sku for store '{store_id}'",
        )

    def _choose_split_dc(self, store_id, requested_dc, details):
        """Pick the DC maximising immediately reservable stock."""
        if requested_dc is not None:
            self._require_unfrozen(requested_dc, details)
            return requested_dc

        sku_ids = [sku_id for sku_id, _ in sku_totals(details)]
        best_dc = None
        best_immediate = -1
        for dc_id in self._require_affinity(store_id):
            if self._freezes.any_frozen(dc_id, sku_ids):
                continue
            immediate, _ = self._split_plan(dc_id, details)
            immediate_total = detail_each(immediate)
            if immediate_total > best_immediate:
                best_dc, best_immediate = dc_id, immediate_total
        if best_dc is None:
            raise DomainError(
                "NO_ELIGIBLE_DC",
                f"no non-frozen dc is available for store '{store_id}'",
            )
        return best_dc

    def _require_affinity(self, store_id):
        priority = self._affinities.get(store_id)
        if not priority:
            raise DomainError(
                "NO_DC_AFFINITY",
                f"store '{store_id}' has no dc affinity configured",
            )
        return priority

    def _require_unfrozen(self, dc_id, details):
        for sku_id, _ in sku_totals(details):
            require_unfrozen(self._freezes, dc_id, sku_id)

    def _has_full_stock(self, dc_id, details):
        bucket = dc_available_bucket(dc_id)
        return all(
            self._ledger.get_balance(bucket, sku_id) >= quantity_each
            for sku_id, quantity_each in sku_totals(details)
        )

    def _require_full_stock(self, dc_id, details):
        bucket = dc_available_bucket(dc_id)
        for sku_id, quantity_each in sku_totals(details):
            if self._ledger.get_balance(bucket, sku_id) < quantity_each:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    f"Bucket '{bucket}' lacks stock for sku '{sku_id}'",
                )

    # ------------------------------------------------------------------
    # Reservation & split execution
    # ------------------------------------------------------------------
    def reserve_po(
        self, po_id, store_id, dc_id, unit_price, details, expires_at=None
    ):
        """Reserve every line at ``dc_id`` as one fully reserved PO.

        The single reservation path for every producer of a ``RESERVED`` store
        PO: ledger reservation, per-supplier store credit charge and PO record
        move together.
        """
        charges = supplier_charges(details, unit_price)
        self._master.require_credit_available(store_id, charges)
        self.reserve_lines(po_id, dc_id, details)
        total_cost = detail_each(details) * unit_price
        self.charge_po_credit(po_id, store_id, charges)
        po = self.add_po(
            build_po(
                po_id,
                store_id,
                dc_id,
                PO_STATUS_RESERVED,
                total_cost,
                po_lines(details),
            ),
            unit_price,
        )
        self.record_line_details(po_id, details)
        self.set_po_expiry(po_id, expires_at)
        self.emit_po_reserved(po_id, store_id, dc_id, details, total_cost)
        return copy.deepcopy(po)

    def emit_po_reserved(self, po_id, store_id, dc_id, details, amount):
        """Append the ``PO_RESERVED`` event for a PO whose stock just reserved."""
        self._outbox.emit(
            EVENT_PO_RESERVED,
            po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=details_sku_id(details),
            quantity_each=detail_each(details),
            amount=amount,
        )

    def _submit_split(
        self, po_id, store_id, dc_id, unit_price, details, expires_at=None
    ):
        """Fulfil what is available now and backorder the remainder."""
        immediate, backordered = self._split_plan(dc_id, details)
        if not backordered:
            return self.reserve_po(
                po_id, store_id, dc_id, unit_price, details, expires_at
            )

        lines = po_lines(details)
        if not immediate:
            po = self.add_po(
                build_po(po_id, store_id, dc_id, PO_STATUS_BACKORDERED, 0, lines),
                unit_price,
            )
            self.record_line_details(po_id, details)
            return copy.deepcopy(po)

        child_a_id = f"{po_id}-A"
        child_b_id = f"{po_id}-B"
        for child_id in (child_a_id, child_b_id):
            self.require_po_unique(child_id)

        immediate_cost = detail_each(immediate) * unit_price
        backorder_cost = detail_each(backordered) * unit_price

        self.reserve_lines(child_a_id, dc_id, immediate)
        self.charge_po_credit(
            child_a_id, store_id, supplier_charges(immediate, unit_price)
        )

        root = build_po(
            po_id, store_id, dc_id, PO_STATUS_SPLIT, immediate_cost, lines
        )
        root["children"] = [child_a_id, child_b_id]

        self.add_po(root, unit_price)
        self.record_line_details(po_id, details)
        self.add_po(
            build_po(
                child_a_id,
                store_id,
                dc_id,
                PO_STATUS_RESERVED,
                immediate_cost,
                po_lines(immediate),
            ),
            unit_price,
        )
        self.record_line_details(child_a_id, immediate)
        self.set_po_expiry(child_a_id, expires_at)
        self.add_po(
            build_po(
                child_b_id,
                store_id,
                dc_id,
                PO_STATUS_BACKORDERED,
                backorder_cost,
                po_lines(backordered),
            ),
            unit_price,
        )
        self.record_line_details(child_b_id, backordered)
        self.emit_po_reserved(
            child_a_id, store_id, dc_id, immediate, immediate_cost
        )
        return copy.deepcopy(root)

    def reserve_lines(self, po_id, dc_id, details):
        """Move ``details`` from available to reserved stock at ``dc_id``."""
        move_lines(
            self._ledger,
            f"PO:{po_id}:RESERVE",
            dc_available_bucket(dc_id),
            dc_reserved_bucket(dc_id),
            ledger_entries(details),
        )

    def _split_plan(self, dc_id, details):
        """Partition line details into immediately reservable and backordered.

        Immediately reservable stock is floored to each SKU's order multiple;
        the remainder is backordered.  Lines of the same SKU share that SKU's
        available stock in line order.
        """
        bucket = dc_available_bucket(dc_id)
        remaining_available = {}
        immediate = []
        backordered = []
        for detail in details:
            sku_id = detail["sku_id"]
            quantity_each = detail["quantity_each"]
            if sku_id not in remaining_available:
                remaining_available[sku_id] = max(
                    0, self._ledger.get_balance(bucket, sku_id)
                )
            multiple = self._master.order_multiple_each(sku_id)
            reservable = (
                min(remaining_available[sku_id], quantity_each) // multiple
            ) * multiple
            remaining_available[sku_id] -= reservable
            if reservable:
                immediate.append(
                    po_line_detail(sku_id, detail["supplier_id"], reservable)
                )
            shortfall = quantity_each - reservable
            if shortfall:
                backordered.append(
                    po_line_detail(sku_id, detail["supplier_id"], shortfall)
                )
        return immediate, backordered

    # ------------------------------------------------------------------
    # Request parsing helpers
    # ------------------------------------------------------------------
    def _parse_dc_priority(self, raw_priority):
        if not isinstance(raw_priority, list) or not raw_priority:
            raise DomainError(
                "INVALID_DC_PRIORITY",
                "dc_priority must be a non-empty list of registered dc ids",
            )
        priority = []
        for index, value in enumerate(raw_priority):
            dc_id = require_non_empty_str(value, f"dc_priority[{index}]")
            self._master.require_dc(dc_id)
            if dc_id in priority:
                raise DomainError(
                    "INVALID_DC_PRIORITY",
                    f"dc_priority lists dc '{dc_id}' more than once",
                )
            priority.append(dc_id)
        return priority

    def aggregate_lines(self, raw_lines):
        """Validate lines and fold repeats per (sku, supplier), in line order.

        A line's supplier is its own ``supplier_id`` when given, otherwise the
        SKU's default registered supplier.
        """
        if not isinstance(raw_lines, list) or not raw_lines:
            raise DomainError("INVALID_LINES", "lines must be a non-empty list")

        order = []
        totals = {}
        for index, raw_line in enumerate(raw_lines):
            line = require_dict(raw_line, f"lines[{index}]")
            sku_id = require_str_field(line, "sku_id")
            quantity = require_int_field(line, "quantity", minimum=1)
            unit = require_field(line, "unit")
            supplier_id = optional_str_field(line, "supplier_id")
            sku = self._master.require_sku(sku_id)
            pack = self._master.resolve_pack(sku, supplier_id)
            quantity_each = convert_to_each(pack, quantity, unit)
            key = (sku_id, supplier_id or sku["supplier_id"])
            if key not in totals:
                totals[key] = 0
                order.append(key)
            totals[key] += quantity_each
        return [
            po_line_detail(sku_id, supplier_id, totals[(sku_id, supplier_id)])
            for sku_id, supplier_id in order
        ]
