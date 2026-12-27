"""Core in-memory B2B retail system (Release 11).

Implements:
  * master data (suppliers, DCs, stores, SKUs) and strict integral UOM conversion
  * append-only double-entry stock ledger
  * ledger drift reconciliation, SKU-location freeze and projection rebuild
  * store replenishment PO submission with credit + availability reservation
  * multi-DC affinity routing for PO submission
  * deterministic order splitting with backorders
  * inbound supplier PO lifecycle and dock receiving
  * idempotent WMS dispatch event ingestion
  * inter-DC stock transfers via the IN_TRANSIT_INTER_DC bucket
  * deterministic tier-weighted fair-share allocation across competing stores
  * batch / FEFO lot management with expiry quarantine
  * cross-echelon available-to-promise (ATP) read model
  * idempotent store receipt ingestion (order-independent w/ dispatch)
  * store receipt discrepancies (damaged / short) and RMA reverse logistics
  * vendor-specific pack configurations (per supplier case / pallet sizes)
  * SKU order multiples, per-(sku, supplier) MOQ and supplier case rules
  * dock-to-staging cross-docking for backordered store POs
  * pre-dispatch PO cancellation, decrease-only amendment and allocation release
  * deterministic monotonic business clock with reservation TTL expiry
  * cross-cutting actor permissions across all mutating operations
  * vendor-managed inventory (VMI) replenishment capped by trailing 7-day
    store consumption
  * per-(store, supplier) store credit buckets with explicit overrides
  * cross-cutting append-only, gap-free event outbox with acknowledgement
  * read-side settlement accrual summary per store
"""

import datetime
import re
from copy import deepcopy

from .errors import ApiError, error_response, ok_response

VALID_UNITS = ("EACH", "CASE", "PALLET")
VALID_TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
ENTITY_TYPES = ("supplier", "dc", "store", "sku")

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

VALID_DISPOSITIONS = ("RESTOCK", "RETURN_TO_VENDOR")

TIER_WEIGHTS = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

INBOUND_PO_STATUSES = ("CREATED", "ACKNOWLEDGED", "PARTIALLY_RECEIVED")

_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# ---------------------------------------------------------------------------
# Cross-cutting actor authorization (Release 9)
# ---------------------------------------------------------------------------
ACTOR_TYPES = ("STORE", "SUPPLIER", "WMS", "ADMIN", "SYSTEM")

# Read-only operations never require authorization.
READ_ONLY_OPS = frozenset(
    {
        "convert_uom",
        "get_entity",
        "get_balance",
        "export_ledger",
        "get_po",
        "get_transfer",
        "get_atp",
        "get_cross_dock_atp",
        "get_clock",
        "get_supplier_credit",
        "get_outbox",
        "get_settlement",
    }
)

# Every operation that mutates state, credit or ledger.
MUTATING_OPS = frozenset(
    {
        "register_supplier",
        "register_dc",
        "register_store",
        "register_sku",
        "register_vendor_pack",
        "set_sku_order_rules",
        "stock_in",
        "stock_out",
        "inject_balance_drift",
        "reconcile_sku",
        "rebuild_projection",
        "set_store_dc_affinity",
        "submit_po",
        "create_supplier_po",
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
        "ingest_wms_dispatch",
        "ingest_store_receipt",
        "record_store_discrepancy_receipt",
        "create_rma",
        "dispose_rma",
        "initiate_dc_transfer",
        "complete_dc_transfer",
        "allocate_fair_share",
        "receive_lot",
        "reserve_fefo_po",
        "quarantine_expired_lots",
        "cancel_po",
        "amend_po",
        "release_allocation",
        "set_clock",
        "advance_clock",
        "set_vmi_config",
        "report_store_consumption",
        "vmi_replenish",
        "set_supplier_credit",
        "ack_outbox",
    }
)

# Operations a STORE actor may invoke (only for its own store).
STORE_ACTOR_OPS = frozenset(
    {
        "submit_po",
        "reserve_fefo_po",
        "cancel_po",
        "amend_po",
        "ingest_store_receipt",
        "create_rma",
        "report_store_consumption",
    }
)

# Operations a SUPPLIER actor may invoke (only for its own supplier id).
SUPPLIER_ACTOR_OPS = frozenset(
    {
        "create_supplier_po",
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
        "vmi_replenish",
    }
)

# Operations a WMS actor may invoke (no entity scoping).
WMS_ACTOR_OPS = frozenset(
    {
        "ingest_wms_dispatch",
        "ingest_store_receipt",
        "stock_in",
        "stock_out",
        "receive_lot",
        "quarantine_expired_lots",
        "initiate_dc_transfer",
        "complete_dc_transfer",
    }
)

# Operations whose STORE permission is resolved from an existing PO record.
PO_SCOPED_STORE_OPS = frozenset(
    {"cancel_po", "amend_po", "ingest_store_receipt"}
)

# Operations whose STORE permission is resolved from the request's store_id.
REQUEST_SCOPED_STORE_OPS = frozenset(
    {"submit_po", "reserve_fefo_po", "create_rma", "report_store_consumption"}
)

# Operations whose SUPPLIER permission is resolved from the request itself.
REQUEST_SCOPED_SUPPLIER_OPS = frozenset(
    {"create_supplier_po", "vmi_replenish"}
)


def _is_nonempty_str(value):
    """True only for ``str`` instances that contain non-whitespace text."""
    return isinstance(value, str) and value.strip() != ""


def _is_iso_date(value):
    """True only for strict 10-char ``YYYY-MM-DD`` calendar dates."""
    if not isinstance(value, str):
        return False
    if _ISO_DATE_RE.fullmatch(value) is None:
        return False
    try:
        datetime.date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        return False
    return True


def _is_strict_int(value):
    """True only for genuine ``int`` values (never ``bool``/``float``/``str``)."""
    return type(value) is int


def _single_sku_id(sku_ids):
    """Return the sole SKU when every entry agrees, else ``None``."""
    distinct = []
    for sku_id in sku_ids:
        if sku_id not in distinct:
            distinct.append(sku_id)
    return distinct[0] if len(distinct) == 1 else None


def _dc_available(dc_id):
    return f"DC:{dc_id}:AVAILABLE"


def _dc_reserved(dc_id):
    return f"DC:{dc_id}:RESERVED"


def _dc_quarantine(dc_id):
    return f"DC:{dc_id}:QUARANTINE"


def _dc_inbound_dock(dc_id):
    return f"DC:{dc_id}:INBOUND_DOCK"


def _dc_outbound_staging(dc_id):
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def _store_on_hand(store_id):
    return f"STORE:{store_id}:ON_HAND"


def _vendor_credit(supplier_id):
    return f"VENDOR_CREDIT:{supplier_id}"


class RetailSystem:
    """Single-process, in-memory B2B retail system."""

    def __init__(self):
        # Master data ---------------------------------------------------
        self.suppliers = {}
        self.dcs = {}
        self.stores = {}
        self.skus = {}
        # Per-(store, supplier) store credit (Release 10) -----------------
        # (store_id, supplier_id) -> explicit limit override
        self.supplier_credit_limits = {}
        # (store_id, supplier_id) -> credit currently used
        self.supplier_credit_used = {}
        # po_id -> {sku_id: {supplier_id: quantity_each}} charged to credit
        self.po_credit_lines = {}
        self.store_dc_affinity = {}

        # Vendor-specific pack configurations ---------------------------
        # (sku_id, supplier_id) -> {"units_per_case", "cases_per_pallet"}
        self.vendor_packs = {}

        # SKU ordering rules --------------------------------------------
        # sku_id -> int (order_multiple_each, default 1)
        self.sku_order_multiple = {}
        # (sku_id, supplier_id) -> int (moq_each, default 1)
        self.supplier_moqs = {}

        # Ledger --------------------------------------------------------
        self.movements = []
        self.movement_ids = set()
        self.balances = {}
        self._auto_movement_seq = 0

        # Reconciliation freezes ----------------------------------------
        self.frozen_locations = set()

        # Store replenishment POs --------------------------------------
        self.pos = {}
        # po_id -> unit_price (kept out of the PO record itself)
        self.po_unit_prices = {}

        # Supplier POs / receiving -------------------------------------
        self.supplier_pos = {}
        self.grns = {}

        # WMS dispatch idempotency -------------------------------------
        self.dispatch_event_cache = {}
        self.dispatch_key_cache = {}

        # Store receipt ingestion idempotency --------------------------
        self.receipt_event_cache = {}
        self.receipt_key_cache = {}

        # Store receipt discrepancies ----------------------------------
        self.discrepancy_receipts = {}

        # Reverse logistics (RMA) --------------------------------------
        self.rmas = {}

        # Inter-DC stock transfers -------------------------------------
        self.transfers = {}

        # Fair-share allocations ---------------------------------------
        self.allocations = {}

        # Batch / FEFO lots --------------------------------------------
        self.lots = {}

        # Business clock & reservation expiry ---------------------------
        # Current business date, ISO ``YYYY-MM-DD`` or None.
        self.clock = None
        # po_id -> ISO expiry date (only for reservations carrying a TTL)
        self.po_expires = {}
        # child po_id -> root po_id (for split children)
        self.po_parent = {}
        # po_id -> list of FEFO lot allocation entries
        self.po_lot_allocations = {}
        # allocation_id -> "ACTIVE" / "RELEASED" / "EXPIRED"
        self.allocation_status = {}
        # allocation_id -> ISO expiry date
        self.allocation_expires = {}

        # Vendor-managed inventory (VMI) --------------------------------
        # (supplier_id, store_id, sku_id) -> config record
        self.vmi_configs = {}
        # (store_id, sku_id, ISO day) -> total consumed each
        self.store_consumption = {}

        # Cross-cutting event outbox (Release 11) ------------------------
        # Append-only, gap-free list of transition events.
        self.outbox = []
        # Highest seq acknowledged by an ADMIN / SYSTEM actor.
        self.outbox_acked_seq = 0

        self._handlers = {
            "register_supplier": self._register_supplier,
            "register_dc": self._register_dc,
            "register_store": self._register_store,
            "register_sku": self._register_sku,
            "register_vendor_pack": self._register_vendor_pack,
            "set_sku_order_rules": self._set_sku_order_rules,
            "convert_uom": self._convert_uom,
            "get_entity": self._get_entity,
            "stock_in": self._stock_in,
            "stock_out": self._stock_out,
            "get_balance": self._get_balance,
            "export_ledger": self._export_ledger,
            "inject_balance_drift": self._inject_balance_drift,
            "reconcile_sku": self._reconcile_sku,
            "rebuild_projection": self._rebuild_projection,
            "set_store_dc_affinity": self._set_store_dc_affinity,
            "submit_po": self._submit_po,
            "get_po": self._get_po,
            "create_supplier_po": self._create_supplier_po,
            "acknowledge_supplier_po": self._acknowledge_supplier_po,
            "receive_supplier_goods": self._receive_supplier_goods,
            "receive_cross_dock": self._receive_cross_dock,
            "ingest_wms_dispatch": self._ingest_wms_dispatch,
            "ingest_store_receipt": self._ingest_store_receipt,
            "record_store_discrepancy_receipt": self._record_store_discrepancy_receipt,
            "create_rma": self._create_rma,
            "dispose_rma": self._dispose_rma,
            "initiate_dc_transfer": self._initiate_dc_transfer,
            "complete_dc_transfer": self._complete_dc_transfer,
            "get_transfer": self._get_transfer,
            "allocate_fair_share": self._allocate_fair_share,
            "receive_lot": self._receive_lot,
            "reserve_fefo_po": self._reserve_fefo_po,
            "quarantine_expired_lots": self._quarantine_expired_lots,
            "get_atp": self._get_atp,
            "get_cross_dock_atp": self._get_cross_dock_atp,
            "cancel_po": self._cancel_po,
            "amend_po": self._amend_po,
            "release_allocation": self._release_allocation,
            "set_clock": self._set_clock,
            "get_clock": self._get_clock,
            "advance_clock": self._advance_clock,
            "set_vmi_config": self._set_vmi_config,
            "report_store_consumption": self._report_store_consumption,
            "vmi_replenish": self._vmi_replenish,
            "set_supplier_credit": self._set_supplier_credit,
            "get_supplier_credit": self._get_supplier_credit,
            "get_outbox": self._get_outbox,
            "ack_outbox": self._ack_outbox,
            "get_settlement": self._get_settlement,
        }

    # ------------------------------------------------------------------
    # Dispatcher
    # ------------------------------------------------------------------
    def handle(self, request):
        try:
            if not isinstance(request, dict):
                return error_response("INVALID_REQUEST", "request must be a dict")
            op = request.get("op")
            if not isinstance(op, str):
                return error_response("INVALID_REQUEST", "op must be a string")
            handler = self._handlers.get(op)
            if handler is None:
                return error_response("UNKNOWN_OP", f"unknown op: {op}")
            if op in MUTATING_OPS:
                # Authorization is enforced before any state is touched.
                self._authorize(op, request)
            return ok_response(handler(request))
        except ApiError as exc:
            return error_response(exc.code, exc.message)
        except Exception as exc:  # defensive: handle() must never raise
            return error_response("INTERNAL_ERROR", str(exc))

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _req_str(req, key):
        value = req.get(key)
        if not _is_nonempty_str(value):
            raise ApiError("VALIDATION_ERROR", f"{key} must be a non-empty string")
        return value

    @staticmethod
    def _req_int(req, key, minimum=None, message=None):
        value = req.get(key)
        if not _is_strict_int(value):
            raise ApiError(
                "VALIDATION_ERROR",
                message or f"{key} must be an integer",
            )
        if minimum is not None and value < minimum:
            raise ApiError(
                "VALIDATION_ERROR",
                message or f"{key} must be >= {minimum}",
            )
        return value

    @staticmethod
    def _req_unit(req, key="unit"):
        unit = req.get(key)
        if not isinstance(unit, str) or unit not in VALID_UNITS:
            raise ApiError(
                "VALIDATION_ERROR",
                f"{key} must be one of {', '.join(VALID_UNITS)}",
            )
        return unit

    @staticmethod
    def _req_date(req, key):
        value = req.get(key)
        if not _is_iso_date(value):
            raise ApiError(
                "VALIDATION_ERROR",
                f"{key} must be a valid ISO date (YYYY-MM-DD)",
            )
        return value

    @staticmethod
    def _to_each_pack(units_per_case, cases_per_pallet, quantity, unit):
        if unit == "EACH":
            return quantity
        if unit == "CASE":
            return quantity * units_per_case
        return quantity * cases_per_pallet * units_per_case

    @staticmethod
    def _to_each(sku, quantity, unit):
        return RetailSystem._to_each_pack(
            sku["units_per_case"],
            sku["cases_per_pallet"],
            quantity,
            unit,
        )

    def _pack_for(self, sku, supplier_id=None):
        """Resolve ``(units_per_case, cases_per_pallet)`` for a supplier.

        ``None`` selects the SKU's default pack configuration.  A supplied
        ``supplier_id`` must be the SKU's default supplier or a registered
        vendor pack for ``(sku_id, supplier_id)``.
        """
        if supplier_id is None:
            return sku["units_per_case"], sku["cases_per_pallet"]
        if not _is_nonempty_str(supplier_id):
            raise ApiError(
                "VALIDATION_ERROR", "supplier_id must be a non-empty string"
            )
        if supplier_id == sku["supplier_id"]:
            return sku["units_per_case"], sku["cases_per_pallet"]
        pack = self.vendor_packs.get((sku["sku_id"], supplier_id))
        if pack is None:
            raise ApiError(
                "SUPPLIER_MISMATCH",
                f"supplier {supplier_id} is not linked to sku {sku['sku_id']}",
            )
        return pack["units_per_case"], pack["cases_per_pallet"]

    def _to_each_supplier(self, sku, quantity, unit, supplier_id=None):
        units_per_case, cases_per_pallet = self._pack_for(sku, supplier_id)
        return self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

    def _order_multiple_each(self, sku_id):
        return self.sku_order_multiple.get(sku_id, 1)

    def _moq_each(self, sku_id, supplier_id):
        return self.supplier_moqs.get((sku_id, supplier_id), 1)

    def _get_supplier(self, supplier_id):
        supplier = self.suppliers.get(supplier_id)
        if supplier is None:
            raise ApiError("NOT_FOUND", f"unknown supplier_id: {supplier_id}")
        return supplier

    def _get_dc(self, dc_id):
        dc = self.dcs.get(dc_id)
        if dc is None:
            raise ApiError("NOT_FOUND", f"unknown dc_id: {dc_id}")
        return dc

    def _get_store(self, store_id):
        store = self.stores.get(store_id)
        if store is None:
            raise ApiError("NOT_FOUND", f"unknown store_id: {store_id}")
        return store

    def _get_sku(self, sku_id):
        sku = self.skus.get(sku_id)
        if sku is None:
            raise ApiError("NOT_FOUND", f"unknown sku_id: {sku_id}")
        return sku

    # ------------------------------------------------------------------
    # Part 15: per-(store, supplier) store credit buckets
    # ------------------------------------------------------------------
    def _credit_limit(self, store_id, supplier_id):
        """Effective credit limit for ``(store_id, supplier_id)``."""
        key = (store_id, supplier_id)
        override = self.supplier_credit_limits.get(key)
        if override is not None:
            return override
        store = self.stores.get(store_id)
        if store is None:
            return 0
        return store["credit_limit"]

    def _credit_used(self, store_id, supplier_id):
        return self.supplier_credit_used.get((store_id, supplier_id), 0)

    def _store_credit_used_total(self, store_id):
        """Sum of ``credit_used`` across every supplier bucket of a store."""
        return sum(
            amount
            for (sid, _supplier_id), amount in self.supplier_credit_used.items()
            if sid == store_id
        )

    @staticmethod
    def _supplier_costs(breakdown, unit_price):
        """Collapse ``{sku_id: {supplier_id: each}}`` into per-supplier cost."""
        costs = {}
        for per_sku in breakdown.values():
            for supplier_id, quantity_each in per_sku.items():
                costs[supplier_id] = (
                    costs.get(supplier_id, 0) + quantity_each * unit_price
                )
        return costs

    def _credit_check(self, store_id, supplier_costs):
        """Atomically verify headroom for every touched supplier bucket."""
        for supplier_id, cost in supplier_costs.items():
            if self._credit_used(store_id, supplier_id) + cost > self._credit_limit(
                store_id, supplier_id
            ):
                raise ApiError(
                    "CREDIT_LIMIT_EXCEEDED",
                    f"store {store_id} credit limit exceeded for supplier "
                    f"{supplier_id}",
                )

    def _charge_credit(self, store_id, supplier_costs):
        for supplier_id, cost in supplier_costs.items():
            if cost == 0:
                continue
            key = (store_id, supplier_id)
            self.supplier_credit_used[key] = (
                self.supplier_credit_used.get(key, 0) + cost
            )

    def _refund_credit(self, store_id, supplier_id, amount):
        """Refund ``amount`` into one bucket (floored at ``0``).

        Returns the nominal refunded amount.
        """
        if amount <= 0:
            return 0
        key = (store_id, supplier_id)
        self.supplier_credit_used[key] = max(
            0, self.supplier_credit_used.get(key, 0) - amount
        )
        return amount

    def _default_supplier_for_sku(self, sku_id):
        sku = self.skus.get(sku_id)
        if sku is None:
            return None
        return sku["supplier_id"]

    def _record_po_credit(self, po_id, breakdown):
        """Record which ``(sku, supplier)`` quantities ``po_id`` charged."""
        self.po_credit_lines[po_id] = {
            sku_id: {
                supplier_id: quantity_each
                for supplier_id, quantity_each in per_sku.items()
                if quantity_each > 0
            }
            for sku_id, per_sku in breakdown.items()
            if any(quantity_each > 0 for quantity_each in per_sku.values())
        }

    def _refund_po_credit(self, po_id, store_id, record):
        """Refund the exact buckets a PO charged, returning the nominal total."""
        if po_id in self.po_credit_lines:
            breakdown = self.po_credit_lines.pop(po_id)
            unit_price = self._po_unit_price(po_id)
            refunded = 0
            for per_sku in breakdown.values():
                for supplier_id, quantity_each in per_sku.items():
                    refunded += self._refund_credit(
                        store_id, supplier_id, quantity_each * unit_price
                    )
            return refunded

        # Defensive fallback: attribute the PO's cost to its sku suppliers.
        total_cost = record.get("total_cost", 0)
        if total_cost <= 0:
            return 0
        refunded = 0
        remaining = total_cost
        lines = record.get("lines", []) or []
        per_line_total = sum(line.get("quantity_each", 0) for line in lines)
        for line in lines:
            if remaining <= 0:
                break
            sku_id = line.get("sku_id")
            supplier_id = self._default_supplier_for_sku(sku_id)
            if supplier_id is None:
                continue
            quantity_each = line.get("quantity_each", 0)
            if per_line_total > 0:
                share = (total_cost * quantity_each) // per_line_total
            else:
                share = 0
            if share > remaining:
                share = remaining
            refunded += self._refund_credit(store_id, supplier_id, share)
            remaining -= share
        return refunded

    def _refund_amend_credit(self, po_id, store_id, deltas, unit_price):
        """Refund the exact buckets released by a decrease-only amendment."""
        breakdown = self.po_credit_lines.get(po_id)
        if breakdown is None:
            # Defensive fallback: attribute to each sku's default supplier.
            refunded = 0
            for sku_id, delta in deltas:
                supplier_id = self._default_supplier_for_sku(sku_id)
                if supplier_id is None:
                    continue
                refunded += self._refund_credit(
                    store_id, supplier_id, delta * unit_price
                )
            return refunded

        refunded = 0
        for sku_id, delta in deltas:
            per_sku = breakdown.get(sku_id)
            remaining = delta
            if per_sku:
                for supplier_id in list(per_sku.keys()):
                    if remaining <= 0:
                        break
                    charged_each = per_sku[supplier_id]
                    take = (
                        charged_each if charged_each <= remaining else remaining
                    )
                    if take <= 0:
                        continue
                    left = charged_each - take
                    if left > 0:
                        per_sku[supplier_id] = left
                    else:
                        del per_sku[supplier_id]
                    remaining -= take
                    refunded += self._refund_credit(
                        store_id, supplier_id, take * unit_price
                    )
            if remaining > 0:
                # Charged quantity was lower than the recorded lines; return
                # the remainder to the sku's default supplier bucket.
                supplier_id = self._default_supplier_for_sku(sku_id)
                if supplier_id is not None:
                    refunded += self._refund_credit(
                        store_id, supplier_id, remaining * unit_price
                    )
        return refunded

    @staticmethod
    def _split_breakdown_quantity(per_sku, quantity_each):
        """Take ``quantity_each`` out of a per-supplier quantity breakdown."""
        taken = {}
        remaining = quantity_each
        for supplier_id, available_each in per_sku.items():
            if remaining <= 0:
                break
            take = available_each if available_each <= remaining else remaining
            if take > 0:
                taken[supplier_id] = taken.get(supplier_id, 0) + take
                remaining -= take
        return taken

    # ------------------------------------------------------------------
    # Part 13: cross-cutting actor authorization
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_actor(req):
        """Validate the optional ``actor`` envelope.

        An omitted or ``None`` actor defaults to ``SYSTEM``.
        """
        raw = req.get("actor")
        if raw is None:
            return {"type": "SYSTEM", "id": "SYSTEM"}
        if not isinstance(raw, dict):
            raise ApiError("VALIDATION_ERROR", "actor must be a dict")
        actor_type = raw.get("type")
        if not isinstance(actor_type, str) or actor_type not in ACTOR_TYPES:
            raise ApiError(
                "VALIDATION_ERROR",
                f"actor.type must be one of {', '.join(ACTOR_TYPES)}",
            )
        actor_id = raw.get("id")
        if not _is_nonempty_str(actor_id):
            raise ApiError(
                "VALIDATION_ERROR", "actor.id must be a non-empty string"
            )
        return {"type": actor_type, "id": actor_id}

    def _actor_store_target(self, op, req):
        """Resolve the store a STORE actor must own for ``op``."""
        if op in REQUEST_SCOPED_STORE_OPS:
            store_id = req.get("store_id")
            return store_id if _is_nonempty_str(store_id) else None
        if op in PO_SCOPED_STORE_OPS:
            po_id = req.get("po_id")
            if _is_nonempty_str(po_id):
                record = self.pos.get(po_id)
                if isinstance(record, dict):
                    return record.get("store_id")
        return None

    def _actor_supplier_target(self, op, req):
        """Resolve the supplier a SUPPLIER actor must own for ``op``."""
        if op in REQUEST_SCOPED_SUPPLIER_OPS:
            supplier_id = req.get("supplier_id")
            return supplier_id if _is_nonempty_str(supplier_id) else None
        spo_id = req.get("spo_id")
        if _is_nonempty_str(spo_id):
            record = self.supplier_pos.get(spo_id)
            if isinstance(record, dict):
                return record.get("supplier_id")
        return None

    def _authorize(self, op, req):
        """Enforce actor permissions for a mutating ``op``.

        Raises :class:`ApiError` before any state mutation occurs.
        """
        actor = self._parse_actor(req)
        actor_type = actor["type"]
        actor_id = actor["id"]

        if actor_type in ("SYSTEM", "ADMIN"):
            return actor

        if actor_type == "STORE":
            if op not in STORE_ACTOR_OPS:
                raise ApiError(
                    "FORBIDDEN",
                    f"actor type STORE is not permitted to perform {op}",
                )
            target = self._actor_store_target(op, req)
            if target is None or target != actor_id:
                raise ApiError(
                    "FORBIDDEN",
                    f"actor {actor_id} is not permitted to perform {op} "
                    f"for store {target}",
                )
            return actor

        if actor_type == "SUPPLIER":
            if op not in SUPPLIER_ACTOR_OPS:
                raise ApiError(
                    "FORBIDDEN",
                    f"actor type SUPPLIER is not permitted to perform {op}",
                )
            target = self._actor_supplier_target(op, req)
            if target is None or target != actor_id:
                raise ApiError(
                    "FORBIDDEN",
                    f"actor {actor_id} is not permitted to perform {op} "
                    f"for supplier {target}",
                )
            return actor

        # WMS: permitted on the WMS op set, with no entity scoping.
        if op not in WMS_ACTOR_OPS:
            raise ApiError(
                "FORBIDDEN",
                f"actor type WMS is not permitted to perform {op}",
            )
        return actor

    # ------------------------------------------------------------------
    # Part 17: cross-cutting event outbox (Release 11)
    # ------------------------------------------------------------------
    def _emit_event(
        self,
        event_type,
        entity_id,
        store_id,
        dc_id,
        sku_id,
        quantity_each,
        amount,
    ):
        """Append one gap-free outbox event and return it."""
        seq = len(self.outbox) + 1
        event = {
            "seq": seq,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "amount": amount,
        }
        self.outbox.append(event)
        return event

    def _last_outbox_seq(self):
        return len(self.outbox)

    def _get_outbox(self, req):
        if "after_seq" in req:
            after_seq = req.get("after_seq")
            if not _is_strict_int(after_seq) or after_seq < 0:
                raise ApiError(
                    "VALIDATION_ERROR", "after_seq must be an integer >= 0"
                )
        else:
            after_seq = 0
        if "limit" in req:
            limit = req.get("limit")
            if not _is_strict_int(limit) or limit < 1:
                raise ApiError(
                    "VALIDATION_ERROR", "limit must be an integer >= 1"
                )
        else:
            limit = 100

        events = [
            dict(event)
            for event in self.outbox
            if event["seq"] > after_seq
        ][:limit]
        return {
            "events": events,
            "last_seq": self._last_outbox_seq(),
            "acked_seq": self.outbox_acked_seq,
        }

    def _ack_outbox(self, req):
        seq = req.get("seq")
        if not _is_strict_int(seq):
            raise ApiError("VALIDATION_ERROR", "seq must be an integer")
        last_seq = self._last_outbox_seq()
        if seq < self.outbox_acked_seq or seq > last_seq:
            raise ApiError(
                "VALIDATION_ERROR",
                f"seq must satisfy {self.outbox_acked_seq} <= seq <= {last_seq}",
            )
        self.outbox_acked_seq = seq
        return {"acked_seq": self.outbox_acked_seq}

    def _get_settlement(self, req):
        store_id = self._req_str(req, "store_id")
        self._get_store(store_id)

        dispatched_cost = 0
        rma_credits = 0
        discrepancy_credits = 0
        for event in self.outbox:
            if event["store_id"] != store_id:
                continue
            event_type = event["event_type"]
            if event_type == "PO_DISPATCHED":
                dispatched_cost += event["amount"]
            elif event_type == "RMA_DISPOSED":
                rma_credits += event["amount"]
            elif event_type == "DISCREPANCY_RECORDED":
                discrepancy_credits += event["amount"]

        return {
            "store_id": store_id,
            "dispatched_cost": dispatched_cost,
            "rma_credits": rma_credits,
            "discrepancy_credits": discrepancy_credits,
            "net_payable": (
                dispatched_cost - rma_credits - discrepancy_credits
            ),
        }

    # ------------------------------------------------------------------
    # Ledger internals
    # ------------------------------------------------------------------
    def _balance(self, bucket, sku_id):
        return self.balances.get((bucket, sku_id), 0)

    def _next_movement_id(self):
        while True:
            self._auto_movement_seq += 1
            movement_id = f"MOV-AUTO-{self._auto_movement_seq:08d}"
            if movement_id not in self.movement_ids:
                return movement_id

    def _record_movement(self, movement_id, from_bucket, to_bucket, sku_id, quantity_each):
        movement = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        self.movements.append(movement)
        self.movement_ids.add(movement_id)
        self.balances[(from_bucket, sku_id)] = (
            self._balance(from_bucket, sku_id) - quantity_each
        )
        self.balances[(to_bucket, sku_id)] = (
            self._balance(to_bucket, sku_id) + quantity_each
        )
        return movement

    def _auto_move(self, from_bucket, to_bucket, sku_id, quantity_each):
        return self._record_movement(
            self._next_movement_id(), from_bucket, to_bucket, sku_id, quantity_each
        )

    # ------------------------------------------------------------------
    # Part 1: master data & UOM conversion
    # ------------------------------------------------------------------
    def _register_supplier(self, req):
        supplier_id = self._req_str(req, "supplier_id")
        name = self._req_str(req, "name")
        if supplier_id in self.suppliers:
            raise ApiError("DUPLICATE_ID", f"supplier already exists: {supplier_id}")
        entity = {"supplier_id": supplier_id, "name": name}
        self.suppliers[supplier_id] = entity
        return dict(entity)

    def _register_dc(self, req):
        dc_id = self._req_str(req, "dc_id")
        name = self._req_str(req, "name")
        region = self._req_str(req, "region")
        if dc_id in self.dcs:
            raise ApiError("DUPLICATE_ID", f"dc already exists: {dc_id}")
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self.dcs[dc_id] = entity
        return dict(entity)

    def _register_store(self, req):
        store_id = self._req_str(req, "store_id")
        name = self._req_str(req, "name")
        tier = req.get("tier")
        if not isinstance(tier, str) or tier not in VALID_TIERS:
            raise ApiError(
                "VALIDATION_ERROR",
                f"tier must be one of {', '.join(VALID_TIERS)}",
            )
        credit_limit = self._req_int(req, "credit_limit", minimum=0)
        if store_id in self.stores:
            raise ApiError("DUPLICATE_ID", f"store already exists: {store_id}")
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self.stores[store_id] = entity
        return dict(entity)

    def _register_sku(self, req):
        sku_id = self._req_str(req, "sku_id")
        name = self._req_str(req, "name")
        supplier_id = self._req_str(req, "supplier_id")
        units_per_case = self._req_int(req, "units_per_case", minimum=1)
        cases_per_pallet = self._req_int(req, "cases_per_pallet", minimum=1)
        if sku_id in self.skus:
            raise ApiError("DUPLICATE_ID", f"sku already exists: {sku_id}")
        self._get_supplier(supplier_id)
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self.skus[sku_id] = entity
        return dict(entity)

    def _register_vendor_pack(self, req):
        sku_id = self._req_str(req, "sku_id")
        supplier_id = self._req_str(req, "supplier_id")
        units_per_case = self._req_int(req, "units_per_case", minimum=1)
        cases_per_pallet = self._req_int(req, "cases_per_pallet", minimum=1)
        sku = self._get_sku(sku_id)
        self._get_supplier(supplier_id)
        if (
            supplier_id == sku["supplier_id"]
            or (sku_id, supplier_id) in self.vendor_packs
        ):
            raise ApiError(
                "DUPLICATE_ID",
                f"pack configuration already exists for sku {sku_id} "
                f"and supplier {supplier_id}",
            )
        self.vendor_packs[(sku_id, supplier_id)] = {
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }

    def _set_sku_order_rules(self, req):
        sku_id = self._req_str(req, "sku_id")
        sku = self._get_sku(sku_id)
        order_multiple = req.get("order_multiple_each")
        supplier_id = req.get("supplier_id")
        moq_each = req.get("moq_each")

        has_multiple = order_multiple is not None
        has_supplier = supplier_id is not None
        has_moq = moq_each is not None
        if has_supplier != has_moq:
            raise ApiError(
                "VALIDATION_ERROR",
                "supplier_id and moq_each must be provided together",
            )
        if not has_multiple and not has_supplier:
            raise ApiError(
                "VALIDATION_ERROR",
                "must provide order_multiple_each or (supplier_id, moq_each)",
            )
        if has_multiple:
            if not _is_strict_int(order_multiple) or order_multiple < 1:
                raise ApiError(
                    "VALIDATION_ERROR",
                    "order_multiple_each must be an integer >= 1",
                )
        if has_supplier:
            if not _is_nonempty_str(supplier_id):
                raise ApiError(
                    "VALIDATION_ERROR",
                    "supplier_id must be a non-empty string",
                )
            # Validates default supplier or registered vendor pack for SKU.
            self._pack_for(sku, supplier_id)
            if not _is_strict_int(moq_each) or moq_each < 1:
                raise ApiError(
                    "VALIDATION_ERROR", "moq_each must be an integer >= 1"
                )

        # All validation passed -> apply atomically.
        if has_multiple:
            self.sku_order_multiple[sku_id] = order_multiple
        if has_supplier:
            self.supplier_moqs[(sku_id, supplier_id)] = moq_each

        return {
            "sku_id": sku_id,
            "order_multiple_each": self._order_multiple_each(sku_id),
            "supplier_moqs": {
                sid: value
                for (sk, sid), value in self.supplier_moqs.items()
                if sk == sku_id
            },
        }

    def _convert_uom(self, req):
        sku_id = self._req_str(req, "sku_id")
        sku = self._get_sku(sku_id)
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        supplier_id = req.get("supplier_id")
        quantity_each = self._to_each_supplier(sku, quantity, unit, supplier_id)
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    def _get_entity(self, req):
        entity_type = req.get("entity_type")
        if not isinstance(entity_type, str) or entity_type not in ENTITY_TYPES:
            raise ApiError(
                "VALIDATION_ERROR",
                f"entity_type must be one of {', '.join(ENTITY_TYPES)}",
            )
        entity_id = self._req_str(req, "id")
        stores = {
            "supplier": self.suppliers,
            "dc": self.dcs,
            "store": self.stores,
            "sku": self.skus,
        }
        entity = stores[entity_type].get(entity_id)
        if entity is None:
            raise ApiError("NOT_FOUND", f"unknown {entity_type}: {entity_id}")
        return dict(entity)

    # ------------------------------------------------------------------
    # Part 2: append-only stock ledger
    # ------------------------------------------------------------------
    def _validate_user_movement_id(self, req):
        movement_id = self._req_str(req, "movement_id")
        if movement_id in self.movement_ids:
            raise ApiError("DUPLICATE_ID", f"movement_id already used: {movement_id}")
        return movement_id

    def _stock_in(self, req):
        movement_id = self._validate_user_movement_id(req)
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        quantity_each = self._to_each(sku, quantity, unit)

        to_bucket = _dc_available(dc_id)
        self._record_movement(
            movement_id, EXTERNAL_VENDOR, to_bucket, sku_id, quantity_each
        )
        return {
            "movement_id": movement_id,
            "from_bucket": EXTERNAL_VENDOR,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def _stock_out(self, req):
        movement_id = self._validate_user_movement_id(req)
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        quantity_each = self._to_each(sku, quantity, unit)

        from_bucket = _dc_available(dc_id)
        if self._balance(from_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {from_bucket} for sku {sku_id}",
            )
        self._record_movement(
            movement_id, from_bucket, OUTBOUND_CONSUMED, sku_id, quantity_each
        )
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": OUTBOUND_CONSUMED,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def _get_balance(self, req):
        bucket = self._req_str(req, "bucket")
        sku_id = self._req_str(req, "sku_id")
        self._get_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self._balance(bucket, sku_id),
        }

    def _export_ledger(self, req):
        return {"movements": [dict(m) for m in self.movements]}

    # ------------------------------------------------------------------
    # Part 2a: ledger reconciliation & drift handling
    # ------------------------------------------------------------------
    def _replayed_balance(self, bucket, sku_id):
        """Recompute a bucket balance purely from the append-only ledger."""
        total = 0
        for movement in self.movements:
            if movement["sku_id"] != sku_id:
                continue
            if movement["to_bucket"] == bucket:
                total += movement["quantity_each"]
            if movement["from_bucket"] == bucket:
                total -= movement["quantity_each"]
        return total

    def _inject_balance_drift(self, req):
        bucket = self._req_str(req, "bucket")
        sku_id = self._req_str(req, "sku_id")
        self._get_sku(sku_id)
        delta_each = req.get("delta_each")
        if not _is_strict_int(delta_each):
            raise ApiError("VALIDATION_ERROR", "delta_each must be an integer")
        if delta_each == 0:
            raise ApiError("VALIDATION_ERROR", "delta_each must be non-zero")

        # Adjust only the materialized projection: no ledger movement.
        self.balances[(bucket, sku_id)] = (
            self._balance(bucket, sku_id) + delta_each
        )
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": self._balance(bucket, sku_id),
        }

    def _reconcile_sku(self, req):
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        self._get_dc(dc_id)
        self._get_sku(sku_id)

        available_bucket = _dc_available(dc_id)
        reserved_bucket = _dc_reserved(dc_id)
        available_materialized = self._balance(available_bucket, sku_id)
        available_replayed = self._replayed_balance(available_bucket, sku_id)
        reserved_materialized = self._balance(reserved_bucket, sku_id)
        reserved_replayed = self._replayed_balance(reserved_bucket, sku_id)

        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        if drift_detected:
            self.frozen_locations.add((dc_id, sku_id))
        frozen = (dc_id, sku_id) in self.frozen_locations

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": frozen,
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def _rebuild_projection(self, req):
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        self._get_dc(dc_id)
        self._get_sku(sku_id)

        available_bucket = _dc_available(dc_id)
        reserved_bucket = _dc_reserved(dc_id)
        available_each = self._replayed_balance(available_bucket, sku_id)
        reserved_each = self._replayed_balance(reserved_bucket, sku_id)
        self.balances[(available_bucket, sku_id)] = available_each
        self.balances[(reserved_bucket, sku_id)] = reserved_each
        self.frozen_locations.discard((dc_id, sku_id))
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }

    # ------------------------------------------------------------------
    # Part 2b: store -> DC affinity routing
    # ------------------------------------------------------------------
    def _set_store_dc_affinity(self, req):
        store_id = self._req_str(req, "store_id")
        self._get_store(store_id)
        dc_priority = req.get("dc_priority")
        if not isinstance(dc_priority, list) or not dc_priority:
            raise ApiError(
                "VALIDATION_ERROR",
                "dc_priority must be a non-empty list of dc_id strings",
            )
        seen = set()
        for dc_id in dc_priority:
            if not _is_nonempty_str(dc_id):
                raise ApiError(
                    "VALIDATION_ERROR",
                    "dc_priority entries must be non-empty strings",
                )
            if dc_id in seen:
                raise ApiError(
                    "VALIDATION_ERROR", f"duplicate dc_id in dc_priority: {dc_id}"
                )
            seen.add(dc_id)
            self._get_dc(dc_id)
        self.store_dc_affinity[store_id] = list(dc_priority)
        return {"store_id": store_id, "dc_priority": list(dc_priority)}

    def _select_dc_full(self, dc_priority, order, aggregated):
        """First affinity DC that is not frozen for any PO SKU and can fulfil all."""
        for dc_id in dc_priority:
            if any((dc_id, sku_id) in self.frozen_locations for sku_id in order):
                continue
            available_bucket = _dc_available(dc_id)
            if all(
                self._balance(available_bucket, sku_id) >= aggregated[sku_id]
                for sku_id in order
            ):
                return dc_id
        raise ApiError(
            "NO_ELIGIBLE_DC",
            "no eligible DC in store affinity can fulfil the order in full",
        )

    def _select_dc_split(self, dc_priority, order, aggregated, multiples=None):
        """Non-frozen affinity DC with the largest immediately fulfilable total."""
        best_dc = None
        best_score = None
        for dc_id in dc_priority:
            if any((dc_id, sku_id) in self.frozen_locations for sku_id in order):
                continue
            available_bucket = _dc_available(dc_id)
            score = 0
            for sku_id in order:
                mult = 1 if multiples is None else multiples.get(sku_id, 1)
                available = self._balance(available_bucket, sku_id)
                fulfilable = min(max(0, available), aggregated[sku_id])
                score += (fulfilable // mult) * mult
            if best_score is None or score > best_score:
                best_score = score
                best_dc = dc_id
        if best_dc is None:
            raise ApiError(
                "NO_ELIGIBLE_DC",
                "no eligible non-frozen DC in store affinity",
            )
        return best_dc

    # ------------------------------------------------------------------
    # Part 3: store replenishment PO submission
    # ------------------------------------------------------------------
    def _submit_po(self, req):
        po_id = self._req_str(req, "po_id")
        if po_id in self.pos:
            raise ApiError("DUPLICATE_ID", f"po already exists: {po_id}")
        store_id = self._req_str(req, "store_id")
        dc_id = req.get("dc_id")
        if dc_id is not None and not _is_nonempty_str(dc_id):
            raise ApiError("VALIDATION_ERROR", "dc_id must be a non-empty string")
        allow_split = False
        if "allow_split" in req:
            raw_allow_split = req.get("allow_split")
            if type(raw_allow_split) is not bool:
                raise ApiError("VALIDATION_ERROR", "allow_split must be a boolean")
            allow_split = raw_allow_split
        unit_price = self._req_int(req, "unit_price", minimum=0)
        expires_at = self._parse_expires_at(req)
        self._get_store(store_id)
        if dc_id is not None:
            self._get_dc(dc_id)

        lines = req.get("lines")
        if not isinstance(lines, list) or not lines:
            raise ApiError("VALIDATION_ERROR", "lines must be a non-empty list")

        aggregated = {}
        order = []
        sku_suppliers = {}
        for line in lines:
            if not isinstance(line, dict):
                raise ApiError("VALIDATION_ERROR", "each line must be a dict")
            sku_id = line.get("sku_id")
            if not _is_nonempty_str(sku_id):
                raise ApiError(
                    "VALIDATION_ERROR", "line sku_id must be a non-empty string"
                )
            quantity = line.get("quantity")
            if not _is_strict_int(quantity):
                raise ApiError("VALIDATION_ERROR", "line quantity must be an integer")
            if quantity <= 0:
                raise ApiError("VALIDATION_ERROR", "line quantity must be > 0")
            unit = line.get("unit")
            if not isinstance(unit, str) or unit not in VALID_UNITS:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"line unit must be one of {', '.join(VALID_UNITS)}",
                )
            sku = self._get_sku(sku_id)
            supplier_id = line.get("supplier_id")
            quantity_each = self._to_each_supplier(
                sku, quantity, unit, supplier_id
            )
            effective_supplier = (
                supplier_id if supplier_id is not None else sku["supplier_id"]
            )
            if sku_id not in aggregated:
                aggregated[sku_id] = 0
                order.append(sku_id)
                sku_suppliers[sku_id] = {}
            aggregated[sku_id] += quantity_each
            per_sku = sku_suppliers[sku_id]
            per_sku[effective_supplier] = (
                per_sku.get(effective_supplier, 0) + quantity_each
            )

        multiples = {}
        for sku_id in order:
            mult = self._order_multiple_each(sku_id)
            if aggregated[sku_id] % mult != 0:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"quantity for sku {sku_id} must be a multiple of {mult}",
                )
            multiples[sku_id] = mult

        total_quantity_each = sum(aggregated[sku_id] for sku_id in order)
        total_cost = total_quantity_each * unit_price
        po_lines = [
            {"sku_id": sku_id, "quantity_each": aggregated[sku_id]} for sku_id in order
        ]
        supplier_costs = self._supplier_costs(sku_suppliers, unit_price)

        dc_priority = None
        if dc_id is None:
            dc_priority = self.store_dc_affinity.get(store_id)
            if not dc_priority:
                raise ApiError(
                    "NO_AFFINITY",
                    f"store {store_id} has no DC affinity configured",
                )

        if not allow_split:
            self._credit_check(store_id, supplier_costs)
            if dc_id is None:
                dc_id = self._select_dc_full(dc_priority, order, aggregated)
            available_bucket = _dc_available(dc_id)
            for sku_id in order:
                if (dc_id, sku_id) in self.frozen_locations:
                    raise ApiError(
                        "FROZEN_LOCATION",
                        f"location (dc={dc_id}, sku={sku_id}) is frozen",
                    )
                if self._balance(available_bucket, sku_id) < aggregated[sku_id]:
                    raise ApiError(
                        "INSUFFICIENT_STOCK",
                        f"insufficient available stock in {available_bucket} for sku {sku_id}",
                    )

            # All checks passed -> apply atomically.
            reserved_bucket = _dc_reserved(dc_id)
            for sku_id in order:
                self._auto_move(
                    available_bucket, reserved_bucket, sku_id, aggregated[sku_id]
                )
            self._charge_credit(store_id, supplier_costs)
            self._record_po_credit(po_id, sku_suppliers)

            record = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "RESERVED",
                "total_cost": total_cost,
                "lines": po_lines,
            }
            self.pos[po_id] = record
            self.po_unit_prices[po_id] = unit_price
            if expires_at is not None:
                self.po_expires[po_id] = expires_at
            self._emit_event(
                "PO_RESERVED",
                po_id,
                store_id,
                dc_id,
                _single_sku_id(order),
                total_quantity_each,
                total_cost,
            )
            return deepcopy(record)

        # ---- allow_split=True -----------------------------------------
        if dc_id is None:
            dc_id = self._select_dc_split(
                dc_priority, order, aggregated, multiples
            )
        for sku_id in order:
            if (dc_id, sku_id) in self.frozen_locations:
                raise ApiError(
                    "FROZEN_LOCATION",
                    f"location (dc={dc_id}, sku={sku_id}) is frozen",
                )
        # The full requested cost per supplier is checked up front.
        self._credit_check(store_id, supplier_costs)

        available_bucket = _dc_available(dc_id)
        reserved_bucket = _dc_reserved(dc_id)
        immediate = {}
        backorder = {}
        for sku_id in order:
            available = self._balance(available_bucket, sku_id)
            mult = multiples[sku_id]
            immediate_each = min(max(0, available), aggregated[sku_id])
            immediate_each = (immediate_each // mult) * mult
            immediate[sku_id] = immediate_each
            backorder[sku_id] = aggregated[sku_id] - immediate_each
        immediate_total = sum(immediate[sku_id] for sku_id in order)
        backorder_total = sum(backorder[sku_id] for sku_id in order)

        if backorder_total == 0:
            # Full availability: single RESERVED PO charging the full cost.
            for sku_id in order:
                self._auto_move(
                    available_bucket, reserved_bucket, sku_id, aggregated[sku_id]
                )
            self._charge_credit(store_id, supplier_costs)
            self._record_po_credit(po_id, sku_suppliers)
            record = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "RESERVED",
                "total_cost": total_cost,
                "lines": po_lines,
            }
            self.pos[po_id] = record
            self.po_unit_prices[po_id] = unit_price
            if expires_at is not None:
                self.po_expires[po_id] = expires_at
            self._emit_event(
                "PO_RESERVED",
                po_id,
                store_id,
                dc_id,
                _single_sku_id(order),
                total_quantity_each,
                total_cost,
            )
            return deepcopy(record)

        if immediate_total == 0:
            # Zero availability: single BACKORDERED PO, no stock and no credit.
            record = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "BACKORDERED",
                "total_cost": 0,
                "lines": po_lines,
            }
            self.pos[po_id] = record
            self.po_unit_prices[po_id] = unit_price
            self._emit_event(
                "PO_RESERVED",
                po_id,
                store_id,
                dc_id,
                _single_sku_id(order),
                0,
                0,
            )
            return deepcopy(record)

        # Partial availability: split into an immediate and a backorder child.
        immediate_child_id = f"{po_id}-A"
        backorder_child_id = f"{po_id}-B"
        for child_id in (immediate_child_id, backorder_child_id):
            if child_id in self.pos:
                raise ApiError(
                    "DUPLICATE_ID", f"po already exists: {child_id}"
                )
        immediate_lines = [
            {"sku_id": sku_id, "quantity_each": immediate[sku_id]}
            for sku_id in order
            if immediate[sku_id] > 0
        ]
        backorder_lines = [
            {"sku_id": sku_id, "quantity_each": backorder[sku_id]}
            for sku_id in order
            if backorder[sku_id] > 0
        ]
        immediate_cost = immediate_total * unit_price
        backorder_cost = backorder_total * unit_price

        # Only the immediately reserved portion is charged, per supplier.
        immediate_breakdown = {}
        for sku_id in order:
            if immediate[sku_id] > 0:
                taken = self._split_breakdown_quantity(
                    sku_suppliers[sku_id], immediate[sku_id]
                )
                if taken:
                    immediate_breakdown[sku_id] = taken
        immediate_supplier_costs = self._supplier_costs(
            immediate_breakdown, unit_price
        )

        for sku_id in order:
            if immediate[sku_id] > 0:
                self._auto_move(
                    available_bucket, reserved_bucket, sku_id, immediate[sku_id]
                )
        self._charge_credit(store_id, immediate_supplier_costs)
        self._record_po_credit(immediate_child_id, immediate_breakdown)

        immediate_child = {
            "po_id": immediate_child_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": immediate_cost,
            "lines": immediate_lines,
        }
        backorder_child = {
            "po_id": backorder_child_id,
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
            "total_cost": immediate_cost,
            "lines": po_lines,
            "children": [immediate_child_id, backorder_child_id],
        }
        self.pos[immediate_child_id] = immediate_child
        self.pos[backorder_child_id] = backorder_child
        self.pos[po_id] = root
        self.po_unit_prices[immediate_child_id] = unit_price
        self.po_unit_prices[backorder_child_id] = unit_price
        self.po_unit_prices[po_id] = unit_price
        self.po_parent[immediate_child_id] = po_id
        self.po_parent[backorder_child_id] = po_id
        if expires_at is not None:
            # A split root's TTL applies to the RESERVED child.
            self.po_expires[immediate_child_id] = expires_at
        self._emit_event(
            "PO_RESERVED",
            immediate_child_id,
            store_id,
            dc_id,
            _single_sku_id([line["sku_id"] for line in immediate_lines]),
            immediate_total,
            immediate_cost,
        )
        return deepcopy(root)

    def _get_po(self, req):
        po_id = self._req_str(req, "po_id")
        record = self.pos.get(po_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {po_id}")
        return deepcopy(record)

    # ------------------------------------------------------------------
    # Part 4: inbound supplier receiving
    # ------------------------------------------------------------------
    def _create_supplier_po(self, req):
        spo_id = self._req_str(req, "spo_id")
        if spo_id in self.supplier_pos:
            raise ApiError("DUPLICATE_ID", f"supplier po already exists: {spo_id}")
        supplier_id = self._req_str(req, "supplier_id")
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)

        self._get_supplier(supplier_id)
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        units_per_case, cases_per_pallet = self._pack_for(sku, supplier_id)
        ordered_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )
        if ordered_each % units_per_case != 0:
            raise ApiError(
                "VALIDATION_ERROR",
                f"ordered quantity {ordered_each} must be a multiple of "
                f"units_per_case {units_per_case}",
            )
        moq_each = self._moq_each(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise ApiError(
                "VALIDATION_ERROR",
                f"ordered quantity {ordered_each} is below moq_each {moq_each}",
            )
        record = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": "CREATED",
        }
        self.supplier_pos[spo_id] = record
        return dict(record)

    def _acknowledge_supplier_po(self, req):
        spo_id = self._req_str(req, "spo_id")
        record = self.supplier_pos.get(spo_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        if record["status"] != "CREATED":
            raise ApiError(
                "INVALID_STATUS",
                f"supplier po {spo_id} cannot be acknowledged from status {record['status']}",
            )
        record["status"] = "ACKNOWLEDGED"
        return dict(record)

    def _receive_supplier_goods(self, req):
        grn_id = self._req_str(req, "grn_id")
        if grn_id in self.grns:
            raise ApiError("DUPLICATE_ID", f"grn already exists: {grn_id}")
        spo_id = self._req_str(req, "spo_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)

        record = self.supplier_pos.get(spo_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        if record["status"] not in ("ACKNOWLEDGED", "PARTIALLY_RECEIVED"):
            raise ApiError(
                "INVALID_STATUS",
                f"supplier po {spo_id} cannot receive in status {record['status']}",
            )
        sku = self._get_sku(record["sku_id"])
        quantity_each = self._to_each_supplier(
            sku, quantity, unit, record["supplier_id"]
        )
        if record["received_each"] + quantity_each > record["ordered_each"]:
            raise ApiError(
                "OVER_RECEIPT",
                f"receiving {quantity_each} would exceed ordered {record['ordered_each']}",
            )

        dc_id = record["dc_id"]
        self._auto_move(
            EXTERNAL_VENDOR, _dc_available(dc_id), record["sku_id"], quantity_each
        )
        record["received_each"] += quantity_each
        if record["received_each"] == record["ordered_each"]:
            record["status"] = "RECEIVED"
        else:
            record["status"] = "PARTIALLY_RECEIVED"
        self.grns[grn_id] = {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "quantity_each": quantity_each,
        }
        self._emit_event(
            "SPO_RECEIVED",
            spo_id,
            None,
            dc_id,
            record["sku_id"],
            quantity_each,
            0,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": record["sku_id"],
            "received_each": quantity_each,
            "total_received_each": record["received_each"],
            "status": record["status"],
        }

    # ------------------------------------------------------------------
    # Part 4a: dock-to-staging cross-docking
    # ------------------------------------------------------------------
    def _po_unit_price(self, po_id):
        return self.po_unit_prices.get(po_id, 0)

    def _receive_cross_dock(self, req):
        grn_id = self._req_str(req, "grn_id")
        if grn_id in self.grns:
            raise ApiError("DUPLICATE_ID", f"grn already exists: {grn_id}")
        spo_id = self._req_str(req, "spo_id")
        target_po_id = self._req_str(req, "target_po_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)

        spo = self.supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError("NOT_FOUND", f"unknown spo_id: {spo_id}")
        if spo["status"] not in ("ACKNOWLEDGED", "PARTIALLY_RECEIVED"):
            raise ApiError(
                "INVALID_STATUS",
                f"supplier po {spo_id} cannot receive in status {spo['status']}",
            )

        target_po = self.pos.get(target_po_id)
        if target_po is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {target_po_id}")
        if target_po.get("status") != "BACKORDERED":
            raise ApiError(
                "INVALID_STATUS",
                f"po {target_po_id} cannot be cross-docked from status "
                f"{target_po.get('status')}",
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        if target_po.get("dc_id") != dc_id:
            raise ApiError(
                "VALIDATION_ERROR",
                f"po {target_po_id} is not destined for dc {dc_id}",
            )
        matching_lines = [
            line
            for line in target_po.get("lines", [])
            if line.get("sku_id") == sku_id
        ]
        if len(matching_lines) != 1:
            raise ApiError(
                "VALIDATION_ERROR",
                f"po {target_po_id} must have exactly one line for sku {sku_id}",
            )
        if (dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={dc_id}, sku={sku_id}) is frozen",
            )

        sku = self._get_sku(sku_id)
        quantity_each = self._to_each_supplier(
            sku, quantity, unit, spo["supplier_id"]
        )
        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise ApiError(
                "OVER_RECEIPT",
                f"receiving {quantity_each} would exceed ordered "
                f"{spo['ordered_each']}",
            )
        target_line = matching_lines[0]
        line_each = target_line["quantity_each"]
        if quantity_each > line_each:
            raise ApiError(
                "OVER_RECEIPT",
                f"cross-dock quantity {quantity_each} exceeds backordered "
                f"quantity {line_each} on po {target_po_id}",
            )

        store_id = target_po["store_id"]
        self._get_store(store_id)
        unit_price = self._po_unit_price(target_po_id)
        total_cost = quantity_each * unit_price
        supplier_id = spo["supplier_id"]
        cross_dock_costs = {supplier_id: total_cost}
        self._credit_check(store_id, cross_dock_costs)

        # All checks passed -> apply atomically.
        inbound_dock = _dc_inbound_dock(dc_id)
        outbound_staging = _dc_outbound_staging(dc_id)
        self._auto_move(EXTERNAL_VENDOR, inbound_dock, sku_id, quantity_each)
        self._auto_move(inbound_dock, outbound_staging, sku_id, quantity_each)

        spo["received_each"] += quantity_each
        if spo["received_each"] == spo["ordered_each"]:
            spo["status"] = "RECEIVED"
        else:
            spo["status"] = "PARTIALLY_RECEIVED"

        self._charge_credit(store_id, cross_dock_costs)
        cross_dock_breakdown = {sku_id: {supplier_id: quantity_each}}

        if quantity_each == line_each:
            # Full cross-dock: the entire backordered line is now staged.
            target_po["status"] = "STAGED"
            target_po["staged_po_id"] = target_po_id
            target_po["remaining_backorder_each"] = 0
            if len(target_po.get("lines", [])) == 1:
                # Keep the PO cost aligned with the credit actually charged
                # so cancellation / expiry refunds the right amount.
                target_po["total_cost"] = quantity_each * unit_price
            self._record_po_credit(target_po_id, cross_dock_breakdown)
            staged_po_id = target_po_id
            remaining_backorder_each = 0
        else:
            # Partial cross-dock: split off a staged child PO.
            prefix = f"{target_po_id}-CD-"
            seq = 1
            while f"{prefix}{seq}" in self.pos:
                seq += 1
            child_id = f"{prefix}{seq}"
            remaining_backorder_each = line_each - quantity_each
            target_line["quantity_each"] = remaining_backorder_each
            target_po["status"] = "BACKORDERED"
            target_po["total_cost"] = (
                remaining_backorder_each * unit_price
                if remaining_backorder_each > 0
                else 0
            )
            target_po["staged_po_id"] = child_id
            target_po["remaining_backorder_each"] = remaining_backorder_each
            child = {
                "po_id": child_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "STAGED",
                "total_cost": quantity_each * unit_price,
                "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
            }
            self.pos[child_id] = child
            self.po_unit_prices[child_id] = unit_price
            self._record_po_credit(child_id, cross_dock_breakdown)
            staged_po_id = child_id

        self.grns[grn_id] = {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "quantity_each": quantity_each,
        }
        self._emit_event(
            "PO_STAGED",
            staged_po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_cost,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining_backorder_each,
            "spo_status": spo["status"],
        }

    # ------------------------------------------------------------------
    # Part 5: WMS dispatch ingestion & idempotency
    # ------------------------------------------------------------------
    def _ingest_wms_dispatch(self, req):
        event_id = self._req_str(req, "event_id")
        idempotency_key = self._req_str(req, "idempotency_key")
        po_id = self._req_str(req, "po_id")
        shipment_id = self._req_str(req, "shipment_id")

        cached = self.dispatch_event_cache.get(event_id)
        if cached is None:
            cached = self.dispatch_key_cache.get(idempotency_key)
        if cached is not None:
            return deepcopy(cached)

        record = self.pos.get(po_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {po_id}")
        status = record["status"]
        if status not in ("RESERVED", "RECEIPT_PENDING_DISPATCH", "STAGED"):
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} cannot be dispatched from status {status}",
            )
        if status == "RECEIPT_PENDING_DISPATCH":
            if record.get("pending_receipt_shipment_id") != shipment_id:
                raise ApiError(
                    "SHIPMENT_MISMATCH",
                    f"shipment_id {shipment_id} does not match pending store receipt "
                    f"{record.get('pending_receipt_shipment_id')} for po {po_id}",
                )

        dc_id = record["dc_id"]
        reserved_bucket = _dc_reserved(dc_id)
        source_bucket = (
            _dc_outbound_staging(dc_id) if status == "STAGED" else reserved_bucket
        )
        for line in record["lines"]:
            if self._balance(source_bucket, line["sku_id"]) < line["quantity_each"]:
                kind = "staged" if status == "STAGED" else "reserved"
                raise ApiError(
                    "INSUFFICIENT_STOCK",
                    f"insufficient {kind} stock in {source_bucket} "
                    f"for sku {line['sku_id']}",
                )

        total_dispatched_each = 0
        if status in ("RESERVED", "STAGED"):
            for line in record["lines"]:
                self._auto_move(
                    source_bucket, IN_TRANSIT, line["sku_id"], line["quantity_each"]
                )
                total_dispatched_each += line["quantity_each"]
            record["status"] = "DISPATCHED"
            record["shipment_id"] = shipment_id
            response_status = "DISPATCHED"
        else:
            # Out-of-order: the store receipt already arrived. Apply both
            # ledger legs atomically so IN_TRANSIT never goes negative.
            on_hand_bucket = _store_on_hand(record["store_id"])
            for line in record["lines"]:
                sku_id = line["sku_id"]
                quantity_each = line["quantity_each"]
                self._auto_move(
                    reserved_bucket, IN_TRANSIT, sku_id, quantity_each
                )
                self._auto_move(
                    IN_TRANSIT, on_hand_bucket, sku_id, quantity_each
                )
                total_dispatched_each += quantity_each
            record["status"] = "DELIVERED"
            record["shipment_id"] = shipment_id
            record.pop("pending_receipt_shipment_id", None)
            response_status = "DELIVERED"

        self._emit_event(
            "PO_DISPATCHED",
            po_id,
            record["store_id"],
            dc_id,
            _single_sku_id([line["sku_id"] for line in record["lines"]]),
            total_dispatched_each,
            record["total_cost"],
        )

        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": response_status,
            "total_dispatched_each": total_dispatched_each,
        }
        self.dispatch_event_cache[event_id] = deepcopy(data)
        self.dispatch_key_cache[idempotency_key] = deepcopy(data)
        return deepcopy(data)

    # ------------------------------------------------------------------
    # Part 5a: store receipt ingestion (order-independent)
    # ------------------------------------------------------------------
    def _ingest_store_receipt(self, req):
        event_id = self._req_str(req, "event_id")
        idempotency_key = self._req_str(req, "idempotency_key")
        po_id = self._req_str(req, "po_id")
        shipment_id = self._req_str(req, "shipment_id")

        cached = self.receipt_event_cache.get(event_id)
        if cached is None:
            cached = self.receipt_key_cache.get(idempotency_key)
        if cached is not None:
            return deepcopy(cached)

        record = self.pos.get(po_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {po_id}")

        status = record["status"]
        store_id = record["store_id"]
        total_received_each = sum(
            line["quantity_each"] for line in record["lines"]
        )

        if status == "DISPATCHED":
            dispatched_shipment_id = record.get("shipment_id")
            if dispatched_shipment_id != shipment_id:
                raise ApiError(
                    "SHIPMENT_MISMATCH",
                    f"shipment_id {shipment_id} does not match dispatched shipment "
                    f"{dispatched_shipment_id} for po {po_id}",
                )
            for line in record["lines"]:
                if self._balance(IN_TRANSIT, line["sku_id"]) < line["quantity_each"]:
                    raise ApiError(
                        "INSUFFICIENT_STOCK",
                        f"insufficient stock in {IN_TRANSIT} for sku {line['sku_id']}",
                    )
            on_hand_bucket = _store_on_hand(store_id)
            for line in record["lines"]:
                self._auto_move(
                    IN_TRANSIT,
                    on_hand_bucket,
                    line["sku_id"],
                    line["quantity_each"],
                )
            record["status"] = "DELIVERED"
            self._emit_event(
                "GOODS_RECEIVED",
                po_id,
                store_id,
                record["dc_id"],
                _single_sku_id([line["sku_id"] for line in record["lines"]]),
                total_received_each,
                record["total_cost"],
            )
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": "DELIVERED",
                "total_received_each": total_received_each,
                "anomaly": None,
            }
        elif status == "RESERVED":
            # Out-of-order: hold the receipt until the dispatch event lands.
            record["pending_receipt_shipment_id"] = shipment_id
            record["status"] = "RECEIPT_PENDING_DISPATCH"
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": "RECEIPT_PENDING_DISPATCH",
                "total_received_each": total_received_each,
                "anomaly": "OUT_OF_ORDER_RECEIPT",
            }
        else:
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} cannot receive a store receipt from status {status}",
            )

        self.receipt_event_cache[event_id] = deepcopy(data)
        self.receipt_key_cache[idempotency_key] = deepcopy(data)
        return deepcopy(data)

    # ------------------------------------------------------------------
    # Part 5b: store receipt discrepancies
    # ------------------------------------------------------------------
    def _record_store_discrepancy_receipt(self, req):
        receipt_id = self._req_str(req, "receipt_id")
        if receipt_id in self.discrepancy_receipts:
            raise ApiError(
                "DUPLICATE_ID",
                f"discrepancy receipt already exists: {receipt_id}",
            )
        po_id = self._req_str(req, "po_id")
        sku_id = self._req_str(req, "sku_id")
        good_each = self._req_int(req, "good_each", minimum=0)
        damaged_each = self._req_int(req, "damaged_each", minimum=0)

        record = self.pos.get(po_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {po_id}")
        if record["status"] != "DISPATCHED":
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} cannot receive a discrepancy receipt from status "
                f"{record['status']}",
            )

        shipped_each = None
        for line in record["lines"]:
            if line["sku_id"] == sku_id:
                shipped_each = line["quantity_each"]
                break
        if shipped_each is None:
            raise ApiError(
                "NOT_FOUND", f"po {po_id} has no line for sku {sku_id}"
            )
        if good_each + damaged_each > shipped_each:
            raise ApiError(
                "VALIDATION_ERROR",
                "good_each + damaged_each exceeds shipped quantity "
                f"{shipped_each}",
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        total_out_each = good_each + loss_each
        if self._balance(IN_TRANSIT, sku_id) < total_out_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {IN_TRANSIT} for sku {sku_id}",
            )

        store_id = record["store_id"]
        on_hand_bucket = _store_on_hand(store_id)
        if good_each > 0:
            self._auto_move(IN_TRANSIT, on_hand_bucket, sku_id, good_each)
        if loss_each > 0:
            self._auto_move(IN_TRANSIT, LOSS_UNSELLABLE, sku_id, loss_each)

        status = "DELIVERED_WITH_DISCREPANCY" if loss_each > 0 else "DELIVERED"
        record["status"] = status
        data = {
            "receipt_id": receipt_id,
            "po_id": po_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "shipped_each": shipped_each,
            "good_each": good_each,
            "damaged_each": damaged_each,
            "short_each": short_each,
            "status": status,
        }
        self.discrepancy_receipts[receipt_id] = deepcopy(data)
        self._emit_event(
            "DISCREPANCY_RECORDED",
            po_id,
            store_id,
            record["dc_id"],
            sku_id,
            loss_each,
            loss_each * self._po_unit_price(po_id),
        )
        return deepcopy(data)

    # ------------------------------------------------------------------
    # Part 5c: reverse logistics (RMA)
    # ------------------------------------------------------------------
    def _create_rma(self, req):
        rma_id = self._req_str(req, "rma_id")
        if rma_id in self.rmas:
            raise ApiError("DUPLICATE_ID", f"rma already exists: {rma_id}")
        store_id = self._req_str(req, "store_id")
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        unit_credit = self._req_int(req, "unit_credit", minimum=0)
        reason = self._req_str(req, "reason")

        self._get_store(store_id)
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        quantity_each = self._to_each(sku, quantity, unit)

        from_bucket = _store_on_hand(store_id)
        if self._balance(from_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {from_bucket} for sku {sku_id}",
            )

        to_bucket = _dc_quarantine(dc_id)
        self._auto_move(from_bucket, to_bucket, sku_id, quantity_each)

        total_credit = quantity_each * unit_credit
        record = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": total_credit,
            "reason": reason,
            "status": "IN_QUARANTINE",
        }
        self.rmas[rma_id] = record
        self._emit_event(
            "RMA_CREATED",
            rma_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_credit,
        )
        return dict(record)

    def _dispose_rma(self, req):
        rma_id = self._req_str(req, "rma_id")
        disposition = req.get("disposition")
        if not isinstance(disposition, str) or disposition not in VALID_DISPOSITIONS:
            raise ApiError(
                "VALIDATION_ERROR",
                f"disposition must be one of {', '.join(VALID_DISPOSITIONS)}",
            )
        record = self.rmas.get(rma_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown rma_id: {rma_id}")
        if record["status"] != "IN_QUARANTINE":
            raise ApiError(
                "INVALID_STATUS",
                f"rma {rma_id} cannot be disposed from status {record['status']}",
            )

        dc_id = record["dc_id"]
        sku_id = record["sku_id"]
        quantity_each = record["quantity_each"]
        quarantine_bucket = _dc_quarantine(dc_id)
        if self._balance(quarantine_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {quarantine_bucket} for sku {sku_id}",
            )

        if disposition == "RESTOCK":
            if (dc_id, sku_id) in self.frozen_locations:
                raise ApiError(
                    "FROZEN_LOCATION",
                    f"location (dc={dc_id}, sku={sku_id}) is frozen",
                )
            self._auto_move(
                quarantine_bucket, _dc_available(dc_id), sku_id, quantity_each
            )
            record["status"] = "RESTOCKED"
        else:
            sku = self._get_sku(sku_id)
            self._auto_move(
                quarantine_bucket,
                _vendor_credit(sku["supplier_id"]),
                sku_id,
                quantity_each,
            )
            record["status"] = "RETURNED_TO_VENDOR"

        store_id = record["store_id"]
        # The RMA credit belongs to the (store, SKU supplier) bucket.
        self._refund_credit(
            store_id,
            self._default_supplier_for_sku(sku_id),
            record["total_credit"],
        )
        self._emit_event(
            "RMA_DISPOSED",
            rma_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            record["total_credit"],
        )

        data = dict(record)
        data["store_credit_used"] = self._store_credit_used_total(store_id)
        return data

    # ------------------------------------------------------------------
    # Part 6: inter-DC stock transfers
    # ------------------------------------------------------------------
    def _initiate_dc_transfer(self, req):
        transfer_id = self._req_str(req, "transfer_id")
        if transfer_id in self.transfers:
            raise ApiError("DUPLICATE_ID", f"transfer already exists: {transfer_id}")
        from_dc_id = self._req_str(req, "from_dc_id")
        to_dc_id = self._req_str(req, "to_dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)

        self._get_dc(from_dc_id)
        self._get_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise ApiError(
                "VALIDATION_ERROR",
                "from_dc_id and to_dc_id must be distinct",
            )
        sku = self._get_sku(sku_id)
        quantity_each = self._to_each(sku, quantity, unit)

        if (from_dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={from_dc_id}, sku={sku_id}) is frozen",
            )
        if (to_dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={to_dc_id}, sku={sku_id}) is frozen",
            )

        available_bucket = _dc_available(from_dc_id)
        if self._balance(available_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {available_bucket} for sku {sku_id}",
            )

        self._auto_move(
            available_bucket, IN_TRANSIT_INTER_DC, sku_id, quantity_each
        )
        record = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": "IN_TRANSIT",
        }
        self.transfers[transfer_id] = record
        return dict(record)

    def _complete_dc_transfer(self, req):
        transfer_id = self._req_str(req, "transfer_id")
        record = self.transfers.get(transfer_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown transfer_id: {transfer_id}")
        if record["status"] != "IN_TRANSIT":
            raise ApiError(
                "INVALID_STATUS",
                f"transfer {transfer_id} cannot complete from status "
                f"{record['status']}",
            )

        to_dc_id = record["to_dc_id"]
        sku_id = record["sku_id"]
        if (to_dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={to_dc_id}, sku={sku_id}) is frozen",
            )

        quantity_each = record["quantity_each"]
        if self._balance(IN_TRANSIT_INTER_DC, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient stock in {IN_TRANSIT_INTER_DC} for sku {sku_id}",
            )

        self._auto_move(
            IN_TRANSIT_INTER_DC, _dc_available(to_dc_id), sku_id, quantity_each
        )
        record["status"] = "COMPLETED"
        return deepcopy(record)

    def _get_transfer(self, req):
        transfer_id = self._req_str(req, "transfer_id")
        record = self.transfers.get(transfer_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown transfer_id: {transfer_id}")
        return deepcopy(record)

    # ------------------------------------------------------------------
    # Part 7: priority fair-share allocation
    # ------------------------------------------------------------------
    @staticmethod
    def _fair_share_allocate(entries, pool):
        """Deterministic tier-weighted rationing of ``pool`` whole ``Each``.

        ``entries`` is a list of ``(store_id, tier, requested_each)`` tuples.
        Returns a list of ``allocated_each`` values aligned with ``entries``.
        """
        count = len(entries)
        weights = [TIER_WEIGHTS[tier] for _, tier, _ in entries]
        needs = [requested for _, _, requested in entries]
        allocated = [0] * count
        total_requested = sum(needs)

        if total_requested <= pool:
            return list(needs)

        remaining = pool

        # Iterative whole-Each weighted distribution over unsatisfied stores.
        while remaining > 0:
            active = [i for i in range(count) if needs[i] > 0]
            if not active:
                break
            active_weight_sum = sum(weights[i] for i in active)
            grants = {}
            progress = False
            for i in active:
                share = (remaining * weights[i]) // active_weight_sum
                grant = share if share < needs[i] else needs[i]
                grants[i] = grant
                if grant > 0:
                    progress = True
            if not progress:
                break
            for i in active:
                grant = grants[i]
                allocated[i] += grant
                needs[i] -= grant
                remaining -= grant

        # Hand out leftover single Each units in priority order.
        while remaining > 0:
            unsatisfied = [i for i in range(count) if needs[i] > 0]
            if not unsatisfied:
                break
            unsatisfied.sort(key=lambda i: (-weights[i], entries[i][0]))
            for i in unsatisfied:
                if remaining <= 0:
                    break
                allocated[i] += 1
                needs[i] -= 1
                remaining -= 1

        return allocated

    def _allocate_fair_share(self, req):
        allocation_id = self._req_str(req, "allocation_id")
        if allocation_id in self.allocations:
            raise ApiError(
                "DUPLICATE_ID", f"allocation already exists: {allocation_id}"
            )
        expires_at = self._parse_expires_at(req)
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        if (dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={dc_id}, sku={sku_id}) is frozen",
            )

        raw_requests = req.get("requests")
        if not isinstance(raw_requests, list) or not raw_requests:
            raise ApiError("VALIDATION_ERROR", "requests must be a non-empty list")

        entries = []
        seen_stores = set()
        for entry in raw_requests:
            if not isinstance(entry, dict):
                raise ApiError("VALIDATION_ERROR", "each request must be a dict")
            store_id = entry.get("store_id")
            if not _is_nonempty_str(store_id):
                raise ApiError(
                    "VALIDATION_ERROR",
                    "request store_id must be a non-empty string",
                )
            if store_id in seen_stores:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"duplicate store_id in requests: {store_id}",
                )
            store = self._get_store(store_id)
            quantity = entry.get("quantity")
            if not _is_strict_int(quantity):
                raise ApiError(
                    "VALIDATION_ERROR", "request quantity must be an integer"
                )
            if quantity <= 0:
                raise ApiError(
                    "VALIDATION_ERROR", "request quantity must be > 0"
                )
            unit = entry.get("unit")
            if not isinstance(unit, str) or unit not in VALID_UNITS:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"request unit must be one of {', '.join(VALID_UNITS)}",
                )
            seen_stores.add(store_id)
            requested_each = self._to_each(sku, quantity, unit)
            entries.append((store_id, store["tier"], requested_each))

        mult = self._order_multiple_each(sku_id)
        for store_id, _tier, requested_each in entries:
            if requested_each % mult != 0:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"requested quantity {requested_each} for store {store_id} "
                    f"must be a multiple of {mult}",
                )

        available_bucket = _dc_available(dc_id)
        reserved_bucket = _dc_reserved(dc_id)
        available_each = self._balance(available_bucket, sku_id)
        pool_each = available_each if available_each > 0 else 0
        # Allocate in whole multiples of ``mult``; any remainder below one
        # multiple stays behind in the DC available bucket.
        pool_units = pool_each // mult
        unit_entries = [
            (store_id, tier, requested_each // mult)
            for store_id, tier, requested_each in entries
        ]
        allocated_units = self._fair_share_allocate(unit_entries, pool_units)
        allocated = [units * mult for units in allocated_units]

        allocations = []
        total_allocated_each = 0
        for (store_id, tier, requested_each), allocated_each in zip(
            entries, allocated
        ):
            if allocated_each > 0:
                self._auto_move(
                    available_bucket, reserved_bucket, sku_id, allocated_each
                )
            total_allocated_each += allocated_each
            allocations.append(
                {
                    "store_id": store_id,
                    "tier": tier,
                    "requested_each": requested_each,
                    "allocated_each": allocated_each,
                }
            )

        data = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated_each,
            "allocations": allocations,
        }
        self.allocations[allocation_id] = deepcopy(data)
        self.allocation_status[allocation_id] = "ACTIVE"
        if expires_at is not None:
            self.allocation_expires[allocation_id] = expires_at
        return data

    # ------------------------------------------------------------------
    # Part 8: batch & FEFO lot management
    # ------------------------------------------------------------------
    def _lots_at(self, dc_id, sku_id):
        """All lots located at ``(dc_id, sku_id)``."""
        return [
            lot
            for lot in self.lots.values()
            if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
        ]

    def _receive_lot(self, req):
        lot_id = self._req_str(req, "lot_id")
        if lot_id in self.lots:
            raise ApiError("DUPLICATE_ID", f"lot already exists: {lot_id}")
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        expiry_date = self._req_date(req, "expiry_date")

        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        supplier_id = req.get("supplier_id")
        units_per_case, cases_per_pallet = self._pack_for(sku, supplier_id)
        if (dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={dc_id}, sku={sku_id}) is frozen",
            )
        quantity_each = self._to_each_pack(
            units_per_case, cases_per_pallet, quantity, unit
        )

        self._auto_move(
            EXTERNAL_VENDOR, _dc_available(dc_id), sku_id, quantity_each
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
        return {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": quantity_each,
            "reserved_each": 0,
            "expired_each": 0,
        }

    def _reserve_fefo_po(self, req):
        po_id = self._req_str(req, "po_id")
        if po_id in self.pos:
            raise ApiError("DUPLICATE_ID", f"po already exists: {po_id}")
        store_id = self._req_str(req, "store_id")
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        unit_price = self._req_int(req, "unit_price", minimum=0)
        expires_at = self._parse_expires_at(req)
        as_of_date = self._resolve_as_of_date(req)

        self._get_store(store_id)
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        if (dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={dc_id}, sku={sku_id}) is frozen",
            )

        quantity_each = self._to_each(sku, quantity, unit)
        mult = self._order_multiple_each(sku_id)
        if quantity_each % mult != 0:
            raise ApiError(
                "VALIDATION_ERROR",
                f"quantity {quantity_each} for sku {sku_id} must be a multiple of {mult}",
            )
        total_cost = quantity_each * unit_price

        credit_supplier_id = sku["supplier_id"]
        fefo_costs = {credit_supplier_id: total_cost}
        self._credit_check(store_id, fefo_costs)

        eligible = sorted(
            (
                lot
                for lot in self._lots_at(dc_id, sku_id)
                if lot["available_each"] > 0 and lot["expiry_date"] > as_of_date
            ),
            key=lambda lot: (lot["expiry_date"], lot["lot_id"]),
        )
        eligible_each = sum(lot["available_each"] for lot in eligible)
        if eligible_each < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient non-expired lot stock at (dc={dc_id}, sku={sku_id})",
            )

        # Every check passed -> apply atomically.
        remaining = quantity_each
        picks = []
        for lot in eligible:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            picks.append((lot, take))
            remaining -= take

        available_bucket = _dc_available(dc_id)
        reserved_bucket = _dc_reserved(dc_id)
        lot_allocations = []
        for lot, take in picks:
            lot["available_each"] -= take
            lot["reserved_each"] += take
            self._auto_move(available_bucket, reserved_bucket, sku_id, take)
            lot_allocations.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": take,
                }
            )
        self._charge_credit(store_id, fefo_costs)
        self._record_po_credit(
            po_id, {sku_id: {credit_supplier_id: quantity_each}}
        )

        record = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self.pos[po_id] = record
        self.po_unit_prices[po_id] = unit_price
        self.po_lot_allocations[po_id] = [
            dict(entry) for entry in lot_allocations
        ]
        if expires_at is not None:
            self.po_expires[po_id] = expires_at
        self._emit_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_cost,
        )
        return {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": [dict(entry) for entry in lot_allocations],
        }

    def _quarantine_expired_lots(self, req):
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        as_of_date = self._resolve_as_of_date(req)
        self._get_dc(dc_id)
        self._get_sku(sku_id)

        expired = sorted(
            (
                lot
                for lot in self._lots_at(dc_id, sku_id)
                if lot["available_each"] > 0 and lot["expiry_date"] <= as_of_date
            ),
            key=lambda lot: lot["lot_id"],
        )

        available_bucket = _dc_available(dc_id)
        quarantined_total = 0
        quarantined_lots = []
        for lot in expired:
            moved_each = lot["available_each"]
            self._auto_move(available_bucket, LOSS_EXPIRED, sku_id, moved_each)
            lot["available_each"] = 0
            lot["expired_each"] += moved_each
            quarantined_total += moved_each
            quarantined_lots.append(
                {"lot_id": lot["lot_id"], "quarantined_each": moved_each}
            )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_total,
            "lots": quarantined_lots,
        }

    # ------------------------------------------------------------------
    # Part 9: cross-echelon available-to-promise (read-only)
    # ------------------------------------------------------------------
    def _get_atp(self, req):
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        as_of_date = req.get("as_of_date")
        if as_of_date is not None and not _is_iso_date(as_of_date):
            raise ApiError(
                "VALIDATION_ERROR",
                "as_of_date must be a valid ISO date (YYYY-MM-DD)",
            )
        if as_of_date is None:
            # Optional defaulting: fall back to the business clock, and
            # preserve legacy behaviour (no expiry filter) when unset.
            as_of_date = self.clock
        self._get_dc(dc_id)
        self._get_sku(sku_id)

        available_each = self._balance(_dc_available(dc_id), sku_id)
        reserved_each = self._balance(_dc_reserved(dc_id), sku_id)

        lots_at_location = self._lots_at(dc_id, sku_id)
        if as_of_date is not None:
            expired_each = sum(
                lot["available_each"]
                for lot in lots_at_location
                if lot["expiry_date"] <= as_of_date
            )
            available_each -= expired_each

        inbound_po_each = 0
        for spo in self.supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] in INBOUND_PO_STATUSES:
                inbound_po_each += spo["ordered_each"] - spo["received_each"]

        in_transit_in_each = 0
        for transfer in self.transfers.values():
            if (
                transfer["to_dc_id"] == dc_id
                and transfer["sku_id"] == sku_id
                and transfer["status"] == "IN_TRANSIT"
            ):
                in_transit_in_each += transfer["quantity_each"]

        backordered_each = 0
        for record in self.pos.values():
            if record.get("dc_id") != dc_id:
                continue
            if record.get("status") != "BACKORDERED":
                continue
            for line in record.get("lines", []):
                if line["sku_id"] == sku_id:
                    backordered_each += line["quantity_each"]

        lot_entries = [
            {
                "lot_id": lot["lot_id"],
                "expiry_date": lot["expiry_date"],
                "available_each": lot["available_each"],
            }
            for lot in lots_at_location
            if lot["available_each"] > 0
            and (as_of_date is None or lot["expiry_date"] > as_of_date)
        ]
        lot_entries.sort(key=lambda entry: (entry["expiry_date"], entry["lot_id"]))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": (
                available_each
                + inbound_po_each
                + in_transit_in_each
                - backordered_each
            ),
            "lots": lot_entries,
        }

    # ------------------------------------------------------------------
    # Part 10: cross-dock available-to-promise (read-only)
    # ------------------------------------------------------------------
    def _get_cross_dock_atp(self, req):
        dc_id = self._req_str(req, "dc_id")
        sku_id = self._req_str(req, "sku_id")
        as_of_date = self._resolve_as_of_date(req)
        self._get_dc(dc_id)
        self._get_sku(sku_id)

        available_each = self._balance(_dc_available(dc_id), sku_id)
        for lot in self._lots_at(dc_id, sku_id):
            if lot["expiry_date"] <= as_of_date:
                available_each -= lot["available_each"]

        staged_each = self._balance(_dc_outbound_staging(dc_id), sku_id)
        inbound_dock_each = self._balance(_dc_inbound_dock(dc_id), sku_id)

        inbound_po_each = 0
        for spo in self.supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] in INBOUND_PO_STATUSES:
                inbound_po_each += spo["ordered_each"] - spo["received_each"]

        in_transit_in_each = 0
        for transfer in self.transfers.values():
            if (
                transfer["to_dc_id"] == dc_id
                and transfer["sku_id"] == sku_id
                and transfer["status"] == "IN_TRANSIT"
            ):
                in_transit_in_each += transfer["quantity_each"]

        backordered_each = 0
        for record in self.pos.values():
            if record.get("dc_id") != dc_id:
                continue
            if record.get("status") != "BACKORDERED":
                continue
            for line in record.get("lines", []):
                if line["sku_id"] == sku_id:
                    backordered_each += line["quantity_each"]

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": available_each,
            "staged_each": staged_each,
            "inbound_dock_each": inbound_dock_each,
            "net_atp_each": (
                available_each
                + inbound_po_each
                + in_transit_in_each
                - backordered_each
            ),
        }

    # ------------------------------------------------------------------
    # Part 11: PO cancellation, amendment & allocation release
    # ------------------------------------------------------------------
    CANCELLABLE_PO_STATUSES = ("RESERVED", "STAGED", "BACKORDERED")

    def _restore_lot_allocations(self, po_id):
        """Undo FEFO lot reservations held by ``po_id`` (idempotent)."""
        entries = self.po_lot_allocations.pop(po_id, None)
        if not entries:
            return
        for entry in entries:
            lot = self.lots.get(entry["lot_id"])
            if lot is None:
                continue
            quantity_each = entry["quantity_each"]
            lot["reserved_each"] = max(0, lot["reserved_each"] - quantity_each)
            lot["available_each"] = lot["available_each"] + quantity_each

    def _release_po_stock(self, record, new_status):
        """Apply full release semantics to a leaf PO and set its status.

        Returns ``(released_each, refunded_credit)``.
        """
        dc_id = record["dc_id"]
        status = record["status"]
        released_each = 0
        refunded_credit = 0

        if status == "RESERVED":
            source_bucket = _dc_reserved(dc_id)
        elif status == "STAGED":
            source_bucket = _dc_outbound_staging(dc_id)
        else:
            source_bucket = None

        if source_bucket is not None:
            available_bucket = _dc_available(dc_id)
            for line in record["lines"]:
                quantity_each = line["quantity_each"]
                if quantity_each <= 0:
                    continue
                self._auto_move(
                    source_bucket, available_bucket, line["sku_id"], quantity_each
                )
                released_each += quantity_each
            self._restore_lot_allocations(record["po_id"])
            store_id = record["store_id"]
            refunded_credit = self._refund_po_credit(
                record["po_id"], store_id, record
            )

        record["status"] = new_status
        return released_each, refunded_credit

    def _update_root_after_child(self, child_po_id):
        """Propagate a child status change onto its split root."""
        root_id = self.po_parent.get(child_po_id)
        if root_id is None:
            return
        root = self.pos.get(root_id)
        if root is None:
            return
        if root.get("status") not in ("SPLIT", "PARTIALLY_CANCELLED"):
            return
        children = [
            self.pos[child_id]
            for child_id in root.get("children", []) or []
            if child_id in self.pos
        ]
        if not children:
            return
        statuses = [child["status"] for child in children]
        if all(status == "CANCELLED" for status in statuses):
            root["status"] = "CANCELLED"
        elif all(status == "EXPIRED" for status in statuses):
            root["status"] = "EXPIRED"
        else:
            root["status"] = "PARTIALLY_CANCELLED"

    def _cancel_po(self, req):
        po_id = self._req_str(req, "po_id")
        self._req_str(req, "reason")
        record = self.pos.get(po_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {po_id}")

        status = record["status"]
        if status in ("SPLIT", "PARTIALLY_CANCELLED"):
            # Cascade: validate every non-cancelled child first (atomic).
            to_cancel = []
            for child_id in record.get("children", []) or []:
                child = self.pos.get(child_id)
                if child is None:
                    raise ApiError(
                        "NOT_FOUND", f"unknown child po_id: {child_id}"
                    )
                child_status = child["status"]
                if child_status == "CANCELLED":
                    continue
                if child_status not in self.CANCELLABLE_PO_STATUSES:
                    raise ApiError(
                        "INVALID_STATUS",
                        f"child po {child_id} cannot be cancelled from "
                        f"status {child_status}",
                    )
                to_cancel.append(child)

            released_each = 0
            refunded_credit = 0
            for child in to_cancel:
                released, refunded = self._release_po_stock(
                    child, "CANCELLED"
                )
                released_each += released
                refunded_credit += refunded
                self._emit_event(
                    "PO_CANCELLED",
                    child["po_id"],
                    child["store_id"],
                    child["dc_id"],
                    _single_sku_id(
                        [line["sku_id"] for line in child.get("lines", [])]
                    ),
                    released,
                    refunded,
                )
            record["status"] = "CANCELLED"
            return {
                "po_id": po_id,
                "status": "CANCELLED",
                "released_each": released_each,
                "refunded_credit": refunded_credit,
            }

        if status not in self.CANCELLABLE_PO_STATUSES:
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} cannot be cancelled from status {status}",
            )

        released_each, refunded_credit = self._release_po_stock(
            record, "CANCELLED"
        )
        self._update_root_after_child(po_id)
        self._emit_event(
            "PO_CANCELLED",
            po_id,
            record["store_id"],
            record["dc_id"],
            _single_sku_id(
                [line["sku_id"] for line in record.get("lines", [])]
            ),
            released_each,
            refunded_credit,
        )
        return {
            "po_id": po_id,
            "status": "CANCELLED",
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    def _amend_po(self, req):
        po_id = self._req_str(req, "po_id")
        record = self.pos.get(po_id)
        if record is None:
            raise ApiError("NOT_FOUND", f"unknown po_id: {po_id}")
        if record.get("children"):
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} is a split root and cannot be amended",
            )
        if self.po_lot_allocations.get(po_id):
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} is FEFO lot-allocated and cannot be amended",
            )
        if record["status"] != "RESERVED":
            raise ApiError(
                "INVALID_STATUS",
                f"po {po_id} cannot be amended from status {record['status']}",
            )

        raw_lines = req.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            raise ApiError("VALIDATION_ERROR", "lines must be a non-empty list")

        amended = {}
        for line in raw_lines:
            if not isinstance(line, dict):
                raise ApiError("VALIDATION_ERROR", "each line must be a dict")
            sku_id = line.get("sku_id")
            if not _is_nonempty_str(sku_id):
                raise ApiError(
                    "VALIDATION_ERROR", "line sku_id must be a non-empty string"
                )
            quantity = line.get("quantity")
            if not _is_strict_int(quantity):
                raise ApiError(
                    "VALIDATION_ERROR", "line quantity must be an integer"
                )
            if quantity <= 0:
                raise ApiError("VALIDATION_ERROR", "line quantity must be > 0")
            unit = line.get("unit")
            if not isinstance(unit, str) or unit not in VALID_UNITS:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"line unit must be one of {', '.join(VALID_UNITS)}",
                )
            sku = self._get_sku(sku_id)
            supplier_id = line.get("supplier_id")
            quantity_each = self._to_each_supplier(
                sku, quantity, unit, supplier_id
            )
            amended[sku_id] = amended.get(sku_id, 0) + quantity_each

        existing = {
            line["sku_id"]: line["quantity_each"] for line in record["lines"]
        }
        for sku_id in amended:
            if sku_id not in existing:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"sku {sku_id} is not on po {po_id}",
                )
        for sku_id, quantity_each in amended.items():
            if quantity_each > existing[sku_id]:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"sku {sku_id} quantity cannot be increased",
                )

        new_lines = []
        deltas = []
        total_new_each = 0
        for line in record["lines"]:
            sku_id = line["sku_id"]
            old_each = line["quantity_each"]
            new_each = amended.get(sku_id, 0)
            if new_each > old_each:
                raise ApiError(
                    "VALIDATION_ERROR",
                    f"sku {sku_id} quantity cannot be increased",
                )
            if new_each > 0:
                mult = self._order_multiple_each(sku_id)
                if new_each % mult != 0:
                    raise ApiError(
                        "VALIDATION_ERROR",
                        f"quantity for sku {sku_id} must be a multiple of {mult}",
                    )
                new_lines.append({"sku_id": sku_id, "quantity_each": new_each})
            if new_each < old_each:
                deltas.append((sku_id, old_each - new_each))
            total_new_each += new_each

        if total_new_each <= 0:
            raise ApiError(
                "VALIDATION_ERROR",
                "amended po must keep at least one positive quantity",
            )
        total_released_each = sum(delta for _sku, delta in deltas)
        if total_released_each <= 0:
            raise ApiError(
                "VALIDATION_ERROR",
                "amendment must reduce at least one sku quantity",
            )

        unit_price = self._po_unit_price(po_id)
        dc_id = record["dc_id"]
        reserved_bucket = _dc_reserved(dc_id)
        available_bucket = _dc_available(dc_id)
        for sku_id, delta in deltas:
            self._auto_move(
                reserved_bucket, available_bucket, sku_id, delta
            )
        store_id = record["store_id"]
        refunded_credit = self._refund_amend_credit(
            po_id, store_id, deltas, unit_price
        )
        record["lines"] = new_lines
        record["total_cost"] = total_new_each * unit_price
        self._emit_event(
            "PO_AMENDED",
            po_id,
            store_id,
            dc_id,
            _single_sku_id([sku_id for sku_id, _delta in deltas]),
            total_released_each,
            refunded_credit,
        )
        return {
            "po_id": po_id,
            "status": "RESERVED",
            "released_each": total_released_each,
            "refunded_credit": refunded_credit,
            "total_cost": record["total_cost"],
            "lines": [dict(line) for line in new_lines],
        }

    def _release_allocation(self, req):
        allocation_id = self._req_str(req, "allocation_id")
        data = self.allocations.get(allocation_id)
        if data is None:
            raise ApiError(
                "NOT_FOUND", f"unknown allocation_id: {allocation_id}"
            )
        status = self.allocation_status.get(allocation_id, "ACTIVE")
        if status != "ACTIVE":
            raise ApiError(
                "INVALID_STATUS",
                f"allocation {allocation_id} cannot be released from "
                f"status {status}",
            )

        dc_id = data["dc_id"]
        sku_id = data["sku_id"]
        reserved_bucket = _dc_reserved(dc_id)
        available_bucket = _dc_available(dc_id)
        released_each = 0
        for entry in data["allocations"]:
            allocated_each = entry["allocated_each"]
            if allocated_each <= 0:
                continue
            self._auto_move(
                reserved_bucket, available_bucket, sku_id, allocated_each
            )
            released_each += allocated_each
        self.allocation_status[allocation_id] = "RELEASED"
        return {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "released_each": released_each,
            "status": "RELEASED",
        }

    # ------------------------------------------------------------------
    # Part 12: deterministic business clock & reservation TTL
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_iso_date(value):
        return datetime.date(
            int(value[0:4]), int(value[5:7]), int(value[8:10])
        )

    def _parse_expires_at(self, req):
        """Resolve an optional ``ttl_days`` into an ISO expiry date."""
        ttl_days = req.get("ttl_days")
        if ttl_days is None:
            return None
        if not _is_strict_int(ttl_days) or ttl_days < 1:
            raise ApiError(
                "VALIDATION_ERROR", "ttl_days must be an integer >= 1"
            )
        if self.clock is None:
            raise ApiError(
                "CLOCK_NOT_SET",
                "business clock must be set before ttl_days can be used",
            )
        return (
            self._parse_iso_date(self.clock) + datetime.timedelta(days=ttl_days)
        ).isoformat()

    def _resolve_as_of_date(self, req):
        """Resolve an optional ``as_of_date``, defaulting to the clock."""
        as_of_date = req.get("as_of_date")
        if as_of_date is None:
            if self.clock is None:
                raise ApiError(
                    "VALIDATION_ERROR",
                    "as_of_date is required when the business clock is not set",
                )
            return self.clock
        if not _is_iso_date(as_of_date):
            raise ApiError(
                "VALIDATION_ERROR",
                "as_of_date must be a valid ISO date (YYYY-MM-DD)",
            )
        return as_of_date

    def _set_clock(self, req):
        now = req.get("now")
        if not _is_iso_date(now):
            raise ApiError(
                "VALIDATION_ERROR",
                "now must be a valid ISO date (YYYY-MM-DD)",
            )
        if self.clock is not None and now < self.clock:
            raise ApiError(
                "CLOCK_BACKWARDS",
                f"business clock cannot move backwards from {self.clock} "
                f"to {now}",
            )
        self.clock = now
        return {"now": now}

    def _get_clock(self, req):
        return {"now": self.clock}

    def _expire_allocation(self, allocation_id):
        data = self.allocations[allocation_id]
        dc_id = data["dc_id"]
        sku_id = data["sku_id"]
        reserved_bucket = _dc_reserved(dc_id)
        available_bucket = _dc_available(dc_id)
        released_each = 0
        for entry in data["allocations"]:
            allocated_each = entry["allocated_each"]
            if allocated_each <= 0:
                continue
            self._auto_move(
                reserved_bucket, available_bucket, sku_id, allocated_each
            )
            released_each += allocated_each
        self.allocation_status[allocation_id] = "EXPIRED"
        return released_each

    def _advance_clock(self, req):
        if self.clock is None:
            raise ApiError(
                "CLOCK_NOT_SET", "business clock must be set before advancing"
            )
        to = req.get("to")
        if not _is_iso_date(to):
            raise ApiError(
                "VALIDATION_ERROR",
                "to must be a valid ISO date (YYYY-MM-DD)",
            )
        if to < self.clock:
            raise ApiError(
                "CLOCK_BACKWARDS",
                f"business clock cannot move backwards from {self.clock} "
                f"to {to}",
            )
        self.clock = to

        events = []
        for po_id, record in self.pos.items():
            if record.get("status") != "RESERVED":
                continue
            expires_at = self.po_expires.get(po_id)
            if expires_at is None or expires_at > to:
                continue
            events.append((expires_at, po_id, "po"))
        for allocation_id in self.allocations:
            if self.allocation_status.get(allocation_id, "ACTIVE") != "ACTIVE":
                continue
            expires_at = self.allocation_expires.get(allocation_id)
            if expires_at is None or expires_at > to:
                continue
            events.append((expires_at, allocation_id, "allocation"))
        events.sort(key=lambda event: (event[0], event[1], event[2]))

        expired_ids = []
        released_each = 0
        refunded_credit = 0
        for _expires_at, ident, kind in events:
            if kind == "po":
                record = self.pos[ident]
                released, refunded = self._release_po_stock(
                    record, "EXPIRED"
                )
                self._update_root_after_child(ident)
                released_each += released
                refunded_credit += refunded
                self._emit_event(
                    "PO_EXPIRED",
                    ident,
                    record["store_id"],
                    record["dc_id"],
                    _single_sku_id(
                        [line["sku_id"] for line in record.get("lines", [])]
                    ),
                    released,
                    refunded,
                )
            else:
                released_each += self._expire_allocation(ident)
            expired_ids.append(ident)

        return {
            "now": to,
            "expired_ids": expired_ids,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    # ------------------------------------------------------------------
    # Part 14: vendor-managed inventory (VMI)
    # ------------------------------------------------------------------
    def _set_vmi_config(self, req):
        supplier_id = self._req_str(req, "supplier_id")
        store_id = self._req_str(req, "store_id")
        sku_id = self._req_str(req, "sku_id")
        dc_id = self._req_str(req, "dc_id")
        cover_days = self._req_int(req, "cover_days", minimum=1)
        unit_price = self._req_int(req, "unit_price", minimum=0)

        self._get_supplier(supplier_id)
        self._get_store(store_id)
        self._get_dc(dc_id)
        sku = self._get_sku(sku_id)
        # ``supplier_id`` must be the SKU's default supplier or a registered
        # vendor pack for ``(sku_id, supplier_id)``.
        self._pack_for(sku, supplier_id)

        config = {
            "supplier_id": supplier_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "dc_id": dc_id,
            "cover_days": cover_days,
            "unit_price": unit_price,
        }
        # Replaces any prior configuration for the same triple.
        self.vmi_configs[(supplier_id, store_id, sku_id)] = config
        return dict(config)

    def _report_store_consumption(self, req):
        store_id = self._req_str(req, "store_id")
        sku_id = self._req_str(req, "sku_id")
        consumed_each = self._req_int(req, "consumed_each", minimum=1)
        day = self._req_date(req, "day")
        self._get_store(store_id)
        self._get_sku(sku_id)

        key = (store_id, sku_id, day)
        total = self.store_consumption.get(key, 0) + consumed_each
        self.store_consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    def _trailing_consumption_each(self, store_id, sku_id, as_of_date):
        """Consumption for ``(store_id, sku_id)`` over the trailing 7 days."""
        end = self._parse_iso_date(as_of_date)
        start = end - datetime.timedelta(days=6)
        total = 0
        for (sid, sku_id_key, day), quantity in self.store_consumption.items():
            if sid != store_id or sku_id_key != sku_id:
                continue
            parsed = self._parse_iso_date(day)
            if start <= parsed <= end:
                total += quantity
        return total

    def _vmi_replenish(self, req):
        po_id = self._req_str(req, "po_id")
        supplier_id = self._req_str(req, "supplier_id")
        store_id = self._req_str(req, "store_id")
        sku_id = self._req_str(req, "sku_id")
        quantity = self._req_int(req, "quantity", minimum=1)
        unit = self._req_unit(req)
        as_of_date = self._resolve_as_of_date(req)

        config = self.vmi_configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise ApiError(
                "NOT_FOUND",
                f"no VMI config for (supplier={supplier_id}, "
                f"store={store_id}, sku={sku_id})",
            )
        if po_id in self.pos:
            raise ApiError("DUPLICATE_ID", f"po already exists: {po_id}")

        self._get_store(store_id)
        sku = self._get_sku(sku_id)
        dc_id = config["dc_id"]
        self._get_dc(dc_id)

        quantity_each = self._to_each_supplier(sku, quantity, unit, supplier_id)

        trailing_7d_each = self._trailing_consumption_each(
            store_id, sku_id, as_of_date
        )
        cover_days = config["cover_days"]
        max_replenish_each = (trailing_7d_each * cover_days) // 7
        if quantity_each > max_replenish_each:
            raise ApiError(
                "VMI_CAP_EXCEEDED",
                f"quantity_each {quantity_each} exceeds max_replenish_each "
                f"{max_replenish_each}",
            )

        mult = self._order_multiple_each(sku_id)
        if quantity_each % mult != 0:
            raise ApiError(
                "VALIDATION_ERROR",
                f"quantity_each {quantity_each} for sku {sku_id} must be a "
                f"multiple of {mult}",
            )

        if (dc_id, sku_id) in self.frozen_locations:
            raise ApiError(
                "FROZEN_LOCATION",
                f"location (dc={dc_id}, sku={sku_id}) is frozen",
            )

        available_bucket = _dc_available(dc_id)
        if self._balance(available_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                f"insufficient available stock in {available_bucket} for sku "
                f"{sku_id}",
            )

        unit_price = config["unit_price"]
        total_cost = quantity_each * unit_price
        vmi_costs = {supplier_id: total_cost}
        self._credit_check(store_id, vmi_costs)

        # Every check passed -> apply atomically.
        reserved_bucket = _dc_reserved(dc_id)
        self._auto_move(available_bucket, reserved_bucket, sku_id, quantity_each)
        self._charge_credit(store_id, vmi_costs)
        self._record_po_credit(po_id, {sku_id: {supplier_id: quantity_each}})
        record = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self.pos[po_id] = record
        self.po_unit_prices[po_id] = unit_price
        self._emit_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_cost,
        )
        return {
            "po_id": po_id,
            "supplier_id": supplier_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_cost": total_cost,
            "max_replenish_each": max_replenish_each,
            "status": "RESERVED",
        }

    # ------------------------------------------------------------------
    # Part 16: per-supplier store credit policy (Release 10)
    # ------------------------------------------------------------------
    def _set_supplier_credit(self, req):
        store_id = self._req_str(req, "store_id")
        supplier_id = self._req_str(req, "supplier_id")
        credit_limit = self._req_int(req, "credit_limit", minimum=0)
        self._get_store(store_id)
        self._get_supplier(supplier_id)

        self.supplier_credit_limits[(store_id, supplier_id)] = credit_limit
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def _get_supplier_credit(self, req):
        store_id = self._req_str(req, "store_id")
        supplier_id = self._req_str(req, "supplier_id")
        self._get_store(store_id)
        self._get_supplier(supplier_id)

        credit_limit = self._credit_limit(store_id, supplier_id)
        credit_used = self._credit_used(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }
