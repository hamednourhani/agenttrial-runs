"""In-memory B2B retail system: master data, strict UOM conversion, stock ledger."""

import bisect
import copy
import datetime
import math
import re

from .validation import (
    DomainError,
    is_strict_int,
    require_currency,
    require_enum,
    require_iso_date,
    require_non_empty_str,
    require_strict_int,
)

# Currency rules: the system base currency is fixed to USD, and FX rates are
# expressed in parts per million (1_000_000 == a rate of 1.0).
BASE_CURRENCY = "USD"
PPM_SCALE = 1000000

TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
TIER_WEIGHTS = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}
UOMS = ("EACH", "CASE", "PALLET")
SKU_STATUS_DISCONTINUED = "DISCONTINUED"

# Pluggable allocation policies governing how a purchase order is reserved.
POLICY_ALL_OR_NOTHING = "ALL_OR_NOTHING"
POLICY_SPLIT_ALLOWED = "SPLIT_ALLOWED"
POLICY_FEFO_STRICT = "FEFO_STRICT"
ALLOCATION_POLICIES = (
    POLICY_ALL_OR_NOTHING,
    POLICY_SPLIT_ALLOWED,
    POLICY_FEFO_STRICT,
)
DEFAULT_ALLOCATION_POLICY = POLICY_ALL_OR_NOTHING
POLICY_SCOPE_GLOBAL = "GLOBAL"
POLICY_SCOPE_DC_PREFIX = "DC:"

# Fair-share consumption weighting strategies.
FAIR_SHARE_TIER_WEIGHTED = "TIER_WEIGHTED"
FAIR_SHARE_PROPORTIONAL_TO_CONSUMPTION = "PROPORTIONAL_TO_CONSUMPTION"
FAIR_SHARE_POLICIES = (
    FAIR_SHARE_TIER_WEIGHTED,
    FAIR_SHARE_PROPORTIONAL_TO_CONSUMPTION,
)
DEFAULT_FAIR_SHARE_POLICY = FAIR_SHARE_TIER_WEIGHTED
ENTITY_TYPES = ("supplier", "dc", "store", "sku")

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
EXTERNAL_ADJUSTMENT = "EXTERNAL_ADJUSTMENT"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
EXPIRED_LOSS_BUCKET = "LOSS:EXPIRED"

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"
PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"
PO_STATUS_SHORT_PICKED = "SHORT_PICKED"

# Statuses from which a store PO may be cancelled (pre-dispatch only).
CANCELLABLE_PO_STATUSES = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_BACKORDERED,
    PO_STATUS_SPLIT,
    PO_STATUS_PARTIALLY_CANCELLED,
)

ALLOCATION_STATUS_ACTIVE = "ACTIVE"
ALLOCATION_STATUS_RELEASED = "RELEASED"
ALLOCATION_STATUS_EXPIRED = "EXPIRED"

ANOMALY_OUT_OF_ORDER_RECEIPT = "OUT_OF_ORDER_RECEIPT"

# Store discrepancy receipts & reverse logistics (RMA) buckets / statuses.
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"
RMA_DISPOSITION_RESTOCK = "RESTOCK"
RMA_DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
RMA_DISPOSITIONS = (RMA_DISPOSITION_RESTOCK, RMA_DISPOSITION_RETURN_TO_VENDOR)

# Lot lifecycle statuses (expiry-tracked lots).
LOT_STATUS_ACTIVE = "ACTIVE"
LOT_STATUS_RECALLED = "RECALLED"
LOT_RECALL_RMA_PREFIX = "RCL"

SPO_STATUS_CREATED = "CREATED"
SPO_STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
SPO_STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SPO_STATUS_RECEIVED = "RECEIVED"
SPO_RECEIVABLE_STATUSES = (SPO_STATUS_ACKNOWLEDGED, SPO_STATUS_PARTIALLY_RECEIVED)
# Supplier POs whose outstanding (ordered - received) quantity still counts as
# inbound supply for the available-to-promise query.
SPO_INBOUND_STATUSES = (
    SPO_STATUS_CREATED,
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)

# Automated replenishment planning: deterministic SPO id prefix, and the
# sentinel values used when a supplier has no contracted lead time / no USD
# price list entry (such suppliers simply rank last).
REPLENISHMENT_SPO_PREFIX = "REPL"
REPLENISHMENT_NO_LEAD_TIME = 999999
REPLENISHMENT_NO_PRICE = 999999999

# Query / read-model API constants.
QUERY_POS_SORT_KEYS = ("po_id", "total_cost")
QUERY_DEFAULT_LIMIT = 50
INVENTORY_SUMMARY_GROUPS = ("dc", "region", "sku", "lot")

# Bucket-name prefixes that denote internal (system-owned) inventory. Every
# other bucket (EXTERNAL_VENDOR, EXTERNAL_ADJUSTMENT, OUTBOUND_CONSUMED,
# LOSS:...) is external and excluded from the state digest.
INTERNAL_BUCKET_PREFIXES = ("DC:", "IN_TRANSIT", "STORE:")

# Cursor grammars: a ledger cursor is a 1-based sequence number, while a
# total-cost PO cursor is "``<total_cost>:<po_id>``".
_CURSOR_SEQ_RE = re.compile(r"\A[0-9]+\Z")
_CURSOR_INT_RE = re.compile(r"\A-?[0-9]+\Z")


# Actor types accepted by the cross-cutting permission layer.
ACTOR_TYPE_SYSTEM = "SYSTEM"
ACTOR_TYPE_ADMIN = "ADMIN"
ACTOR_TYPE_STORE = "STORE"
ACTOR_TYPE_SUPPLIER = "SUPPLIER"
ACTOR_TYPE_WMS = "WMS"
ACTOR_TYPES = (
    ACTOR_TYPE_STORE,
    ACTOR_TYPE_SUPPLIER,
    ACTOR_TYPE_WMS,
    ACTOR_TYPE_ADMIN,
    ACTOR_TYPE_SYSTEM,
)

# Mutating operations that only SYSTEM / ADMIN actors may invoke.
ADMIN_ONLY_OPS = frozenset(
    (
        "register_supplier",
        "register_dc",
        "register_store",
        "register_sku",
        "register_vendor_pack",
        "set_sku_order_rules",
        "set_store_dc_affinity",
        "allocate_fair_share",
        "release_allocation",
        "inject_balance_drift",
        "reconcile_sku",
        "rebuild_projection",
        "dispose_rma",
        "set_clock",
        "advance_clock",
        "set_vmi_config",
        "record_store_discrepancy_receipt",
        "set_supplier_credit",
        "set_store_region",
        "submit_batch",
        "set_allocation_policy",
        "discontinue_sku",
        "set_substitution",
        "recall_lot",
        "set_store_currency",
        "set_fx_rate",
        "register_price_list",
        "register_bin",
        "set_replenishment_policy",
        "set_supplier_lead_time",
        "run_replenishment",
        "create_checkpoint",
        "restore_checkpoint",
    )
)

# Mutating operations a STORE actor may invoke for its own store only.
STORE_SCOPED_OPS = frozenset(
    (
        "submit_po",
        "place_order",
        "reserve_fefo_po",
        "cancel_po",
        "amend_po",
        "ingest_store_receipt",
        "create_rma",
        "report_store_consumption",
    )
)

# Mutating operations a SUPPLIER actor may invoke for its own supplier id.
SUPPLIER_SCOPED_OPS = frozenset(
    (
        "create_supplier_po",
        "acknowledge_supplier_po",
        "receive_supplier_goods",
        "receive_cross_dock",
        "vmi_replenish",
    )
)

# Mutating operations a WMS actor may invoke (no identifier scoping).
WMS_OPS = frozenset(
    (
        "ingest_wms_dispatch",
        "ingest_store_receipt",
        "stock_in",
        "stock_out",
        "receive_lot",
        "quarantine_expired_lots",
        "initiate_dc_transfer",
        "complete_dc_transfer",
        "initiate_region_transfer",
        "complete_region_transfer",
        "submit_cycle_count",
        "put_away",
    )
)

MUTATING_OPS = (
    ADMIN_ONLY_OPS | STORE_SCOPED_OPS | SUPPLIER_SCOPED_OPS | WMS_OPS
)

# STORE-scoped ops whose target store id is carried directly on the request.
_STORE_REQUEST_TARGET_OPS = frozenset(
    (
        "submit_po",
        "place_order",
        "reserve_fefo_po",
        "create_rma",
        "report_store_consumption",
    )
)

# SUPPLIER-scoped ops whose target supplier id is carried on the request.
_SUPPLIER_REQUEST_TARGET_OPS = frozenset(
    ("create_supplier_po", "vmi_replenish")
)


def dc_available_bucket(dc_id):
    """Return the available-stock bucket name for a distribution center."""
    return "DC:%s:AVAILABLE" % dc_id


def dc_reserved_bucket(dc_id):
    """Return the reserved-stock bucket name for a distribution center."""
    return "DC:%s:RESERVED" % dc_id


def region_transit_bucket(from_dc_id, to_dc_id):
    """Return the inter-region in-transit bucket name for a DC pair."""
    return "IN_TRANSIT_REGION:%s:%s" % (from_dc_id, to_dc_id)


def store_on_hand_bucket(store_id):
    """Return the on-hand bucket name for a store."""
    return "STORE:%s:ON_HAND" % store_id


def dc_quarantine_bucket(dc_id):
    """Return the quarantine bucket name for a distribution center."""
    return "DC:%s:QUARANTINE" % dc_id


def dc_inbound_dock_bucket(dc_id):
    """Return the inbound-dock bucket name for a distribution center."""
    return "DC:%s:INBOUND_DOCK" % dc_id


def dc_outbound_staging_bucket(dc_id):
    """Return the outbound-staging bucket name for a distribution center."""
    return "DC:%s:OUTBOUND_STAGING" % dc_id


def vendor_credit_bucket(supplier_id):
    """Return the vendor credit bucket name for a supplier."""
    return "VENDOR_CREDIT:%s" % supplier_id


# ----------------------------------------------------------------------
# Canonical public error codes
# ----------------------------------------------------------------------
CANONICAL_VALIDATION = "VALIDATION"
CANONICAL_NOT_FOUND = "NOT_FOUND"
CANONICAL_CONFLICT = "CONFLICT"
CANONICAL_INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
CANONICAL_INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT"
CANONICAL_FROZEN = "FROZEN"
CANONICAL_FORBIDDEN = "FORBIDDEN"
CANONICAL_INVALID_STATE = "INVALID_STATE"
CANONICAL_IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

CANONICAL_ERROR_CODES = (
    CANONICAL_VALIDATION,
    CANONICAL_NOT_FOUND,
    CANONICAL_CONFLICT,
    CANONICAL_INSUFFICIENT_STOCK,
    CANONICAL_INSUFFICIENT_CREDIT,
    CANONICAL_FROZEN,
    CANONICAL_FORBIDDEN,
    CANONICAL_INVALID_STATE,
    CANONICAL_IDEMPOTENCY_CONFLICT,
)

# Internal (legacy) error code -> canonical public error code. Every public
# rejection is normalized through this table so callers only ever observe one
# of the nine canonical codes above.
_ERROR_CODE_MAP = {
    # VALIDATION: malformed requests, bad values, business-rule validation.
    "VALIDATION": CANONICAL_VALIDATION,
    "MISSING_FIELD": CANONICAL_VALIDATION,
    "INVALID_TYPE": CANONICAL_VALIDATION,
    "INVALID_VALUE": CANONICAL_VALIDATION,
    "INVALID_REQUEST": CANONICAL_VALIDATION,
    "UNKNOWN_OPERATION": CANONICAL_VALIDATION,
    "INVALID_ACTOR": CANONICAL_VALIDATION,
    "ORDER_MULTIPLE_VIOLATION": CANONICAL_VALIDATION,
    "MOQ_NOT_MET": CANONICAL_VALIDATION,
    "CASE_MULTIPLE_VIOLATION": CANONICAL_VALIDATION,
    "SUPPLIER_MISMATCH": CANONICAL_VALIDATION,
    "SHIPMENT_MISMATCH": CANONICAL_VALIDATION,
    "VMI_CAP_EXCEEDED": CANONICAL_VALIDATION,
    "NO_DC_AFFINITY": CANONICAL_VALIDATION,
    "INTERNAL_ERROR": CANONICAL_VALIDATION,
    # NOT_FOUND
    "NOT_FOUND": CANONICAL_NOT_FOUND,
    # CONFLICT: duplicate identifier for a brand-new record.
    "DUPLICATE_ID": CANONICAL_CONFLICT,
    "CONFLICT": CANONICAL_CONFLICT,
    # INSUFFICIENT_STOCK
    "INSUFFICIENT_STOCK": CANONICAL_INSUFFICIENT_STOCK,
    "NO_ELIGIBLE_DC": CANONICAL_INSUFFICIENT_STOCK,
    # INSUFFICIENT_CREDIT
    "CREDIT_LIMIT_EXCEEDED": CANONICAL_INSUFFICIENT_CREDIT,
    "INSUFFICIENT_CREDIT": CANONICAL_INSUFFICIENT_CREDIT,
    # FROZEN
    "FROZEN": CANONICAL_FROZEN,
    # FORBIDDEN
    "FORBIDDEN": CANONICAL_FORBIDDEN,
    # INVALID_STATE
    "INVALID_STATE": CANONICAL_INVALID_STATE,
    "OVER_RECEIPT": CANONICAL_INVALID_STATE,
    "REGION_MISMATCH": CANONICAL_INVALID_STATE,
    "SAME_REGION": CANONICAL_INVALID_STATE,
    # IDEMPOTENCY_CONFLICT
    "IDEMPOTENCY_CONFLICT": CANONICAL_IDEMPOTENCY_CONFLICT,
}


def canonical_error_code(code):
    """Normalize any internal error code to one of the canonical codes."""
    if code in _ERROR_CODE_MAP:
        return _ERROR_CODE_MAP[code]
    return CANONICAL_VALIDATION


def is_internal_bucket(bucket):
    """Return True when ``bucket`` names system-owned (internal) inventory."""
    if type(bucket) is not str:
        return False
    return bucket.startswith(INTERNAL_BUCKET_PREFIXES)


def _ok(data):
    return {"ok": True, "data": data}


def _fail(code, message):
    return {
        "ok": False,
        "error": {"code": canonical_error_code(code), "message": message},
    }


class RetailSystem:
    """A single-process, in-memory retail domain system."""

    def __init__(self):
        self._suppliers = {}
        self._dcs = {}
        self._stores = {}
        self._skus = {}
        # Vendor-specific pack configurations keyed by (sku_id, supplier_id).
        # The SKU's default supplier pack lives on the SKU record itself.
        self._vendor_packs = {}
        # Store-to-DC affinity priority lists, keyed by store_id. Each value is
        # an ordered list of registered dc_ids that submit_po may route through.
        self._dc_affinities = {}
        # Append-only stock ledger. Each record is an immutable tuple:
        # (movement_id, from_bucket, to_bucket, sku_id, quantity_each)
        self._movements = []
        self._movement_ids = set()
        # O(1) movement lookup by id, mirroring ``self._movements``.
        self._movement_index = {}
        # Business-time metadata recorded for every movement, keyed by
        # movement_id: {"occurred_at": str | None, "cause_ref": {"op", "id"}}.
        self._movement_meta = {}
        # Incrementally maintained, ledger-derived balances keyed by
        # (bucket, sku_id). Always equals a full replay of ``self._movements``
        # (unlike the materialized projection, which may be tampered with), so
        # point balance reads stay O(1).
        self._ledger_balances = {}
        # Business-date delta index keyed by (bucket, sku_id) ->
        # {occurred_at_date: net_delta}. Lets ``get_balance_as_of`` touch only
        # the movements of the queried (bucket, sku_id) pair.
        self._asof_deltas = {}
        # Lazily built, read-only derived cache for as-of lookups:
        # (bucket, sku_id) -> (sorted_dates, prefix_sums). Dropped whenever a
        # new dated movement touches the same (bucket, sku_id) pair.
        self._asof_cache = {}
        # Per-request metadata context set by ``handle`` (never persisted).
        self._active_op = None
        self._active_occurred_at = None
        # Purchase orders keyed by po_id, stored in submit_po response shape.
        self._pos = {}
        # Cumulative credit consumed, keyed by (store_id, supplier_id).
        self._credit_used = {}
        # Explicit per-(store_id, supplier_id) credit limit overrides. Absent
        # entries fall back to the store's registered credit_limit.
        self._supplier_credit_limits = {}
        self._po_movement_counter = 0
        # Upstream supplier purchase orders keyed by spo_id.
        self._supplier_pos = {}
        # Goods-received notes keyed by grn_id.
        self._grns = {}
        self._grn_movement_counter = 0
        # Idempotency registries for WMS dispatch events. Each registry maps
        # every seen ``event_id`` and ``idempotency_key`` to the same immutable
        # record: {"event_id", "idempotency_key", "po_id", "shipment_id",
        # "response"}. Exact replays return the stored response; conflicting
        # reuse of either key is rejected with IDEMPOTENCY_CONFLICT.
        self._dispatch_seen = {}
        self._dispatch_movement_counter = 0
        # Idempotency registries for store receipt events (same shape as the
        # dispatch registry).
        self._receipt_seen = {}
        self._receipt_movement_counter = 0
        # Materialized (projected) balances keyed by (bucket, sku_id). These are
        # normally kept in lock-step with the append-only ledger, but may drift
        # if a balance is tampered with outside of the ledger.
        self._materialized = {}
        # Set of (dc_id, sku_id) pairs frozen due to detected balance drift.
        self._frozen = set()
        # Inter-DC stock transfers keyed by transfer_id.
        self._transfers = {}
        self._transfer_movement_counter = 0
        # Optional per-store region assignments keyed by store_id. Stores
        # without an entry are region-unrestricted (legacy behavior).
        self._store_regions = {}
        # Inter-region stock transfers keyed by transfer_id.
        self._region_transfers = {}
        self._region_transfer_movement_counter = 0
        # Priority fair-share allocations keyed by allocation_id, stored in the
        # exact shape that was returned on success.
        self._allocations = {}
        self._allocation_movement_counter = 0
        # Expiry-tracked lots keyed by lot_id.
        self._lots = {}
        self._lot_movement_counter = 0
        # Store discrepancy receipts keyed by receipt_id, stored in the exact
        # shape that was returned on success.
        self._discrepancy_receipts = {}
        self._discrepancy_movement_counter = 0
        # Reverse logistics RMAs keyed by rma_id.
        self._rmas = {}
        self._rma_movement_counter = 0
        # Per-SKU order multiples keyed by sku_id (absent means 1).
        self._order_multiples = {}
        # Per-(sku_id, supplier_id) minimum order quantities (absent means 1).
        self._supplier_moqs = {}
        # Per-target-PO counter used to name partial cross-dock child POs.
        self._cross_dock_counters = {}
        # Vendor-managed inventory configs keyed by
        # (supplier_id, store_id, sku_id).
        self._vmi_configs = {}
        # Reported store consumption keyed by (store_id, sku_id, day) where
        # ``day`` is an ISO date string; the value is the day's total Each.
        self._store_consumption = {}
        # Deterministic, monotonic business clock (ISO date string or None).
        self._clock = None
        # Append-only, gap-free event outbox. Each entry is a plain dict in
        # the public event shape; ``seq`` starts at 1 and never skips.
        self._outbox = []
        self._outbox_seq = 0
        # Highest outbox sequence number acknowledged by an ADMIN / SYSTEM
        # actor (starts at 0, meaning "nothing acknowledged yet").
        self._acked_seq = 0
        # Submitted physical cycle counts keyed by count_id, stored in the
        # exact shape that was returned on success.
        self._cycle_counts = {}
        self._cycle_count_movement_counter = 0
        # Submitted batches keyed by batch_id. Presence in this mapping means
        # the batch_id has already been consumed (reuse -> CONFLICT).
        self._batches = {}
        # Effective allocation policy for the ``GLOBAL`` scope.
        self._global_allocation_policy = DEFAULT_ALLOCATION_POLICY
        # Per-DC allocation policy overrides keyed by dc_id. Absent entries
        # fall back to the global allocation policy.
        self._dc_allocation_policies = {}
        # Discontinued SKUs keyed by sku_id; the value is the optional
        # replacement sku_id (or None). Presence in this mapping means the SKU
        # has been discontinued.
        self._discontinued = {}
        # Configured substitution priority lists keyed by sku_id. Each value
        # is an ordered list of {"sku_id", "ratio"} dicts.
        self._substitutions = {}
        # Per-store transacting currency overrides keyed by store_id. Stores
        # without an entry transact in the system base currency (USD).
        self._store_currencies = {}
        # Registered FX rates keyed by (from_currency, to_currency). Each value
        # is an registration-ordered list of
        # {"rate_ppm", "effective_date", "seq"} dicts.
        self._fx_rates = {}
        self._fx_rate_seq = 0
        # Currency-specific price lists keyed by
        # (sku_id, supplier_id, currency) -> unit_price.
        self._price_lists = {}
        # Storage bins keyed by (dc_id, bin_id). Each value is a plain dict:
        # {"dc_id", "bin_id", "zone", "capacity_each"}.
        self._bins = {}
        # Per-DC set of registered bin ids (used for deterministic ascending
        # bin_id iteration).
        self._dc_bin_ids = {}
        # Maps a DC's AVAILABLE bucket name to its dc_id (populated whenever a
        # bin is registered for that DC) so ledger deductions can be spilled
        # into the bin sub-ledger in O(1).
        self._bin_dcs_by_bucket = {}
        # Bin sub-ledger holdings: (dc_id, bin_id) -> {sku_id: quantity_each}.
        # Entries with a zero quantity are removed. These quantities are a
        # sub-ledger allocation inside ``DC:<dc_id>:AVAILABLE``: they never
        # change the ledger bucket totals.
        self._bin_holdings = {}
        # Automated replenishment policies keyed by (dc_id, sku_id). Each
        # value is a plain dict: {"min_each", "max_each",
        # "safety_stock_each"}.
        self._replenishment_policies = {}
        # Contracted supplier lead times (in days) keyed by
        # (supplier_id, sku_id) -> int.
        self._supplier_lead_times = {}
        # Saved full-state checkpoints keyed by checkpoint_id. Each value is a
        # deep, fully isolated snapshot of every other state attribute. The
        # registry itself is never part of a snapshot, so saved checkpoints
        # survive a restore and may be replayed any number of times.
        self._checkpoints = {}
        self._handlers = {
            "submit_po": self._submit_po,
            "place_order": self._place_order,
            "set_allocation_policy": self._set_allocation_policy,
            "get_allocation_policy": self._get_allocation_policy,
            "get_po": self._get_po,
            "cancel_po": self._cancel_po,
            "amend_po": self._amend_po,
            "set_store_dc_affinity": self._set_store_dc_affinity,
            "register_supplier": self._register_supplier,
            "register_dc": self._register_dc,
            "register_store": self._register_store,
            "register_sku": self._register_sku,
            "register_vendor_pack": self._register_vendor_pack,
            "convert_uom": self._convert_uom,
            "get_entity": self._get_entity,
            "stock_in": self._stock_in,
            "stock_out": self._stock_out,
            "get_balance": self._get_balance,
            "export_ledger": self._export_ledger,
            "export_ledger_paged": self._export_ledger_paged,
            "get_system_stats": self._get_system_stats,
            "get_state_digest": self._get_state_digest,
            "create_supplier_po": self._create_supplier_po,
            "acknowledge_supplier_po": self._acknowledge_supplier_po,
            "receive_supplier_goods": self._receive_supplier_goods,
            "receive_cross_dock": self._receive_cross_dock,
            "ingest_wms_dispatch": self._ingest_wms_dispatch,
            "ingest_store_receipt": self._ingest_store_receipt,
            "inject_balance_drift": self._inject_balance_drift,
            "reconcile_sku": self._reconcile_sku,
            "rebuild_projection": self._rebuild_projection,
            "initiate_dc_transfer": self._initiate_dc_transfer,
            "complete_dc_transfer": self._complete_dc_transfer,
            "get_transfer": self._get_transfer,
            "set_store_region": self._set_store_region,
            "initiate_region_transfer": self._initiate_region_transfer,
            "complete_region_transfer": self._complete_region_transfer,
            "get_region_summary": self._get_region_summary,
            "allocate_fair_share": self._allocate_fair_share,
            "release_allocation": self._release_allocation,
            "receive_lot": self._receive_lot,
            "reserve_fefo_po": self._reserve_fefo_po,
            "quarantine_expired_lots": self._quarantine_expired_lots,
            "get_lot_trace": self._get_lot_trace,
            "recall_lot": self._recall_lot,
            "get_atp": self._get_atp,
            "get_cross_dock_atp": self._get_cross_dock_atp,
            "record_store_discrepancy_receipt": self._record_store_discrepancy_receipt,
            "create_rma": self._create_rma,
            "dispose_rma": self._dispose_rma,
            "set_sku_order_rules": self._set_sku_order_rules,
            "set_vmi_config": self._set_vmi_config,
            "report_store_consumption": self._report_store_consumption,
            "vmi_replenish": self._vmi_replenish,
            "set_clock": self._set_clock,
            "get_clock": self._get_clock,
            "advance_clock": self._advance_clock,
            "set_supplier_credit": self._set_supplier_credit,
            "get_supplier_credit": self._get_supplier_credit,
            "get_outbox": self._get_outbox,
            "ack_outbox": self._ack_outbox,
            "get_settlement": self._get_settlement,
            "submit_cycle_count": self._submit_cycle_count,
            "get_movement_meta": self._get_movement_meta,
            "get_balance_as_of": self._get_balance_as_of,
            "trace_movement": self._trace_movement,
            "submit_batch": self._submit_batch,
            "discontinue_sku": self._discontinue_sku,
            "set_substitution": self._set_substitution,
            "get_substitutable_atp": self._get_substitutable_atp,
            "set_store_currency": self._set_store_currency,
            "set_fx_rate": self._set_fx_rate,
            "register_price_list": self._register_price_list,
            "get_po_pricing": self._get_po_pricing,
            "register_bin": self._register_bin,
            "put_away": self._put_away,
            "get_bin_balance": self._get_bin_balance,
            "get_dc_bins_summary": self._get_dc_bins_summary,
            "set_replenishment_policy": self._set_replenishment_policy,
            "set_supplier_lead_time": self._set_supplier_lead_time,
            "run_replenishment": self._run_replenishment,
            "query_pos": self._query_pos,
            "query_movements": self._query_movements,
            "inventory_summary": self._inventory_summary,
            "create_checkpoint": self._create_checkpoint,
            "restore_checkpoint": self._restore_checkpoint,
        }

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    def handle(self, request):
        try:
            if not isinstance(request, dict):
                return _fail("INVALID_REQUEST", "request must be a dict")
            if "op" not in request:
                return _fail("MISSING_FIELD", "missing required field: op")
            op = request["op"]
            if type(op) is not str:
                return _fail("INVALID_TYPE", "field 'op' must be a string")
            handler = self._handlers.get(op)
            if handler is None:
                return _fail("UNKNOWN_OPERATION", "unknown operation: %s" % op)
            # Optional business-time stamp attached to the movements created
            # by this request. Invalid values are rejected before any mutation.
            occurred_at = None
            if "occurred_at" in request:
                occurred_at = require_iso_date(request, "occurred_at")
            # Authorization is enforced before any state / credit / ledger
            # mutation can happen inside the handler.
            self._authorize(op, request)
            self._active_op = op
            self._active_occurred_at = occurred_at
            try:
                return _ok(handler(request))
            finally:
                self._active_op = None
                self._active_occurred_at = None
        except DomainError as exc:
            return _fail(exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - defensive safety net
            return _fail("INTERNAL_ERROR", "unexpected error: %s" % exc)

    # ------------------------------------------------------------------
    # Append-only event outbox & read-side settlement summary
    # ------------------------------------------------------------------
    @staticmethod
    def _po_single_sku(po):
        """Return the PO's unique ``sku_id`` when it has exactly one sku."""
        skus = []
        for line in po.get("lines", []):
            sku_id = line.get("sku_id")
            if sku_id not in skus:
                skus.append(sku_id)
        if len(skus) == 1:
            return skus[0]
        return None

    def _append_outbox_event(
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
        self._outbox_seq += 1
        event = {
            "seq": self._outbox_seq,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "amount": amount,
        }
        self._outbox.append(event)
        return event

    def _get_outbox(self, request):
        if "after_seq" in request:
            after_seq = require_strict_int(request, "after_seq", minimum=0)
        else:
            after_seq = 0
        if "limit" in request:
            limit = require_strict_int(request, "limit", minimum=1)
        else:
            limit = 100

        events = []
        for event in self._outbox:
            if event["seq"] <= after_seq:
                continue
            events.append(dict(event))
            if len(events) >= limit:
                break
        return {
            "events": events,
            "last_seq": self._outbox_seq,
            "acked_seq": self._acked_seq,
        }

    def _ack_outbox(self, request):
        actor_type, _actor_id = self._parse_actor(request)
        if actor_type not in (ACTOR_TYPE_SYSTEM, ACTOR_TYPE_ADMIN):
            raise DomainError(
                "FORBIDDEN",
                "actor type %s is not permitted to call ack_outbox" % actor_type,
            )
        seq = require_strict_int(request, "seq", minimum=0)
        if seq < self._acked_seq or seq > self._outbox_seq:
            raise DomainError(
                "INVALID_VALUE",
                "seq %d must satisfy %d <= seq <= %d"
                % (seq, self._acked_seq, self._outbox_seq),
            )
        self._acked_seq = seq
        return {"acked_seq": seq}

    def _get_settlement(self, request):
        store_id = require_non_empty_str(request, "store_id")
        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)

        dispatched_cost = 0
        rma_credits = 0
        discrepancy_credits = 0
        for event in self._outbox:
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
            "net_payable": dispatched_cost - rma_credits - discrepancy_credits,
        }

    # ------------------------------------------------------------------
    # Cross-cutting actor authorization
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_actor(request):
        """Validate the optional ``actor`` field; default to SYSTEM."""
        if "actor" not in request or request["actor"] is None:
            return ACTOR_TYPE_SYSTEM, "SYSTEM"
        raw = request["actor"]
        if not isinstance(raw, dict):
            raise DomainError(
                "INVALID_ACTOR", "field 'actor' must be a dict"
            )
        if "type" not in raw:
            raise DomainError(
                "INVALID_ACTOR", "actor is missing required field: type"
            )
        actor_type = raw["type"]
        if type(actor_type) is not str or actor_type not in ACTOR_TYPES:
            raise DomainError(
                "INVALID_ACTOR",
                "actor 'type' must be one of %s" % ", ".join(ACTOR_TYPES),
            )
        if "id" not in raw:
            raise DomainError(
                "INVALID_ACTOR", "actor is missing required field: id"
            )
        actor_id = raw["id"]
        if type(actor_id) is not str:
            raise DomainError(
                "INVALID_ACTOR", "actor 'id' must be a string"
            )
        actor_id = actor_id.strip()
        if not actor_id:
            raise DomainError(
                "INVALID_ACTOR", "actor 'id' must be a non-empty string"
            )
        return actor_type, actor_id

    @staticmethod
    def _target_id_from_request(request, key):
        """Return a stripped string target id from the request, or None."""
        value = request.get(key)
        if type(value) is not str:
            return None
        stripped = value.strip()
        return stripped or None

    def _store_scope_target(self, op, request):
        """Resolve the store id a STORE-scoped ``op`` acts upon (or None)."""
        if op in _STORE_REQUEST_TARGET_OPS:
            return self._target_id_from_request(request, "store_id")
        po_id = self._target_id_from_request(request, "po_id")
        if po_id is None:
            return None
        po = self._pos.get(po_id)
        if po is None:
            return None
        return po["store_id"]

    def _supplier_scope_target(self, op, request):
        """Resolve the supplier id a SUPPLIER-scoped ``op`` acts upon."""
        if op in _SUPPLIER_REQUEST_TARGET_OPS:
            return self._target_id_from_request(request, "supplier_id")
        spo_id = self._target_id_from_request(request, "spo_id")
        if spo_id is None:
            return None
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            return None
        return spo["supplier_id"]

    def _authorize(self, op, request):
        """Enforce actor permissions for ``op`` before any mutation.

        Read-only operations and unknown operations are not gated here. When a
        scoped target cannot be resolved the handler itself rejects the request
        (with zero side effects), so the check is deferred.
        """
        if op not in MUTATING_OPS:
            return
        actor_type, actor_id = self._parse_actor(request)
        if actor_type in (ACTOR_TYPE_SYSTEM, ACTOR_TYPE_ADMIN):
            return
        if actor_type == ACTOR_TYPE_WMS:
            if op not in WMS_OPS:
                raise DomainError(
                    "FORBIDDEN",
                    "actor type WMS is not permitted to call %s" % op,
                )
            return
        if actor_type == ACTOR_TYPE_STORE:
            if op not in STORE_SCOPED_OPS:
                raise DomainError(
                    "FORBIDDEN",
                    "actor type STORE is not permitted to call %s" % op,
                )
            target = self._store_scope_target(op, request)
            if target is not None and target != actor_id:
                raise DomainError(
                    "FORBIDDEN",
                    "store actor %s is not permitted to act for store %s"
                    % (actor_id, target),
                )
            return
        # ACTOR_TYPE_SUPPLIER
        if op not in SUPPLIER_SCOPED_OPS:
            raise DomainError(
                "FORBIDDEN",
                "actor type SUPPLIER is not permitted to call %s" % op,
            )
        target = self._supplier_scope_target(op, request)
        if target is not None and target != actor_id:
            raise DomainError(
                "FORBIDDEN",
                "supplier actor %s is not permitted to act for supplier %s"
                % (actor_id, target),
            )

    # ------------------------------------------------------------------
    # Per-(store, supplier) store credit
    # ------------------------------------------------------------------
    def _supplier_credit_limit_for(self, store_id, supplier_id):
        """Return the effective credit limit for a ``(store, supplier)`` pair."""
        override = self._supplier_credit_limits.get((store_id, supplier_id))
        if override is not None:
            return override
        store = self._stores.get(store_id)
        if store is None:
            return 0
        return store["credit_limit"]

    def _credit_used_for(self, store_id, supplier_id):
        """Return the credit currently consumed by one ``(store, supplier)``."""
        return self._credit_used.get((store_id, supplier_id), 0)

    def _store_credit_used_total(self, store_id):
        """Sum ``credit_used`` across every supplier bucket of ``store_id``."""
        total = 0
        for (used_store_id, _supplier_id), used in self._credit_used.items():
            if used_store_id == store_id:
                total += used
        return total

    def _require_credit_headroom(self, store_id, supplier_id, amount):
        """Raise CREDIT_LIMIT_EXCEEDED unless the bucket can absorb ``amount``."""
        if amount <= 0:
            return
        used = self._credit_used_for(store_id, supplier_id)
        limit = self._supplier_credit_limit_for(store_id, supplier_id)
        if used + amount > limit:
            raise DomainError(
                "CREDIT_LIMIT_EXCEEDED",
                "credit limit exceeded for store %s supplier %s"
                % (store_id, supplier_id),
            )

    def _charge_credit(self, store_id, breakdown):
        """Charge each ``(supplier_id, amount)`` pair to its own bucket."""
        for supplier_id, amount in breakdown:
            if amount <= 0:
                continue
            key = (store_id, supplier_id)
            self._credit_used[key] = self._credit_used.get(key, 0) + amount

    def _refund_credit(self, store_id, supplier_id, amount):
        """Refund up to ``amount`` from one bucket (floored at 0).

        Returns the amount actually refunded.
        """
        if amount <= 0:
            return 0
        key = (store_id, supplier_id)
        used = self._credit_used.get(key, 0)
        if used <= 0:
            return 0
        refund = amount if amount <= used else used
        self._credit_used[key] = used - refund
        return refund

    def _sku_supplier_id(self, sku_id):
        """Return the SKU's default registered supplier id (or None)."""
        sku = self._skus.get(sku_id)
        if sku is None:
            return None
        return sku["supplier_id"]

    @staticmethod
    def _line_supplier_each(line):
        """Return the ordered ``{supplier_id: quantity_each}`` of one line.

        PO lines aggregate quantities per ``sku_id`` (the public response
        shape never mentions suppliers); the per-supplier split of that
        quantity is tracked on the internal line record instead.
        """
        suppliers = line.get("suppliers")
        if suppliers:
            return dict(suppliers)
        supplier_id = line.get("supplier_id")
        if supplier_id is not None:
            return {supplier_id: line["quantity_each"]}
        return {}

    def _line_supplier_each_or_default(self, line):
        """Like :meth:`_line_supplier_each`, defaulting to the SKU supplier."""
        per = self._line_supplier_each(line)
        if per:
            return per
        supplier_id = self._sku_supplier_id(line["sku_id"])
        return {supplier_id: line["quantity_each"]}

    def _apportion_line_suppliers(self, line, quantity):
        """Split ``quantity`` of ``line`` across its suppliers (first-seen)."""
        result = {}
        remaining = quantity
        per = self._line_supplier_each_or_default(line)
        for supplier_id, available in per.items():
            if remaining <= 0:
                break
            take = available if available < remaining else remaining
            if take > 0:
                result[supplier_id] = take
                remaining -= take
        if remaining > 0:
            supplier_id = self._sku_supplier_id(line["sku_id"])
            result[supplier_id] = result.get(supplier_id, 0) + remaining
        return result

    @staticmethod
    def _complement_suppliers(per, taken):
        """Return ``per`` minus ``taken`` per supplier, dropping empties."""
        result = {}
        for supplier_id, quantity in per.items():
            left = quantity - taken.get(supplier_id, 0)
            if left > 0:
                result[supplier_id] = left
        return result

    def _remove_line_suppliers(self, line, supplier_id, quantity):
        """Reduce ``line``'s supplier split by ``quantity`` (named supplier).

        Any shortfall the named supplier cannot cover is drawn greedily from
        the remaining suppliers in first-seen order.
        """
        result = {}
        remaining = quantity
        per = self._line_supplier_each_or_default(line)
        for sid, available in per.items():
            take = 0
            if remaining > 0 and sid == supplier_id:
                take = available if available < remaining else remaining
                remaining -= take
            result[sid] = available - take
        if remaining > 0:
            for sid in list(result):
                if remaining <= 0:
                    break
                take = result[sid] if result[sid] < remaining else remaining
                result[sid] -= take
                remaining -= take
        return {sid: qty for sid, qty in result.items() if qty > 0}

    def _supplier_cost_breakdown(self, lines, unit_price):
        """Return ordered ``(supplier_id, cost)`` pairs for PO lines.

        Each line's quantity is attributed to ``line.supplier_id`` when
        provided, otherwise to the SKU's default registered supplier.
        """
        totals = {}
        order = []
        for line in lines:
            for supplier_id, quantity_each in self._line_supplier_each_or_default(
                line
            ).items():
                if supplier_id not in totals:
                    order.append(supplier_id)
                    totals[supplier_id] = 0
                totals[supplier_id] += quantity_each * unit_price
        return [(supplier_id, totals[supplier_id]) for supplier_id in order]

    def _po_charge_breakdown(self, po):
        """Fallback per-supplier charge breakdown derived from a PO's lines."""
        if po.get("price_map"):
            return dict(self._po_original_breakdown(po))
        return dict(
            self._supplier_cost_breakdown(po["lines"], po.get("unit_price", 0))
        )

    def _po_charges(self, po):
        """Return the per-supplier charges actually applied for ``po``."""
        charges = po.get("credit_charges")
        if charges is None:
            charges = self._po_charge_breakdown(po)
        return charges

    def _record_po_charge(self, po, supplier_id, amount):
        """Track the credit charged to one bucket on a PO record."""
        charges = po.get("credit_charges")
        if charges is None:
            charges = {}
            po["credit_charges"] = charges
        charges[supplier_id] = charges.get(supplier_id, 0) + amount

    # ------------------------------------------------------------------
    # Multi-currency: store currencies, FX rates & price lists
    # ------------------------------------------------------------------
    def _store_currency(self, store_id):
        """Return the transacting currency of ``store_id`` (default USD)."""
        return self._store_currencies.get(store_id, BASE_CURRENCY)

    def _request_fx_date(self):
        """Return the business date used for FX lookups (or ``None``)."""
        if self._active_occurred_at is not None:
            return self._active_occurred_at
        if self._clock is not None:
            return self._clock
        return None

    def _effective_fx_rate(self, from_currency, to_currency):
        """Return the effective ``rate_ppm`` (or ``None`` when unregistered)."""
        if from_currency == to_currency:
            return PPM_SCALE
        entries = self._fx_rates.get((from_currency, to_currency))
        if not entries:
            return None
        as_of = self._request_fx_date()
        if as_of is None:
            # No business date available: the most recent registration wins.
            best = None
            for entry in entries:
                if best is None or entry["seq"] > best["seq"]:
                    best = entry
            return best["rate_ppm"]
        best = None
        for entry in entries:
            if entry["effective_date"] > as_of:
                continue
            if best is None:
                best = entry
                continue
            if entry["effective_date"] > best["effective_date"]:
                best = entry
            elif (
                entry["effective_date"] == best["effective_date"]
                and entry["seq"] > best["seq"]
            ):
                best = entry
        if best is None:
            return None
        return best["rate_ppm"]

    def _require_fx_rate(self, from_currency, to_currency=BASE_CURRENCY):
        """Return the effective rate from ``from_currency`` to ``to_currency``.

        Raises NOT_FOUND when no effective rate has been registered, so an
        order in an unconvertible currency is rejected atomically.
        """
        rate_ppm = self._effective_fx_rate(from_currency, to_currency)
        if rate_ppm is None:
            raise DomainError(
                "NOT_FOUND",
                "no effective fx rate from %s to %s"
                % (from_currency, to_currency),
            )
        return rate_ppm

    @staticmethod
    def _parse_optional_unit_price(request):
        """Return the optional explicit ``unit_price`` (or ``None``)."""
        if "unit_price" not in request:
            return None
        raw = request["unit_price"]
        if raw is None:
            return None
        return require_strict_int(request, "unit_price", minimum=0)

    def _price_list_price(self, sku_id, supplier_id, currency):
        """Return the registered price-list unit price (or ``None``)."""
        return self._price_lists.get((sku_id, supplier_id, currency))

    def _original_breakdown(self, lines, price_of):
        """Return ordered ``(supplier_id, original-cost)`` pairs for ``lines``.

        ``price_of(sku_id, supplier_id)`` resolves the per-each unit price of
        each line's supplier split in the store's own currency.
        """
        totals = {}
        order = []
        for line in lines:
            sku_id = line["sku_id"]
            per = self._line_supplier_each_or_default(line)
            for supplier_id, quantity_each in per.items():
                if supplier_id not in totals:
                    order.append(supplier_id)
                    totals[supplier_id] = 0
                totals[supplier_id] += quantity_each * price_of(
                    sku_id, supplier_id
                )
        return [(supplier_id, totals[supplier_id]) for supplier_id in order]

    @staticmethod
    def _apply_fx(original_breakdown, rate_ppm):
        """Convert per-supplier original amounts to base currency (USD).

        Every amount is floored with strict integer division. Any residual
        left by the per-supplier flooring is attributed to the first supplier
        with a positive charge so the sum of the per-supplier base charges is
        exactly ``(original_total * rate_ppm) // 1_000_000``.
        """
        base_pairs = []
        original_total = 0
        for supplier_id, amount in original_breakdown:
            original_total += amount
            if amount <= 0:
                base_pairs.append([supplier_id, 0])
                continue
            base_pairs.append(
                [supplier_id, (amount * rate_ppm) // PPM_SCALE]
            )
        base_total = (original_total * rate_ppm) // PPM_SCALE
        floored = 0
        for pair in base_pairs:
            floored += pair[1]
        residual = base_total - floored
        if residual > 0:
            for pair in base_pairs:
                if pair[1] > 0:
                    pair[1] += residual
                    break
        return (
            [(pair[0], pair[1]) for pair in base_pairs],
            original_total,
            base_total,
        )

    def _price_resolver(self, currency, unit_price, price_map):
        """Return a cached ``price_of(sku_id, supplier_id)`` resolver.

        An explicit ``unit_price`` wins for every line; otherwise the price
        list for ``(sku_id, supplier_id, currency)`` is consulted and a
        missing entry rejects the whole order with NOT_FOUND.
        """

        def price_of(sku_id, supplier_id):
            if unit_price is not None:
                price_map[(sku_id, supplier_id)] = unit_price
                return unit_price
            key = (sku_id, supplier_id)
            if key in price_map:
                return price_map[key]
            price = self._price_list_price(sku_id, supplier_id, currency)
            if price is None:
                raise DomainError(
                    "NOT_FOUND",
                    "no price list entry for sku %s supplier %s currency %s"
                    % (sku_id, supplier_id, currency),
                )
            price_map[key] = price
            return price

        return price_of

    @staticmethod
    def _pricing_fields(
        currency, fx_rate_ppm, original_total_cost, base_total_cost, price_map
    ):
        """Return the pricing metadata stored on a PO record."""
        return {
            "currency": currency,
            "original_total_cost": original_total_cost,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": base_total_cost,
            "fx_rate_ppm": fx_rate_ppm,
            "price_map": dict(price_map),
        }

    @staticmethod
    def _display_unit_price(unit_price, price_map):
        """Return the representative unit price stored on a PO record."""
        if unit_price is not None:
            return unit_price
        values = set(price_map.values())
        if len(values) == 1:
            return next(iter(values))
        return 0

    def _po_unit_price(self, po, sku_id, supplier_id):
        """Return the locked original-currency unit price inside ``po``."""
        price_map = po.get("price_map")
        if price_map:
            price = price_map.get((sku_id, supplier_id))
            if price is not None:
                return price
            for (p_sku_id, _p_supplier_id), value in price_map.items():
                if p_sku_id == sku_id:
                    return value
            for value in price_map.values():
                return value
        return po.get("unit_price", 0)

    def _po_base_amount(self, po, sku_id, quantity_each):
        """Return the locked base-currency cost of ``quantity_each`` each."""
        price_map = po.get("price_map") or {}
        supplier_id = None
        for p_sku_id, p_supplier_id in price_map:
            if p_sku_id == sku_id:
                supplier_id = p_supplier_id
                break
        unit_price = self._po_unit_price(po, sku_id, supplier_id)
        rate_ppm = po.get("fx_rate_ppm", PPM_SCALE)
        return (quantity_each * unit_price * rate_ppm) // PPM_SCALE

    def _po_original_breakdown(self, po, lines=None):
        """Return the locked original-currency per-supplier cost of ``po``."""
        if lines is None:
            lines = po.get("lines", [])
        return self._original_breakdown(
            lines, lambda sku_id, supplier_id: self._po_unit_price(
                po, sku_id, supplier_id
            )
        )

    def _recompute_po_charges(self, po):
        """Re-derive a PO's supplier charges from its (reduced) lines.

        Refunds every ``(store_id, supplier_id)`` bucket by the difference
        between the previously charged base amount and the newly computed one,
        leaving an exact zero residual when a PO is fully reduced. Returns the
        total amount actually refunded.
        """
        store_id = po["store_id"]
        rate_ppm = po.get("fx_rate_ppm", PPM_SCALE)
        original_breakdown = self._po_original_breakdown(po)
        base_breakdown, original_total, base_total = self._apply_fx(
            original_breakdown, rate_ppm
        )

        new_charges = {}
        for supplier_id, amount in base_breakdown:
            if amount > 0:
                new_charges[supplier_id] = (
                    new_charges.get(supplier_id, 0) + amount
                )

        old_charges = po.get("credit_charges")
        if old_charges is None:
            old_charges = {}

        refunded = 0
        suppliers = []
        for supplier_id in list(old_charges):
            if supplier_id not in suppliers:
                suppliers.append(supplier_id)
        for supplier_id in new_charges:
            if supplier_id not in suppliers:
                suppliers.append(supplier_id)
        for supplier_id in suppliers:
            delta = old_charges.get(supplier_id, 0) - new_charges.get(
                supplier_id, 0
            )
            if delta > 0:
                refunded += self._refund_credit(store_id, supplier_id, delta)

        po["credit_charges"] = dict(new_charges)
        po["original_total_cost"] = original_total
        po["base_total_cost"] = base_total
        po["total_cost"] = base_total
        return refunded

    # ------------------------------------------------------------------
    # Currency administration operations
    # ------------------------------------------------------------------
    def _set_store_currency(self, request):
        store_id = require_non_empty_str(request, "store_id")
        currency = require_currency(request, "currency")
        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        self._store_currencies[store_id] = currency
        return {"store_id": store_id, "currency": currency}

    def _set_fx_rate(self, request):
        from_currency = require_currency(request, "from_currency")
        to_currency = require_currency(request, "to_currency")
        rate_ppm = require_strict_int(request, "rate_ppm", exclusive_minimum=0)
        effective_date = require_iso_date(request, "effective_date")
        self._fx_rate_seq += 1
        self._fx_rates.setdefault((from_currency, to_currency), []).append(
            {
                "rate_ppm": rate_ppm,
                "effective_date": effective_date,
                "seq": self._fx_rate_seq,
            }
        )
        return {
            "from_currency": from_currency,
            "to_currency": to_currency,
            "rate_ppm": rate_ppm,
            "effective_date": effective_date,
        }

    def _register_price_list(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        currency = require_currency(request, "currency")
        unit_price = require_strict_int(request, "unit_price", minimum=0)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if supplier_id not in self._suppliers:
            raise DomainError(
                "NOT_FOUND", "unknown supplier: %s" % supplier_id
            )
        self._price_lists[(sku_id, supplier_id, currency)] = unit_price
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "currency": currency,
            "unit_price": unit_price,
        }

    def _get_po_pricing(self, request):
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        po_id = require_non_empty_str(request, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)
        base_total_cost = po.get("base_total_cost", po["total_cost"])
        return {
            "po_id": po_id,
            "currency": po.get("currency", BASE_CURRENCY),
            "original_total_cost": po.get("original_total_cost", base_total_cost),
            "base_currency": BASE_CURRENCY,
            "base_total_cost": base_total_cost,
            "fx_rate_ppm": po.get("fx_rate_ppm", PPM_SCALE),
        }

    # ------------------------------------------------------------------
    # Registration operations
    # ------------------------------------------------------------------
    def _register_supplier(self, request):
        supplier_id = require_non_empty_str(request, "supplier_id")
        name = require_non_empty_str(request, "name")
        if supplier_id in self._suppliers:
            raise DomainError(
                "DUPLICATE_ID", "supplier already exists: %s" % supplier_id
            )
        entity = {"supplier_id": supplier_id, "name": name}
        self._suppliers[supplier_id] = entity
        return dict(entity)

    def _register_dc(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        name = require_non_empty_str(request, "name")
        region = require_non_empty_str(request, "region")
        if dc_id in self._dcs:
            raise DomainError("DUPLICATE_ID", "dc already exists: %s" % dc_id)
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self._dcs[dc_id] = entity
        return dict(entity)

    def _register_store(self, request):
        store_id = require_non_empty_str(request, "store_id")
        name = require_non_empty_str(request, "name")
        tier = require_enum(request, "tier", TIERS)
        credit_limit = require_strict_int(request, "credit_limit", minimum=0)
        if store_id in self._stores:
            raise DomainError("DUPLICATE_ID", "store already exists: %s" % store_id)
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self._stores[store_id] = entity
        return dict(entity)

    def _register_sku(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        name = require_non_empty_str(request, "name")
        supplier_id = require_non_empty_str(request, "supplier_id")
        units_per_case = require_strict_int(
            request, "units_per_case", exclusive_minimum=0
        )
        cases_per_pallet = require_strict_int(
            request, "cases_per_pallet", exclusive_minimum=0
        )
        if sku_id in self._skus:
            raise DomainError("DUPLICATE_ID", "sku already exists: %s" % sku_id)
        if supplier_id not in self._suppliers:
            raise DomainError(
                "NOT_FOUND", "unknown supplier: %s" % supplier_id
            )
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._skus[sku_id] = entity
        return dict(entity)

    def _register_vendor_pack(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        units_per_case = require_strict_int(
            request, "units_per_case", exclusive_minimum=0
        )
        cases_per_pallet = require_strict_int(
            request, "cases_per_pallet", exclusive_minimum=0
        )
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if supplier_id not in self._suppliers:
            raise DomainError("NOT_FOUND", "unknown supplier: %s" % supplier_id)
        # The SKU's default supplier already owns the default pack configuration.
        if (
            supplier_id == sku["supplier_id"]
            or (sku_id, supplier_id) in self._vendor_packs
        ):
            raise DomainError(
                "DUPLICATE_ID",
                "vendor pack already exists for sku %s and supplier %s"
                % (sku_id, supplier_id),
            )
        pack = {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._vendor_packs[(sku_id, supplier_id)] = pack
        return dict(pack)

    # ------------------------------------------------------------------
    # Order multiples & supplier minimum order quantities
    # ------------------------------------------------------------------
    def _order_multiple_for(self, sku_id):
        """Return the configured order multiple for ``sku_id`` (default 1)."""
        return self._order_multiples.get(sku_id, 1)

    def _supplier_moq_for(self, sku_id, supplier_id):
        """Return the configured MOQ for ``(sku_id, supplier_id)`` (default 1)."""
        return self._supplier_moqs.get((sku_id, supplier_id), 1)

    def _require_order_multiple(self, sku_id, quantity_each, label):
        """Reject unless ``quantity_each`` is a whole multiple for ``sku_id``."""
        mult = self._order_multiple_for(sku_id)
        if quantity_each % mult != 0:
            raise DomainError(
                "ORDER_MULTIPLE_VIOLATION",
                "%s %d each for sku %s is not a multiple of %d"
                % (label, quantity_each, sku_id, mult),
            )

    def _set_sku_order_rules(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        has_multiple = "order_multiple_each" in request
        has_supplier = "supplier_id" in request
        has_moq = "moq_each" in request
        if has_supplier != has_moq:
            raise DomainError(
                "INVALID_VALUE",
                "supplier_id and moq_each must be provided together",
            )
        if not has_multiple and not has_supplier:
            raise DomainError(
                "INVALID_VALUE",
                "must provide order_multiple_each or supplier_id with moq_each",
            )

        new_multiple = None
        if has_multiple:
            new_multiple = require_strict_int(
                request, "order_multiple_each", minimum=1
            )

        moq_supplier_id = None
        new_moq = None
        if has_supplier:
            moq_supplier_id = require_non_empty_str(request, "supplier_id")
            # Raises SUPPLIER_MISMATCH unless the supplier is linked to the SKU.
            self._resolve_pack(sku, moq_supplier_id)
            new_moq = require_strict_int(request, "moq_each", minimum=1)

        # All checks passed: apply the mutation atomically.
        if new_multiple is not None:
            self._order_multiples[sku_id] = new_multiple
        if new_moq is not None:
            self._supplier_moqs[(sku_id, moq_supplier_id)] = new_moq

        supplier_moqs = {}
        for (moq_sku_id, supplier_id), moq_each in self._supplier_moqs.items():
            if moq_sku_id == sku_id:
                supplier_moqs[supplier_id] = moq_each
        return {
            "sku_id": sku_id,
            "order_multiple_each": self._order_multiple_for(sku_id),
            "supplier_moqs": supplier_moqs,
        }

    # ------------------------------------------------------------------
    # Queries & conversion
    # ------------------------------------------------------------------
    def _convert_uom(self, request):
        sku_id = require_non_empty_str(request, "sku_id")
        unit = require_enum(request, "unit", UOMS)
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        pack = self._resolve_pack(sku, request.get("supplier_id"))
        quantity_each = self._convert_with_pack(pack, quantity, unit)
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    def _get_entity(self, request):
        entity_type = require_enum(request, "entity_type", ENTITY_TYPES)
        entity_id = require_non_empty_str(request, "id")
        store = {
            "supplier": self._suppliers,
            "dc": self._dcs,
            "store": self._stores,
            "sku": self._skus,
        }[entity_type]
        entity = store.get(entity_id)
        if entity is None:
            raise DomainError(
                "NOT_FOUND", "unknown %s: %s" % (entity_type, entity_id)
            )
        result = dict(entity)
        if entity_type == "sku" and entity_id in self._discontinued:
            result["status"] = SKU_STATUS_DISCONTINUED
        return result

    # ------------------------------------------------------------------
    # Stock ledger (append-only, double entry)
    # ------------------------------------------------------------------
    def _resolve_pack(self, sku, supplier_id):
        """Resolve the pack configuration to use for ``sku``.

        ``supplier_id`` omitted/``None`` selects the SKU's default pack. A
        provided supplier must be a non-empty string naming either the SKU's
        default supplier or a registered vendor pack for the SKU.
        """
        if supplier_id is None:
            return sku
        if type(supplier_id) is not str:
            raise DomainError(
                "INVALID_TYPE", "field 'supplier_id' must be a string"
            )
        linked_supplier_id = supplier_id.strip()
        if not linked_supplier_id:
            raise DomainError(
                "INVALID_VALUE",
                "field 'supplier_id' must be a non-empty string",
            )
        if linked_supplier_id == sku["supplier_id"]:
            return sku
        pack = self._vendor_packs.get((sku["sku_id"], linked_supplier_id))
        if pack is None:
            raise DomainError(
                "SUPPLIER_MISMATCH",
                "supplier %s is not linked to sku %s"
                % (linked_supplier_id, sku["sku_id"]),
            )
        return pack

    @staticmethod
    def _convert_with_pack(pack, quantity, unit):
        """Convert an integral quantity in ``unit`` to integral Each."""
        if unit == "EACH":
            return quantity
        if unit == "CASE":
            return quantity * pack["units_per_case"]
        return quantity * pack["cases_per_pallet"] * pack["units_per_case"]

    @staticmethod
    def _to_each(sku, quantity, unit):
        """Convert an integral quantity in ``unit`` to integral Each."""
        return RetailSystem._convert_with_pack(sku, quantity, unit)

    def _balance_for(self, bucket, sku_id):
        """Return the net ledger balance of ``(bucket, sku_id)`` in O(1).

        The value is derived from the append-only ledger (never from the
        materialized projection, which may drift), but is maintained
        incrementally as movements are appended.
        """
        return self._ledger_balances.get((bucket, sku_id), 0)

    def _index_ledger_delta(self, bucket, sku_id, occurred_at, delta):
        """Fold one ledger leg into the balance and business-date indexes."""
        if bucket is None:
            return
        key = (bucket, sku_id)
        self._ledger_balances[key] = self._ledger_balances.get(key, 0) + delta
        if occurred_at is None:
            return
        deltas = self._asof_deltas.get(key)
        if deltas is None:
            deltas = {}
            self._asof_deltas[key] = deltas
        deltas[occurred_at] = deltas.get(occurred_at, 0) + delta
        self._asof_cache.pop(key, None)

    def _balance_as_of(self, bucket, sku_id, as_of_date):
        """Return the ledger balance of ``(bucket, sku_id)`` as of a date."""
        key = (bucket, sku_id)
        deltas = self._asof_deltas.get(key)
        if not deltas:
            return 0
        cached = self._asof_cache.get(key)
        if cached is None:
            dates = sorted(deltas)
            prefix = []
            running = 0
            for date in dates:
                running += deltas[date]
                prefix.append(running)
            cached = (dates, prefix)
            self._asof_cache[key] = cached
        dates, prefix = cached
        position = bisect.bisect_right(dates, as_of_date)
        if position == 0:
            return 0
        return prefix[position - 1]

    def _validate_movement(self, request):
        """Validate the shared fields of a stock-in / stock-out request."""
        movement_id = require_non_empty_str(request, "movement_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if movement_id in self._movement_ids:
            raise DomainError(
                "DUPLICATE_ID", "movement already exists: %s" % movement_id
            )
        quantity_each = self._to_each(sku, quantity, unit)
        return movement_id, dc_id, sku_id, quantity_each

    def _materialized_for(self, bucket, sku_id):
        """Return the materialized balance of ``(bucket, sku_id)`` (default 0)."""
        return self._materialized.get((bucket, sku_id), 0)

    def _adjust_materialized(self, bucket, sku_id, delta):
        """Adjust the materialized balance of ``(bucket, sku_id)`` by ``delta``."""
        if type(delta) is not int:  # pragma: no cover - defensive
            raise DomainError("INVALID_TYPE", "delta must be an integer")
        key = (bucket, sku_id)
        self._materialized[key] = self._materialized.get(key, 0) + delta

    def _append_movement(
        self,
        movement_id,
        from_bucket,
        to_bucket,
        sku_id,
        quantity_each,
        cause_id,
    ):
        """Append an immutable movement record to the ledger.

        Every movement internally records its business-time stamp
        (``occurred_at``) and its causal reference (``cause_ref``). The public
        ``export_ledger`` shape is unaffected.
        """
        if type(quantity_each) is not int:  # pragma: no cover - defensive
            raise DomainError("INVALID_TYPE", "quantity_each must be an integer")
        occurred_at = self._active_occurred_at
        if occurred_at is None:
            occurred_at = self._clock
        cause_op = self._active_op
        if type(cause_op) is not str:  # pragma: no cover - defensive
            cause_op = ""
        record = (movement_id, from_bucket, to_bucket, sku_id, quantity_each)
        self._movements.append(record)
        self._movement_ids.add(movement_id)
        self._movement_index[movement_id] = record
        self._movement_meta[movement_id] = {
            "occurred_at": occurred_at,
            "cause_ref": {"op": cause_op, "id": cause_id},
        }
        self._index_ledger_delta(
            from_bucket, sku_id, occurred_at, -quantity_each
        )
        self._index_ledger_delta(to_bucket, sku_id, occurred_at, quantity_each)
        if from_bucket is not None:
            self._adjust_materialized(from_bucket, sku_id, -quantity_each)
            # Any deduction from a DC's AVAILABLE bucket spills into that
            # DC's named bins first (ascending bin_id) and only the remainder
            # comes out of UNASSIGNED stock.
            self._deplete_bins_for_available(
                from_bucket, sku_id, quantity_each
            )
        if to_bucket is not None:
            self._adjust_materialized(to_bucket, sku_id, quantity_each)

    def _deplete_bins_for_available(self, from_bucket, sku_id, quantity_each):
        """Spill an AVAILABLE-bucket deduction into the DC's named bins.

        Named bins holding ``sku_id`` are consumed in ascending ``bin_id``
        order; any quantity not covered by bins is implicitly taken from
        ``UNASSIGNED`` stock (which is always ``total_available - assigned``).
        """
        dc_id = self._bin_dcs_by_bucket.get(from_bucket)
        if dc_id is None:
            return
        bin_ids = self._dc_bin_ids.get(dc_id)
        if not bin_ids:
            return
        remaining = quantity_each
        for bin_id in sorted(bin_ids):
            if remaining <= 0:
                break
            holdings = self._bin_holdings.get((dc_id, bin_id))
            if not holdings:
                continue
            held = holdings.get(sku_id, 0)
            if held <= 0:
                continue
            take = held if held < remaining else remaining
            held -= take
            remaining -= take
            if held > 0:
                holdings[sku_id] = held
            else:
                holdings.pop(sku_id, None)
            if not holdings:
                self._bin_holdings.pop((dc_id, bin_id), None)

    # ------------------------------------------------------------------
    # As-of audit queries & movement lineage
    # ------------------------------------------------------------------
    def _require_movement(self, request):
        """Fetch ``movement_id`` and return its stored ledger record."""
        movement_id = require_non_empty_str(request, "movement_id")
        record = self._movement_index.get(movement_id)
        if record is None:
            raise DomainError("NOT_FOUND", "unknown movement: %s" % movement_id)
        return movement_id, record

    def _get_movement_meta(self, request):
        movement_id, record = self._require_movement(request)
        _mid, from_bucket, to_bucket, sku_id, quantity_each = record
        meta = self._movement_meta[movement_id]
        cause = meta["cause_ref"]
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "occurred_at": meta["occurred_at"],
            "cause_ref": {"op": cause["op"], "id": cause["id"]},
        }

    def _get_balance_as_of(self, request):
        bucket = require_non_empty_str(request, "bucket")
        sku_id = require_non_empty_str(request, "sku_id")
        as_of_date = require_iso_date(request, "as_of_date")
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        total = self._balance_as_of(bucket, sku_id, as_of_date)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quantity_each": total,
        }

    def _trace_movement(self, request):
        movement_id, _record = self._require_movement(request)
        entity_id = self._movement_meta[movement_id]["cause_ref"]["id"]
        chain = []
        for entry in self._movements:
            entry_id = entry[0]
            meta = self._movement_meta[entry_id]
            if meta["cause_ref"]["id"] == entity_id:
                chain.append(
                    {
                        "movement_id": entry_id,
                        "op": meta["cause_ref"]["op"],
                        "from_bucket": entry[1],
                        "to_bucket": entry[2],
                        "quantity_each": entry[4],
                        "occurred_at": meta["occurred_at"],
                    }
                )
            if entry_id == movement_id:
                break
        return {
            "movement_id": movement_id,
            "entity_id": entity_id,
            "chain": chain,
        }

    def _stock_in(self, request):
        movement_id, dc_id, sku_id, quantity_each = self._validate_movement(request)
        from_bucket = EXTERNAL_VENDOR
        to_bucket = dc_available_bucket(dc_id)
        self._append_movement(
            movement_id,
            from_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=movement_id,
        )
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def _stock_out(self, request):
        movement_id, dc_id, sku_id, quantity_each = self._validate_movement(request)
        from_bucket = dc_available_bucket(dc_id)
        to_bucket = OUTBOUND_CONSUMED
        available = self._balance_for(from_bucket, sku_id)
        if available - quantity_each < 0:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s" % (from_bucket, sku_id),
            )
        self._append_movement(
            movement_id,
            from_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=movement_id,
        )
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def _get_balance(self, request):
        bucket = require_non_empty_str(request, "bucket")
        sku_id = require_non_empty_str(request, "sku_id")
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self._materialized_for(bucket, sku_id),
        }

    def _export_ledger(self, request):
        movements = [
            {
                "movement_id": movement_id,
                "from_bucket": from_bucket,
                "to_bucket": to_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            for movement_id, from_bucket, to_bucket, sku_id, quantity_each in self._movements
        ]
        return {"movements": movements}

    def _export_ledger_paged(self, request):
        """Return one deterministic page of ledger movements.

        ``cursor`` is the string form of the last 1-based sequence index that
        was returned (``"0"``, or an omitted cursor, starts from the
        beginning). Only the requested page is sliced out of the append-only
        ledger, so the export never materializes the whole ledger.
        """
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        limit = require_strict_int(request, "limit", minimum=1)
        cursor_seq = self._parse_seq_cursor(self._optional_cursor(request))
        start = 0 if cursor_seq is None else cursor_seq
        total = len(self._movements)
        stop = start + limit
        if stop > total:
            stop = total
        if start >= total:
            page = ()
        else:
            page = self._movements[start:stop]
        movements = [
            {
                "movement_id": movement_id,
                "from_bucket": from_bucket,
                "to_bucket": to_bucket,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
            }
            for movement_id, from_bucket, to_bucket, sku_id, quantity_each in page
        ]
        next_cursor = None
        if movements and stop < total:
            next_cursor = str(stop)
        return {
            "movements": movements,
            "next_cursor": next_cursor,
            "total_movements": total,
        }

    def _get_system_stats(self, request):
        """Return the current entity and log counts (all O(1) lookups)."""
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        return {
            "stores_count": len(self._stores),
            "dcs_count": len(self._dcs),
            "skus_count": len(self._skus),
            "pos_count": len(self._pos),
            "movements_count": len(self._movements),
            "outbox_count": len(self._outbox),
        }

    def _get_state_digest(self, request):
        """Return a deterministic snapshot digest of observable state.

        The digest is derived purely from ledger-derived balances, the
        per-(store, supplier) credit registry, the PO registry and the two
        append-only logs, so two systems that converge on the same state --
        regardless of the order in which their events were executed -- produce
        an identical digest.
        """
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)

        balances = {}
        for (bucket, sku_id), quantity_each in self._ledger_balances.items():
            if quantity_each == 0:
                continue
            if not is_internal_bucket(bucket):
                continue
            balances["%s|%s" % (bucket, sku_id)] = quantity_each
        ordered_balances = {key: balances[key] for key in sorted(balances)}

        credit_used = {}
        for (store_id, supplier_id), amount in self._credit_used.items():
            if amount == 0:
                continue
            credit_used["%s|%s" % (store_id, supplier_id)] = amount
        ordered_credit = {key: credit_used[key] for key in sorted(credit_used)}

        po_statuses = {}
        for po_id, po in self._pos.items():
            status = po.get("status")
            if type(status) is not str:  # pragma: no cover - defensive
                status = "" if status is None else str(status)
            po_statuses[po_id] = status
        ordered_po_statuses = {
            key: po_statuses[key] for key in sorted(po_statuses)
        }

        return {
            "balances": ordered_balances,
            "credit_used": ordered_credit,
            "po_statuses": ordered_po_statuses,
            "outbox_count": len(self._outbox),
            "movement_count": len(self._movements),
        }

    # ------------------------------------------------------------------
    # Store replenishment purchase orders
    # ------------------------------------------------------------------
    @staticmethod
    def _copy_po(po):
        """Return a defensive copy of a stored PO record."""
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
        if "children" in po:
            copy["children"] = list(po["children"])
        if "staged_po_id" in po:
            copy["staged_po_id"] = po["staged_po_id"]
        if "remaining_backorder_each" in po:
            copy["remaining_backorder_each"] = po["remaining_backorder_each"]
        if "substitutions" in po:
            copy["substitutions"] = [dict(item) for item in po["substitutions"]]
        # NOTE: ``expires_at`` (reservation TTL metadata) is intentionally not
        # part of the canonical PO response shape returned by ``get_po`` and
        # ``submit_po``; it is tracked internally by the clock engine only.
        return copy

    def _next_po_movement_id(self, po_id, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._po_movement_counter += 1
            candidate = "PO:%s:%s:%d" % (po_id, sku_id, self._po_movement_counter)
            if candidate not in self._movement_ids:
                return candidate

    def _parse_po_lines(self, request):
        """Validate PO lines and aggregate them per sku_id (first-seen order).

        Quantities are aggregated per ``sku_id`` for the public line shape,
        while the per-supplier split of each line is tracked separately: a
        line's supplier is ``line['supplier_id']`` when provided, otherwise
        the SKU's default registered ``supplier_id``.
        """
        if "lines" not in request:
            raise DomainError("MISSING_FIELD", "missing required field: lines")
        raw_lines = request["lines"]
        if not isinstance(raw_lines, list):
            raise DomainError("INVALID_TYPE", "field 'lines' must be a list")
        if not raw_lines:
            raise DomainError("INVALID_VALUE", "field 'lines' must be a non-empty list")

        order = []
        totals = {}
        supplier_totals = {}
        for index, raw_line in enumerate(raw_lines):
            if not isinstance(raw_line, dict):
                raise DomainError(
                    "INVALID_TYPE", "lines[%d] must be a dict" % index
                )
            sku_id = require_non_empty_str(raw_line, "sku_id")
            quantity = require_strict_int(raw_line, "quantity", exclusive_minimum=0)
            unit = require_enum(raw_line, "unit", UOMS)
            sku = self._skus.get(sku_id)
            if sku is None:
                raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
            raw_supplier_id = raw_line.get("supplier_id")
            pack = self._resolve_pack(sku, raw_supplier_id)
            if raw_supplier_id is None:
                supplier_id = sku["supplier_id"]
            else:
                supplier_id = raw_supplier_id.strip()
            quantity_each = self._convert_with_pack(pack, quantity, unit)
            if sku_id not in totals:
                order.append(sku_id)
                totals[sku_id] = 0
                supplier_totals[sku_id] = {}
            totals[sku_id] += quantity_each
            per = supplier_totals[sku_id]
            per[supplier_id] = per.get(supplier_id, 0) + quantity_each
        return [
            {
                "sku_id": sku_id,
                "quantity_each": totals[sku_id],
                "suppliers": dict(supplier_totals[sku_id]),
            }
            for sku_id in order
        ]

    @staticmethod
    def _parse_allow_cross_region(request):
        """Return the optional ``allow_cross_region`` flag (strict bool)."""
        if "allow_cross_region" not in request:
            return False
        raw = request["allow_cross_region"]
        if type(raw) is not bool:
            raise DomainError(
                "INVALID_TYPE", "field 'allow_cross_region' must be a boolean"
            )
        return raw

    def _require_store_region_match(self, store_id, dc_id, allow_cross_region):
        """Raise REGION_MISMATCH if a region-assigned store crosses regions."""
        if allow_cross_region:
            return
        store_region = self._store_regions.get(store_id)
        if store_region is None:
            return
        dc = self._dcs.get(dc_id)
        if dc is None:
            return
        if dc["region"] != store_region:
            raise DomainError(
                "REGION_MISMATCH",
                "store %s (region %s) may not use dc %s (region %s) "
                "without allow_cross_region"
                % (store_id, store_region, dc_id, dc["region"]),
            )

    def _region_filtered_priority(self, store_id, priority, allow_cross_region):
        """Restrict a DC affinity list to the store's assigned region."""
        if allow_cross_region:
            return priority
        store_region = self._store_regions.get(store_id)
        if store_region is None:
            return priority
        return [
            dc_id
            for dc_id in priority
            if dc_id in self._dcs and self._dcs[dc_id]["region"] == store_region
        ]

    def _lines_frozen_at(self, dc_id, lines):
        """Return True if any PO line SKU is frozen at ``dc_id``."""
        for line in lines:
            if (dc_id, line["sku_id"]) in self._frozen:
                return True
        return False

    def _require_dc_capacity(self, dc_id, lines):
        """Raise INSUFFICIENT_STOCK unless every line fits in ``dc_id``."""
        available_bucket = dc_available_bucket(dc_id)
        for line in lines:
            available = self._balance_for(available_bucket, line["sku_id"])
            if available < line["quantity_each"]:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    "insufficient stock in %s for sku %s"
                    % (available_bucket, line["sku_id"]),
                )
        return dc_id

    def _select_affinity_dc(self, priority, lines):
        """Pick the first eligible non-frozen DC with full stock coverage."""
        for candidate in priority:
            if self._lines_frozen_at(candidate, lines):
                continue
            available_bucket = dc_available_bucket(candidate)
            covered = True
            for line in lines:
                available = self._balance_for(available_bucket, line["sku_id"])
                if available < line["quantity_each"]:
                    covered = False
                    break
            if covered:
                return candidate
        raise DomainError(
            "NO_ELIGIBLE_DC",
            "no eligible dc can fulfil the purchase order",
        )

    def _select_split_dc(self, priority, lines):
        """Pick the non-frozen DC in ``priority`` with the largest immediate fill.

        Ties are broken by ``dc_priority`` order (first candidate wins).
        """
        best_dc = None
        best_total = None
        for candidate in priority:
            if self._lines_frozen_at(candidate, lines):
                continue
            available_bucket = dc_available_bucket(candidate)
            fulfilled = 0
            for line in lines:
                available = self._balance_for(available_bucket, line["sku_id"])
                requested = line["quantity_each"]
                mult = self._order_multiple_for(line["sku_id"])
                # Immediate fill is floored to a whole order multiple.
                fulfilled += (min(max(0, available), requested) // mult) * mult
            if best_total is None or fulfilled > best_total:
                best_total = fulfilled
                best_dc = candidate
        if best_dc is None:
            raise DomainError(
                "NO_ELIGIBLE_DC",
                "no eligible dc can fulfil the purchase order",
            )
        return best_dc

    def _submit_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        store_id = require_non_empty_str(request, "store_id")
        unit_price = self._parse_optional_unit_price(request)
        expires_at = self._parse_ttl_days(request)

        allow_split = False
        if "allow_split" in request:
            raw_allow_split = request["allow_split"]
            if type(raw_allow_split) is not bool:
                raise DomainError(
                    "INVALID_TYPE", "field 'allow_split' must be a boolean"
                )
            allow_split = raw_allow_split

        allow_substitution = False
        if "allow_substitution" in request:
            raw_allow_substitution = request["allow_substitution"]
            if type(raw_allow_substitution) is not bool:
                raise DomainError(
                    "INVALID_TYPE",
                    "field 'allow_substitution' must be a boolean",
                )
            allow_substitution = raw_allow_substitution

        allow_cross_region = self._parse_allow_cross_region(request)

        # dc_id is optional: omitted or None means "use store affinity routing".
        raw_dc_id = request.get("dc_id")
        explicit_dc = raw_dc_id is not None
        dc_id = require_non_empty_str(request, "dc_id") if explicit_dc else None

        if allow_substitution and not explicit_dc:
            raise DomainError(
                "INVALID_VALUE",
                "allow_substitution requires an explicit dc_id",
            )
        if allow_substitution and allow_split:
            raise DomainError(
                "INVALID_VALUE",
                "allow_substitution is not supported together with allow_split",
            )

        if po_id in self._pos:
            raise DomainError("DUPLICATE_ID", "po already exists: %s" % po_id)
        store = self._stores.get(store_id)
        if store is None:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if explicit_dc and dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)

        # The store's transacting currency and its effective rate into the
        # system base currency (USD) are locked in at order time.
        currency = self._store_currency(store_id)
        fx_rate_ppm = self._require_fx_rate(currency)

        lines = self._parse_po_lines(request)
        for line in lines:
            self._require_order_multiple(
                line["sku_id"], line["quantity_each"], "quantity"
            )
        if not allow_substitution:
            for line in lines:
                if line["sku_id"] in self._discontinued:
                    raise DomainError(
                        "INVALID_STATE",
                        "sku %s is discontinued" % line["sku_id"],
                    )

        priority = None
        if explicit_dc:
            self._require_store_region_match(
                store_id, dc_id, allow_cross_region
            )
            if not allow_substitution:
                for line in lines:
                    if (dc_id, line["sku_id"]) in self._frozen:
                        raise DomainError(
                            "FROZEN",
                            "sku %s at dc %s is frozen pending reconciliation"
                            % (line["sku_id"], dc_id),
                        )
        else:
            priority = self._dc_affinities.get(store_id)
            if not priority:
                raise DomainError(
                    "NO_DC_AFFINITY",
                    "store %s has no dc affinity configured" % store_id,
                )
            priority = self._region_filtered_priority(
                store_id, priority, allow_cross_region
            )

        total_quantity_each = 0
        for line in lines:
            total_quantity_each += line["quantity_each"]

        # Resolve the original-currency cost of every line (explicit unit
        # price wins, otherwise the price list for the store's currency) and
        # convert it to the base currency at the locked FX rate.
        price_map = {}
        price_of = self._price_resolver(currency, unit_price, price_map)
        original_breakdown = self._original_breakdown(lines, price_of)
        breakdown, original_total_cost, total_cost = self._apply_fx(
            original_breakdown, fx_rate_ppm
        )
        pricing = {
            "currency": currency,
            "fx_rate_ppm": fx_rate_ppm,
            "unit_price": unit_price,
            "price_of": price_of,
            "price_map": price_map,
            "original_breakdown": original_breakdown,
            "original_total_cost": original_total_cost,
            "base_breakdown": breakdown,
            "base_total_cost": total_cost,
        }

        if allow_substitution:
            return self._submit_po_with_substitution(
                po_id,
                store_id,
                dc_id,
                pricing,
                lines,
                total_quantity_each,
                expires_at,
            )

        # Cost is summed separately per supplier and every touched supplier's
        # headroom is verified atomically *before* any bucket is charged.
        for supplier_id, amount in breakdown:
            self._require_credit_headroom(store_id, supplier_id, amount)

        if allow_split:
            return self._submit_po_with_split(
                po_id,
                store_id,
                pricing,
                lines,
                explicit_dc,
                dc_id,
                priority,
                expires_at,
            )

        if explicit_dc:
            dc_id = self._require_dc_capacity(dc_id, lines)
        else:
            dc_id = self._select_affinity_dc(priority, lines)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        # All checks passed: apply the mutation atomically.
        for line in lines:
            movement_id = self._next_po_movement_id(po_id, line["sku_id"])
            self._append_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                line["sku_id"],
                line["quantity_each"],
                cause_id=po_id,
            )
        self._charge_credit(store_id, breakdown)

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": lines,
            "unit_price": self._display_unit_price(unit_price, price_map),
            "credit_charges": {},
        }
        po.update(
            self._pricing_fields(
                currency,
                fx_rate_ppm,
                original_total_cost,
                total_cost,
                price_map,
            )
        )
        for supplier_id, amount in breakdown:
            if amount > 0:
                self._record_po_charge(po, supplier_id, amount)
        if expires_at is not None:
            po["expires_at"] = expires_at
        self._pos[po_id] = po
        self._append_outbox_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            self._po_single_sku(po),
            total_quantity_each,
            total_cost,
        )
        return self._copy_po(po)

    def _submit_po_with_substitution(
        self,
        po_id,
        store_id,
        dc_id,
        pricing,
        lines,
        total_quantity_each,
        expires_at=None,
    ):
        """Submit a purchase order that may fall back to substitute SKUs.

        All validation and planning happens before any state is mutated, so a
        rejected request leaves the ledger, credit buckets and registries
        untouched.
        """
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        currency = pricing["currency"]
        fx_rate_ppm = pricing["fx_rate_ppm"]
        price_of = pricing["price_of"]
        price_map = pricing["price_map"]

        # Simulated remaining availability so overlapping substitute pools are
        # never double-counted during planning.
        simulated_available = {}

        def current_available(sku_id):
            if sku_id not in simulated_available:
                available = self._balance_for(available_bucket, sku_id)
                simulated_available[sku_id] = available if available > 0 else 0
            return simulated_available[sku_id]

        def consume(sku_id, quantity):
            simulated_available[sku_id] = current_available(sku_id) - quantity

        movements = []
        raw_lines = []
        substitutions = []
        charge_totals = {}
        charge_order = []

        def add_charge(supplier_id, amount):
            if supplier_id not in charge_totals:
                charge_order.append(supplier_id)
                charge_totals[supplier_id] = 0
            charge_totals[supplier_id] += amount

        for line in lines:
            original_sku_id = line["sku_id"]
            requested = line["quantity_each"]

            # 1. Direct allocation of the original SKU (only when it is
            # neither discontinued nor frozen at this DC), floored down to a
            # whole order multiple.
            direct_each = 0
            if (
                original_sku_id not in self._discontinued
                and (dc_id, original_sku_id) not in self._frozen
            ):
                mult = self._order_multiple_for(original_sku_id)
                available = current_available(original_sku_id)
                capped = available if available < requested else requested
                direct_each = (capped // mult) * mult

            if direct_each > 0:
                consume(original_sku_id, direct_each)
                direct_per = self._apportion_line_suppliers(line, direct_each)
                movements.append((original_sku_id, direct_each))
                raw_lines.append(
                    {
                        "sku_id": original_sku_id,
                        "quantity_each": direct_each,
                        "suppliers": dict(direct_per),
                    }
                )
                for supplier_id, quantity in direct_per.items():
                    add_charge(
                        supplier_id,
                        quantity * price_of(original_sku_id, supplier_id),
                    )

            # 2. Cover the remaining original-equivalent shortage from the
            # configured substitutes, in priority order.
            rem_equiv = requested - direct_each
            for substitute in self._substitutions.get(original_sku_id, []):
                if rem_equiv <= 0:
                    break
                substitute_sku_id = substitute["sku_id"]
                ratio = substitute["ratio"]
                if substitute_sku_id in self._discontinued:
                    continue
                if (dc_id, substitute_sku_id) in self._frozen:
                    continue
                available_sub = current_available(substitute_sku_id)
                take_equiv = available_sub // ratio
                if take_equiv > rem_equiv:
                    take_equiv = rem_equiv
                mult = self._order_multiple_for(substitute_sku_id)
                # ``take_equiv * ratio`` must be a whole multiple of ``mult``.
                step = mult // math.gcd(ratio, mult)
                take_equiv = (take_equiv // step) * step
                if take_equiv <= 0:
                    continue
                take_sub = take_equiv * ratio
                consume(substitute_sku_id, take_sub)
                substitute_supplier_id = self._sku_supplier_id(substitute_sku_id)
                movements.append((substitute_sku_id, take_sub))
                raw_lines.append(
                    {
                        "sku_id": substitute_sku_id,
                        "quantity_each": take_sub,
                        "suppliers": {substitute_supplier_id: take_sub},
                    }
                )
                add_charge(
                    substitute_supplier_id,
                    take_equiv
                    * price_of(substitute_sku_id, substitute_supplier_id),
                )
                substitutions.append(
                    {
                        "original_sku_id": original_sku_id,
                        "substitute_sku_id": substitute_sku_id,
                        "original_equiv_each": take_equiv,
                        "substitute_each": take_sub,
                    }
                )
                rem_equiv -= take_equiv

            if rem_equiv > 0:
                raise DomainError(
                    "INSUFFICIENT_STOCK",
                    "insufficient stock in %s for sku %s (%d each equivalent short)"
                    % (available_bucket, original_sku_id, rem_equiv),
                )

        # Aggregate the planned lines per sku_id (first-seen order).
        merged_order = []
        merged = {}
        for entry in raw_lines:
            sku_id = entry["sku_id"]
            if sku_id not in merged:
                merged_order.append(sku_id)
                merged[sku_id] = {
                    "sku_id": sku_id,
                    "quantity_each": 0,
                    "suppliers": {},
                }
            target = merged[sku_id]
            target["quantity_each"] += entry["quantity_each"]
            for supplier_id, quantity in entry["suppliers"].items():
                target["suppliers"][supplier_id] = (
                    target["suppliers"].get(supplier_id, 0) + quantity
                )
        plan_lines = [merged[sku_id] for sku_id in merged_order]

        original_breakdown = [
            (supplier_id, charge_totals[supplier_id])
            for supplier_id in charge_order
            if charge_totals[supplier_id] > 0
        ]
        breakdown, original_total_cost, total_cost = self._apply_fx(
            original_breakdown, fx_rate_ppm
        )
        for supplier_id, amount in breakdown:
            self._require_credit_headroom(store_id, supplier_id, amount)

        # All checks passed: apply the mutation atomically.
        for sku_id, quantity_each in movements:
            movement_id = self._next_po_movement_id(po_id, sku_id)
            self._append_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                quantity_each,
                cause_id=po_id,
            )
        self._charge_credit(store_id, breakdown)

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": plan_lines,
            "unit_price": self._display_unit_price(
                pricing["unit_price"], price_map
            ),
            "credit_charges": {},
            "substitutions": [dict(item) for item in substitutions],
        }
        po.update(
            self._pricing_fields(
                currency,
                fx_rate_ppm,
                original_total_cost,
                total_cost,
                price_map,
            )
        )
        for supplier_id, amount in breakdown:
            if amount > 0:
                self._record_po_charge(po, supplier_id, amount)
        if expires_at is not None:
            po["expires_at"] = expires_at
        self._pos[po_id] = po
        self._append_outbox_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            self._po_single_sku(po),
            total_quantity_each,
            total_cost,
        )
        return self._copy_po(po)

    def _submit_po_with_split(
        self,
        po_id,
        store_id,
        pricing,
        lines,
        explicit_dc,
        dc_id,
        priority,
        expires_at=None,
    ):
        """Submit a purchase order with ``allow_split=True`` semantics."""
        currency = pricing["currency"]
        fx_rate_ppm = pricing["fx_rate_ppm"]
        price_of = pricing["price_of"]
        price_map = pricing["price_map"]
        breakdown = pricing["base_breakdown"]
        original_total_cost = pricing["original_total_cost"]
        total_cost = pricing["base_total_cost"]

        if not explicit_dc:
            dc_id = self._select_split_dc(priority, lines)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        immediate_lines = []
        backorder_lines = []
        for line in lines:
            requested = line["quantity_each"]
            available = self._balance_for(available_bucket, line["sku_id"])
            mult = self._order_multiple_for(line["sku_id"])
            # Immediate reservation is floored to a whole order multiple; the
            # remainder is backordered.
            reservable = (min(max(0, available), requested) // mult) * mult
            shortfall = requested - reservable
            immediate_per = (
                self._apportion_line_suppliers(line, reservable)
                if reservable > 0
                else {}
            )
            if reservable > 0:
                immediate_lines.append(
                    {
                        "sku_id": line["sku_id"],
                        "quantity_each": reservable,
                        "suppliers": dict(immediate_per),
                    }
                )
            if shortfall > 0:
                backorder_lines.append(
                    {
                        "sku_id": line["sku_id"],
                        "quantity_each": shortfall,
                        "suppliers": self._complement_suppliers(
                            self._line_supplier_each_or_default(line),
                            immediate_per,
                        ),
                    }
                )

        (
            immediate_breakdown,
            immediate_original_cost,
            immediate_cost,
        ) = self._apply_fx(
            self._original_breakdown(immediate_lines, price_of), fx_rate_ppm
        )
        (
            _backorder_breakdown,
            backorder_original_cost,
            backorder_cost,
        ) = self._apply_fx(
            self._original_breakdown(backorder_lines, price_of), fx_rate_ppm
        )

        if not backorder_lines:
            # Full availability: behave like a normal reservation.
            for line in lines:
                movement_id = self._next_po_movement_id(po_id, line["sku_id"])
                self._append_movement(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    line["sku_id"],
                    line["quantity_each"],
                    cause_id=po_id,
                )
            self._charge_credit(store_id, breakdown)
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_RESERVED,
                "total_cost": total_cost,
                "lines": lines,
                "unit_price": self._display_unit_price(
                    pricing["unit_price"], price_map
                ),
                "credit_charges": {},
            }
            po.update(
                self._pricing_fields(
                    currency,
                    fx_rate_ppm,
                    original_total_cost,
                    total_cost,
                    price_map,
                )
            )
            for supplier_id, amount in breakdown:
                if amount > 0:
                    self._record_po_charge(po, supplier_id, amount)
            if expires_at is not None:
                po["expires_at"] = expires_at
            self._pos[po_id] = po
            self._append_outbox_event(
                "PO_RESERVED",
                po_id,
                store_id,
                dc_id,
                self._po_single_sku(po),
                sum(line["quantity_each"] for line in lines),
                total_cost,
            )
            return self._copy_po(po)

        if not immediate_lines:
            # Zero availability: everything is backordered. Nothing is charged.
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_BACKORDERED,
                "total_cost": 0,
                "lines": lines,
                "unit_price": self._display_unit_price(
                    pricing["unit_price"], price_map
                ),
                "credit_charges": {},
            }
            po.update(
                self._pricing_fields(
                    currency, fx_rate_ppm, 0, 0, price_map
                )
            )
            self._pos[po_id] = po
            self._append_outbox_event(
                "PO_RESERVED",
                po_id,
                store_id,
                dc_id,
                self._po_single_sku(po),
                0,
                0,
            )
            return self._copy_po(po)

        child_a_id = "%s-A" % po_id
        child_b_id = "%s-B" % po_id
        for child_id in (child_a_id, child_b_id):
            if child_id in self._pos:
                raise DomainError("DUPLICATE_ID", "po already exists: %s" % child_id)

        # Only the immediately reserved portion is charged, per supplier.
        # (``immediate_breakdown`` above is already expressed in base currency.)

        # All checks passed: apply the mutation atomically.
        for line in immediate_lines:
            movement_id = self._next_po_movement_id(child_a_id, line["sku_id"])
            self._append_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                line["sku_id"],
                line["quantity_each"],
                cause_id=child_a_id,
            )
        self._charge_credit(store_id, immediate_breakdown)

        child_a = {
            "po_id": child_a_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": immediate_cost,
            "lines": immediate_lines,
            "unit_price": self._display_unit_price(
                pricing["unit_price"], price_map
            ),
            "credit_charges": {},
        }
        child_a.update(
            self._pricing_fields(
                currency,
                fx_rate_ppm,
                immediate_original_cost,
                immediate_cost,
                price_map,
            )
        )
        for supplier_id, amount in immediate_breakdown:
            if amount > 0:
                self._record_po_charge(child_a, supplier_id, amount)
        if expires_at is not None:
            child_a["expires_at"] = expires_at
        child_b = {
            "po_id": child_b_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_BACKORDERED,
            "total_cost": backorder_cost,
            "lines": backorder_lines,
            "unit_price": self._display_unit_price(
                pricing["unit_price"], price_map
            ),
            "credit_charges": {},
        }
        child_b.update(
            self._pricing_fields(
                currency,
                fx_rate_ppm,
                backorder_original_cost,
                backorder_cost,
                price_map,
            )
        )
        root = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_SPLIT,
            "total_cost": immediate_cost,
            "lines": lines,
            "children": [child_a_id, child_b_id],
            "unit_price": self._display_unit_price(
                pricing["unit_price"], price_map
            ),
            "credit_charges": {},
        }
        root.update(
            self._pricing_fields(
                currency,
                fx_rate_ppm,
                immediate_original_cost,
                immediate_cost,
                price_map,
            )
        )
        self._pos[child_a_id] = child_a
        self._pos[child_b_id] = child_b
        self._pos[po_id] = root
        self._append_outbox_event(
            "PO_RESERVED",
            child_a_id,
            store_id,
            dc_id,
            self._po_single_sku(child_a),
            sum(line["quantity_each"] for line in immediate_lines),
            immediate_cost,
        )
        return self._copy_po(root)

    def _get_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)
        return self._copy_po(po)

    # ------------------------------------------------------------------
    # Pre-dispatch PO cancellation
    # ------------------------------------------------------------------
    @staticmethod
    def _new_cancel_plan():
        return {
            "status_updates": {},
            "movements": [],
            "lot_restores": [],
            "refunds": [],
            "released_each": 0,
            "leaf_order": [],
            "leaf_released": {},
            "leaf_refunded": {},
            "visited": set(),
        }

    @staticmethod
    def _cancel_plan_add_status(plan, po, status):
        plan["status_updates"][po["po_id"]] = (po, status)

    def _cancel_plan_status(self, plan, po_id):
        """Return the post-cancel status of ``po_id`` (planned or current)."""
        entry = plan["status_updates"].get(po_id)
        if entry is not None:
            return entry[1]
        po = self._pos.get(po_id)
        if po is None:
            return None
        return po["status"]

    def _plan_cancel(self, po, plan):
        """Validate and record the cancellation of ``po`` into ``plan``.

        Never mutates any state; raises DomainError when ``po`` cannot be
        cancelled (which leaves the whole cascade untouched).
        """
        po_id = po["po_id"]
        if po_id in plan["visited"]:
            return
        plan["visited"].add(po_id)

        status = po["status"]
        if status not in CANCELLABLE_PO_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                "po %s cannot be cancelled from status %s" % (po_id, status),
            )

        if status in (PO_STATUS_SPLIT, PO_STATUS_PARTIALLY_CANCELLED):
            for child_id in po.get("children", []):
                child = self._pos.get(child_id)
                if child is None:
                    continue
                if child["status"] == PO_STATUS_CANCELLED:
                    continue
                self._plan_cancel(child, plan)
            self._cancel_plan_add_status(plan, po, PO_STATUS_CANCELLED)
            return

        dc_id = po["dc_id"]
        leaf_released = 0
        if status == PO_STATUS_RESERVED:
            from_bucket = dc_reserved_bucket(dc_id)
            to_bucket = dc_available_bucket(dc_id)
            for line in po["lines"]:
                quantity_each = line["quantity_each"]
                plan["released_each"] += quantity_each
                leaf_released += quantity_each
                plan["movements"].append(
                    (
                        po_id,
                        from_bucket,
                        to_bucket,
                        line["sku_id"],
                        quantity_each,
                    )
                )
            for lot_allocation in po.get("lot_allocations", []):
                plan["lot_restores"].append(
                    (
                        lot_allocation["lot_id"],
                        lot_allocation["quantity_each"],
                    )
                )
            for supplier_id, amount in self._po_charges(po).items():
                plan["refunds"].append(
                    (po["store_id"], supplier_id, amount, po_id)
                )
        elif status == PO_STATUS_STAGED:
            from_bucket = dc_outbound_staging_bucket(dc_id)
            to_bucket = dc_available_bucket(dc_id)
            for line in po["lines"]:
                quantity_each = line["quantity_each"]
                plan["released_each"] += quantity_each
                leaf_released += quantity_each
                plan["movements"].append(
                    (
                        po_id,
                        from_bucket,
                        to_bucket,
                        line["sku_id"],
                        quantity_each,
                    )
                )
            for supplier_id, amount in self._po_charges(po).items():
                plan["refunds"].append(
                    (po["store_id"], supplier_id, amount, po_id)
                )
        # BACKORDERED: no stock movement and no credit refund.

        plan["leaf_order"].append(po_id)
        plan["leaf_released"][po_id] = leaf_released
        self._cancel_plan_add_status(plan, po, PO_STATUS_CANCELLED)

    def _plan_parent_root_updates(self, po_id, plan):
        """Propagate cancellation up any parent SPLIT root(s) of ``po_id``."""
        current = po_id
        seen = set()
        while current not in seen:
            seen.add(current)
            parent = None
            for candidate in self._pos.values():
                children = candidate.get("children")
                if not children:
                    continue
                if current in children:
                    parent = candidate
                    break
            if parent is None:
                break
            parent_id = parent["po_id"]
            if parent_id in plan["status_updates"]:
                break
            if parent["status"] not in (
                PO_STATUS_SPLIT,
                PO_STATUS_PARTIALLY_CANCELLED,
            ):
                break
            all_cancelled = True
            for child_id in parent.get("children", []):
                if (
                    self._cancel_plan_status(plan, child_id)
                    != PO_STATUS_CANCELLED
                ):
                    all_cancelled = False
                    break
            new_status = (
                PO_STATUS_CANCELLED
                if all_cancelled
                else PO_STATUS_PARTIALLY_CANCELLED
            )
            self._cancel_plan_add_status(plan, parent, new_status)
            current = parent_id

    def _apply_cancel_plan(self, plan):
        """Apply a validated cancel plan atomically; return refunded credit."""
        for po_id, from_bucket, to_bucket, sku_id, quantity_each in plan[
            "movements"
        ]:
            if quantity_each <= 0:
                continue
            movement_id = self._next_po_movement_id(po_id, sku_id)
            self._append_movement(
                movement_id,
                from_bucket,
                to_bucket,
                sku_id,
                quantity_each,
                cause_id=po_id,
            )

        for lot_id, quantity_each in plan["lot_restores"]:
            lot = self._lots.get(lot_id)
            if lot is None or quantity_each <= 0:
                continue
            restore = quantity_each
            if restore > lot["reserved_each"]:
                restore = lot["reserved_each"]
            lot["reserved_each"] -= restore
            lot["available_each"] += restore

        refunded_total = 0
        for store_id, supplier_id, amount, leaf_po_id in plan["refunds"]:
            actual = self._refund_credit(store_id, supplier_id, amount)
            refunded_total += actual
            leaf_refunded = plan["leaf_refunded"]
            leaf_refunded[leaf_po_id] = leaf_refunded.get(leaf_po_id, 0) + actual

        for po, new_status in plan["status_updates"].values():
            po["status"] = new_status
        return refunded_total

    def _cancel_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        require_non_empty_str(request, "reason")

        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)

        plan = self._new_cancel_plan()
        self._plan_cancel(po, plan)
        self._plan_parent_root_updates(po_id, plan)
        refunded_credit = self._apply_cancel_plan(plan)

        # One PO_CANCELLED event per leaf PO that was actually cancelled.
        for leaf_po_id in plan["leaf_order"]:
            leaf_po = self._pos.get(leaf_po_id)
            if leaf_po is None:
                continue
            self._append_outbox_event(
                "PO_CANCELLED",
                leaf_po_id,
                leaf_po["store_id"],
                leaf_po["dc_id"],
                self._po_single_sku(leaf_po),
                plan["leaf_released"].get(leaf_po_id, 0),
                plan["leaf_refunded"].get(leaf_po_id, 0),
            )

        return {
            "po_id": po_id,
            "status": PO_STATUS_CANCELLED,
            "released_each": plan["released_each"],
            "refunded_credit": refunded_credit,
        }

    # ------------------------------------------------------------------
    # Decrease-only PO amendments
    # ------------------------------------------------------------------
    def _amend_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)
        if po["status"] != PO_STATUS_RESERVED:
            raise DomainError(
                "INVALID_STATE",
                "po %s must be RESERVED to be amended (is %s)"
                % (po_id, po["status"]),
            )
        if "children" in po:
            raise DomainError(
                "INVALID_STATE",
                "split root po %s cannot be amended" % po_id,
            )
        if po.get("lot_allocations"):
            raise DomainError(
                "INVALID_STATE",
                "fefo lot-allocated po %s cannot be amended" % po_id,
            )

        amended_lines = self._parse_po_lines(request)
        amendments = {}
        for line in amended_lines:
            amendments[line["sku_id"]] = line["quantity_each"]

        existing_lines = po["lines"]
        existing_skus = set()
        for line in existing_lines:
            existing_skus.add(line["sku_id"])
        for sku_id in amendments:
            if sku_id not in existing_skus:
                raise DomainError(
                    "INVALID_VALUE",
                    "amendment cannot introduce new sku %s" % sku_id,
                )

        new_quantities = {}
        total_new_each = 0
        released_each = 0
        for line in existing_lines:
            sku_id = line["sku_id"]
            old_each = line["quantity_each"]
            new_each = amendments.get(sku_id, 0)
            if new_each > old_each:
                raise DomainError(
                    "INVALID_VALUE",
                    "amendment cannot increase quantity for sku %s" % sku_id,
                )
            if new_each > 0:
                self._require_order_multiple(sku_id, new_each, "quantity")
            released_each += old_each - new_each
            new_quantities[sku_id] = new_each
            total_new_each += new_each

        if total_new_each <= 0:
            raise DomainError(
                "INVALID_VALUE",
                "amendment must leave at least one sku with quantity > 0",
            )
        if released_each <= 0:
            raise DomainError(
                "INVALID_VALUE",
                "amendment makes no net reduction for po %s" % po_id,
            )

        # All checks passed: apply the mutation atomically.
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)
        for line in existing_lines:
            sku_id = line["sku_id"]
            delta = line["quantity_each"] - new_quantities[sku_id]
            if delta <= 0:
                continue
            movement_id = self._next_po_movement_id(po_id, sku_id)
            self._append_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                delta,
                cause_id=po_id,
            )

        store_id = po["store_id"]
        updated_suppliers = {}
        new_lines = []
        for line in existing_lines:
            sku_id = line["sku_id"]
            new_each = new_quantities[sku_id]
            new_per = (
                self._apportion_line_suppliers(line, new_each)
                if new_each > 0
                else {}
            )
            updated_suppliers[sku_id] = new_per
            if new_each <= 0:
                continue
            new_lines.append(
                {
                    "sku_id": sku_id,
                    "quantity_each": new_each,
                    "suppliers": dict(new_per),
                }
            )

        # The FX rate locked in at order time is reused: the reduced base cost
        # is ``(new_original_cost * locked_fx_rate_ppm) // 1_000_000`` and the
        # exact old-base minus new-base difference is refunded per supplier
        # bucket, so a full reduction leaves a zero residual.
        po["lines"] = new_lines
        refunded_credit = self._recompute_po_charges(po)
        total_cost = po["total_cost"]

        self._append_outbox_event(
            "PO_AMENDED",
            po_id,
            store_id,
            dc_id,
            self._po_single_sku(po),
            released_each,
            refunded_credit,
        )

        return {
            "po_id": po_id,
            "status": PO_STATUS_RESERVED,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
            "total_cost": total_cost,
            "lines": [
                {
                    "sku_id": line["sku_id"],
                    "quantity_each": line["quantity_each"],
                }
                for line in new_lines
            ],
        }

    def _set_store_dc_affinity(self, request):
        store_id = require_non_empty_str(request, "store_id")

        if "dc_priority" not in request:
            raise DomainError("MISSING_FIELD", "missing required field: dc_priority")
        raw_priority = request["dc_priority"]
        if not isinstance(raw_priority, list):
            raise DomainError("INVALID_TYPE", "field 'dc_priority' must be a list")
        if not raw_priority:
            raise DomainError(
                "INVALID_VALUE", "field 'dc_priority' must be a non-empty list"
            )

        priority = []
        seen = set()
        for index, raw_dc in enumerate(raw_priority):
            if type(raw_dc) is not str:
                raise DomainError(
                    "INVALID_TYPE", "dc_priority[%d] must be a string" % index
                )
            dc_id = raw_dc.strip()
            if not dc_id:
                raise DomainError(
                    "INVALID_VALUE",
                    "dc_priority[%d] must be a non-empty string" % index,
                )
            if dc_id in seen:
                raise DomainError(
                    "DUPLICATE_ID", "duplicate dc in dc_priority: %s" % dc_id
                )
            seen.add(dc_id)
            priority.append(dc_id)

        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        for dc_id in priority:
            if dc_id not in self._dcs:
                raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)

        self._dc_affinities[store_id] = priority
        return {"store_id": store_id, "dc_priority": list(priority)}

    # ------------------------------------------------------------------
    # Upstream supplier purchase orders & DC dock receiving
    # ------------------------------------------------------------------
    @staticmethod
    def _copy_supplier_po(spo):
        """Return a defensive copy of a stored supplier PO record."""
        return {
            "spo_id": spo["spo_id"],
            "supplier_id": spo["supplier_id"],
            "dc_id": spo["dc_id"],
            "sku_id": spo["sku_id"],
            "ordered_each": spo["ordered_each"],
            "received_each": spo["received_each"],
            "status": spo["status"],
        }

    def _next_grn_movement_id(self, grn_id, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._grn_movement_counter += 1
            candidate = "GRN:%s:%s:%d" % (grn_id, sku_id, self._grn_movement_counter)
            if candidate not in self._movement_ids:
                return candidate

    def _create_supplier_po(self, request):
        spo_id = require_non_empty_str(request, "spo_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)

        if spo_id in self._supplier_pos:
            raise DomainError(
                "DUPLICATE_ID", "supplier po already exists: %s" % spo_id
            )
        if supplier_id not in self._suppliers:
            raise DomainError("NOT_FOUND", "unknown supplier: %s" % supplier_id)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if sku_id in self._discontinued:
            raise DomainError(
                "INVALID_STATE", "sku %s is discontinued" % sku_id
            )
        pack = self._resolve_pack(sku, supplier_id)

        ordered_each = self._convert_with_pack(pack, quantity, unit)
        moq_each = self._supplier_moq_for(sku_id, supplier_id)
        if ordered_each < moq_each:
            raise DomainError(
                "MOQ_NOT_MET",
                "ordered %d each is below the moq of %d each for sku %s from supplier %s"
                % (ordered_each, moq_each, sku_id, supplier_id),
            )
        units_per_case = pack["units_per_case"]
        if ordered_each % units_per_case != 0:
            raise DomainError(
                "CASE_MULTIPLE_VIOLATION",
                "ordered %d each is not a whole multiple of %d each per case for sku %s from supplier %s"
                % (ordered_each, units_per_case, sku_id, supplier_id),
            )
        spo = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": SPO_STATUS_CREATED,
        }
        self._supplier_pos[spo_id] = spo
        return self._copy_supplier_po(spo)

    def _acknowledge_supplier_po(self, request):
        spo_id = require_non_empty_str(request, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", "unknown supplier po: %s" % spo_id)
        if spo["status"] != SPO_STATUS_CREATED:
            raise DomainError(
                "INVALID_STATE",
                "supplier po %s must be CREATED to be acknowledged (is %s)"
                % (spo_id, spo["status"]),
            )
        spo["status"] = SPO_STATUS_ACKNOWLEDGED
        return self._copy_supplier_po(spo)

    def _receive_supplier_goods(self, request):
        grn_id = require_non_empty_str(request, "grn_id")
        spo_id = require_non_empty_str(request, "spo_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)

        if grn_id in self._grns:
            raise DomainError("DUPLICATE_ID", "grn already exists: %s" % grn_id)
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", "unknown supplier po: %s" % spo_id)
        if spo["status"] not in SPO_RECEIVABLE_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                "supplier po %s must be ACKNOWLEDGED or PARTIALLY_RECEIVED (is %s)"
                % (spo_id, spo["status"]),
            )

        sku = self._skus[spo["sku_id"]]
        pack = self._resolve_pack(sku, spo["supplier_id"])
        quantity_each = self._convert_with_pack(pack, quantity, unit)

        # Over-receipt invariant: reject atomically with no state changes.
        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise DomainError(
                "OVER_RECEIPT",
                "receiving %d each would exceed ordered %d each for supplier po %s"
                % (quantity_each, spo["ordered_each"], spo_id),
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        from_bucket = EXTERNAL_VENDOR
        to_bucket = dc_available_bucket(dc_id)
        movement_id = self._next_grn_movement_id(grn_id, sku_id)
        self._append_movement(
            movement_id,
            from_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=grn_id,
        )

        spo["received_each"] += quantity_each
        if spo["received_each"] == spo["ordered_each"]:
            spo["status"] = SPO_STATUS_RECEIVED
        else:
            spo["status"] = SPO_STATUS_PARTIALLY_RECEIVED

        grn = {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "received_each": quantity_each,
            "total_received_each": spo["received_each"],
            "status": spo["status"],
        }
        self._grns[grn_id] = grn
        self._append_outbox_event(
            "SPO_RECEIVED",
            spo_id,
            None,
            dc_id,
            sku_id,
            quantity_each,
            0,
        )
        return dict(grn)

    # ------------------------------------------------------------------
    # Cross-docking: dock -> outbound staging, never touching AVAILABLE
    # ------------------------------------------------------------------
    def _next_cross_dock_child_id(self, target_po_id):
        """Return the next unused ``{target_po_id}-CD-{n}`` staged child id."""
        n = self._cross_dock_counters.get(target_po_id, 0)
        while True:
            n += 1
            candidate = "%s-CD-%d" % (target_po_id, n)
            if candidate not in self._pos:
                self._cross_dock_counters[target_po_id] = n
                return candidate

    def _receive_cross_dock(self, request):
        grn_id = require_non_empty_str(request, "grn_id")
        spo_id = require_non_empty_str(request, "spo_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)
        target_po_id = require_non_empty_str(request, "target_po_id")

        # Shared GRN uniqueness with receive_supplier_goods.
        if grn_id in self._grns:
            raise DomainError("DUPLICATE_ID", "grn already exists: %s" % grn_id)
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise DomainError("NOT_FOUND", "unknown supplier po: %s" % spo_id)
        if spo["status"] not in SPO_RECEIVABLE_STATUSES:
            raise DomainError(
                "INVALID_STATE",
                "supplier po %s must be ACKNOWLEDGED or PARTIALLY_RECEIVED (is %s)"
                % (spo_id, spo["status"]),
            )

        target_po = self._pos.get(target_po_id)
        if target_po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % target_po_id)
        if target_po["status"] != PO_STATUS_BACKORDERED:
            raise DomainError(
                "INVALID_STATE",
                "po %s must be BACKORDERED to receive a cross-dock (is %s)"
                % (target_po_id, target_po["status"]),
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        if target_po["dc_id"] != dc_id:
            raise DomainError(
                "NOT_FOUND",
                "po %s has no line for dc %s and sku %s"
                % (target_po_id, dc_id, sku_id),
            )
        matching_lines = [
            line for line in target_po["lines"] if line["sku_id"] == sku_id
        ]
        if not matching_lines:
            raise DomainError(
                "NOT_FOUND",
                "po %s has no line for sku %s" % (target_po_id, sku_id),
            )
        if len(matching_lines) != 1:
            raise DomainError(
                "INVALID_VALUE",
                "po %s has multiple lines for sku %s"
                % (target_po_id, sku_id),
            )
        if (dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, dc_id),
            )

        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        pack = self._resolve_pack(sku, spo["supplier_id"])
        quantity_each = self._convert_with_pack(pack, quantity, unit)

        # Over-receipt invariant on the supplier PO.
        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise DomainError(
                "OVER_RECEIPT",
                "receiving %d each would exceed ordered %d each for supplier po %s"
                % (quantity_each, spo["ordered_each"], spo_id),
            )

        target_line = matching_lines[0]
        target_po_line_each = target_line["quantity_each"]
        if quantity_each > target_po_line_each:
            raise DomainError(
                "OVER_RECEIPT",
                "cross-docking %d each exceeds the %d each backordered on po %s"
                % (quantity_each, target_po_line_each, target_po_id),
            )

        store_id = target_po["store_id"]
        store = self._stores.get(store_id)
        if store is None:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        # The credit bucket charged is the supplier of the cross-docked line:
        # the SPO's supplier when the target line was ordered from it,
        # otherwise the target line's own supplier.
        line_suppliers = self._line_supplier_each(target_line)
        if spo["supplier_id"] in line_suppliers:
            supplier_id = spo["supplier_id"]
        elif line_suppliers:
            supplier_id = next(iter(line_suppliers))
        else:
            supplier_id = spo["supplier_id"]
        # The base-currency charge reuses the FX rate locked in by the
        # backordered PO (never the rate in force right now).
        unit_price = self._po_unit_price(target_po, sku_id, supplier_id)
        credit_delta = self._po_base_amount(target_po, sku_id, quantity_each)
        self._require_credit_headroom(store_id, supplier_id, credit_delta)

        # All checks passed: apply the mutation atomically. Two ledger legs,
        # dock then staging; AVAILABLE is never touched.
        inbound_bucket = dc_inbound_dock_bucket(dc_id)
        staging_bucket = dc_outbound_staging_bucket(dc_id)
        movement_id = self._next_grn_movement_id(grn_id, sku_id)
        self._append_movement(
            movement_id,
            EXTERNAL_VENDOR,
            inbound_bucket,
            sku_id,
            quantity_each,
            cause_id=grn_id,
        )
        movement_id = self._next_grn_movement_id(grn_id, sku_id)
        self._append_movement(
            movement_id,
            inbound_bucket,
            staging_bucket,
            sku_id,
            quantity_each,
            cause_id=grn_id,
        )

        spo["received_each"] += quantity_each
        if spo["received_each"] == spo["ordered_each"]:
            spo["status"] = SPO_STATUS_RECEIVED
        else:
            spo["status"] = SPO_STATUS_PARTIALLY_RECEIVED

        self._charge_credit(store_id, [(supplier_id, credit_delta)])

        remaining = target_po_line_each - quantity_each
        if remaining == 0:
            # Full cross-dock: the target PO itself becomes the staged PO.
            target_po["status"] = PO_STATUS_STAGED
            target_po["staged_po_id"] = target_po_id
            target_po["remaining_backorder_each"] = 0
            if target_po.get("credit_charges") is None:
                target_po["credit_charges"] = {}
            self._record_po_charge(target_po, supplier_id, credit_delta)
            price_map = dict(target_po.get("price_map") or {})
            price_map[(sku_id, supplier_id)] = unit_price
            target_po["price_map"] = price_map
            (
                _base_breakdown,
                original_total,
                base_total,
            ) = self._apply_fx(
                self._po_original_breakdown(target_po),
                target_po.get("fx_rate_ppm", PPM_SCALE),
            )
            target_po["original_total_cost"] = original_total
            target_po["base_total_cost"] = base_total
            target_po["total_cost"] = base_total
            staged_po_id = target_po_id
            remaining_backorder_each = 0
        else:
            # Partial cross-dock: carve a staged child PO off the backorder.
            child_id = self._next_cross_dock_child_id(target_po_id)
            child = {
                "po_id": child_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_STAGED,
                "total_cost": credit_delta,
                "lines": [
                    {
                        "sku_id": sku_id,
                        "quantity_each": quantity_each,
                        "suppliers": {supplier_id: quantity_each},
                    }
                ],
                "unit_price": unit_price,
                "credit_charges": {},
            }
            child.update(
                self._pricing_fields(
                    target_po.get("currency", BASE_CURRENCY),
                    target_po.get("fx_rate_ppm", PPM_SCALE),
                    quantity_each * unit_price,
                    credit_delta,
                    {(sku_id, supplier_id): unit_price},
                )
            )
            self._record_po_charge(child, supplier_id, credit_delta)
            self._pos[child_id] = child
            target_line["suppliers"] = self._remove_line_suppliers(
                target_line, supplier_id, quantity_each
            )
            target_line["quantity_each"] = remaining
            target_po["status"] = PO_STATUS_BACKORDERED
            (
                _base_breakdown,
                original_total,
                base_total,
            ) = self._apply_fx(
                self._po_original_breakdown(target_po),
                target_po.get("fx_rate_ppm", PPM_SCALE),
            )
            target_po["total_cost"] = base_total if remaining > 0 else 0
            target_po["base_total_cost"] = base_total if remaining > 0 else 0
            target_po["original_total_cost"] = (
                original_total if remaining > 0 else 0
            )
            target_po["staged_po_id"] = child_id
            target_po["remaining_backorder_each"] = remaining
            staged_po_id = child_id
            remaining_backorder_each = remaining

        grn = {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "received_each": quantity_each,
            "total_received_each": spo["received_each"],
            "status": spo["status"],
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "cross_dock": True,
        }
        self._grns[grn_id] = grn

        self._append_outbox_event(
            "PO_STAGED",
            staged_po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            credit_delta,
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
    # Idempotency helpers (dispatch / store receipt ingestion)
    # ------------------------------------------------------------------
    @staticmethod
    def _idempotency_replay(seen, event_id, idempotency_key, po_id, shipment_id):
        """Return the cached response for an exact replay, else ``None``.

        A previously seen ``event_id`` or ``idempotency_key`` may only be
        replayed together with the exact same partner key and the exact same
        payload (``po_id`` and ``shipment_id``). Any other reuse is a
        conflicting replay and raises IDEMPOTENCY_CONFLICT.
        """
        by_event = seen.get(event_id)
        by_key = seen.get(idempotency_key)
        if by_event is None and by_key is None:
            return None
        if by_event is None or by_key is None:
            raise DomainError(
                "IDEMPOTENCY_CONFLICT",
                "event_id/idempotency_key is already known from an earlier "
                "event but was paired with a new key",
            )
        if by_event is not by_key:
            raise DomainError(
                "IDEMPOTENCY_CONFLICT",
                "event_id and idempotency_key belong to different earlier "
                "events",
            )
        record = by_event
        if (
            record["event_id"] != event_id
            or record["idempotency_key"] != idempotency_key
            or record["po_id"] != po_id
            or record["shipment_id"] != shipment_id
        ):
            raise DomainError(
                "IDEMPOTENCY_CONFLICT",
                "event_id %s was already processed with a different payload"
                % event_id,
            )
        return dict(record["response"])

    @staticmethod
    def _remember_idempotency(
        seen, event_id, idempotency_key, po_id, shipment_id, response
    ):
        """Record a succeeded event so exact replays stay idempotent."""
        record = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "response": dict(response),
        }
        seen[event_id] = record
        seen[idempotency_key] = record

    # ------------------------------------------------------------------
    # WMS dispatch event ingestion (idempotent)
    # ------------------------------------------------------------------
    def _next_dispatch_movement_id(self, event_id, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._dispatch_movement_counter += 1
            candidate = "DISPATCH:%s:%s:%d" % (
                event_id,
                sku_id,
                self._dispatch_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _ingest_wms_dispatch(self, request):
        event_id = require_non_empty_str(request, "event_id")
        idempotency_key = require_non_empty_str(request, "idempotency_key")
        po_id = require_non_empty_str(request, "po_id")
        shipment_id = require_non_empty_str(request, "shipment_id")

        # Idempotency invariant: a previously succeeded event is replayed
        # verbatim with no additional ledger or state effects, while a
        # conflicting replay is rejected before any mutation happens.
        cached = self._idempotency_replay(
            self._dispatch_seen, event_id, idempotency_key, po_id, shipment_id
        )
        if cached is not None:
            return cached

        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)
        if po["status"] == PO_STATUS_RECEIPT_PENDING_DISPATCH:
            return self._dispatch_pending_receipt_po(
                po, event_id, idempotency_key, shipment_id
            )
        if po["status"] == PO_STATUS_EXPIRED:
            raise DomainError(
                "INVALID_STATE",
                "po %s is EXPIRED and can no longer be dispatched" % po_id,
            )
        if po["status"] not in (PO_STATUS_RESERVED, PO_STATUS_STAGED):
            raise DomainError(
                "INVALID_STATE",
                "po %s must be RESERVED or STAGED to be dispatched (is %s)"
                % (po_id, po["status"]),
            )

        dc_id = po["dc_id"]
        if po["status"] == PO_STATUS_STAGED:
            from_bucket = dc_outbound_staging_bucket(dc_id)
        else:
            from_bucket = dc_reserved_bucket(dc_id)

        total_dispatched_each = 0
        for line in po["lines"]:
            total_dispatched_each += line["quantity_each"]

        # All checks passed: apply the mutation atomically.
        for line in po["lines"]:
            movement_id = self._next_dispatch_movement_id(event_id, line["sku_id"])
            self._append_movement(
                movement_id,
                from_bucket,
                IN_TRANSIT,
                line["sku_id"],
                line["quantity_each"],
                cause_id=po_id,
            )
        self._lot_dispatch_to_transit(po)
        po["status"] = PO_STATUS_DISPATCHED
        po["shipment_id"] = shipment_id

        response = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": PO_STATUS_DISPATCHED,
            "total_dispatched_each": total_dispatched_each,
        }
        self._append_outbox_event(
            "PO_DISPATCHED",
            po_id,
            po["store_id"],
            dc_id,
            self._po_single_sku(po),
            total_dispatched_each,
            po.get("total_cost", 0),
        )
        self._remember_idempotency(
            self._dispatch_seen,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
            response,
        )
        return dict(response)

    def _dispatch_pending_receipt_po(self, po, event_id, idempotency_key, shipment_id):
        """Complete a dispatch for a PO whose receipt already arrived early.

        Both ledger legs (reserved -> in-transit, and in-transit -> store
        on-hand) are applied atomically here so the PO lands in DELIVERED
        exactly as it would have in the normal dispatch-then-receipt order.
        """
        po_id = po["po_id"]
        pending_shipment_id = po.get("pending_shipment_id")
        if shipment_id != pending_shipment_id:
            raise DomainError(
                "SHIPMENT_MISMATCH",
                "shipment %s does not match pending receipt shipment %s for po %s"
                % (shipment_id, pending_shipment_id, po_id),
            )

        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        store_bucket = store_on_hand_bucket(po["store_id"])

        total_dispatched_each = 0
        for line in po["lines"]:
            total_dispatched_each += line["quantity_each"]

        # All checks passed: apply both ledger legs atomically.
        for line in po["lines"]:
            movement_id = self._next_dispatch_movement_id(
                event_id, line["sku_id"]
            )
            self._append_movement(
                movement_id,
                reserved_bucket,
                IN_TRANSIT,
                line["sku_id"],
                line["quantity_each"],
                cause_id=po_id,
            )
        for line in po["lines"]:
            movement_id = self._next_dispatch_movement_id(
                event_id, line["sku_id"]
            )
            self._append_movement(
                movement_id,
                IN_TRANSIT,
                store_bucket,
                line["sku_id"],
                line["quantity_each"],
                cause_id=po_id,
            )
        self._lot_dispatch_to_transit(po)
        self._lot_transit_to_store(po, po["store_id"])
        po["status"] = PO_STATUS_DELIVERED
        po["shipment_id"] = shipment_id
        po.pop("pending_shipment_id", None)

        response = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": PO_STATUS_DELIVERED,
            "total_dispatched_each": total_dispatched_each,
        }
        self._append_outbox_event(
            "PO_DISPATCHED",
            po_id,
            po["store_id"],
            dc_id,
            self._po_single_sku(po),
            total_dispatched_each,
            po.get("total_cost", 0),
        )
        self._remember_idempotency(
            self._dispatch_seen,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
            response,
        )
        return dict(response)

    # ------------------------------------------------------------------
    # Store receipt ingestion (idempotent, order-independent)
    # ------------------------------------------------------------------
    def _next_receipt_movement_id(self, event_id, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._receipt_movement_counter += 1
            candidate = "RECEIPT:%s:%s:%d" % (
                event_id,
                sku_id,
                self._receipt_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _ingest_store_receipt(self, request):
        event_id = require_non_empty_str(request, "event_id")
        idempotency_key = require_non_empty_str(request, "idempotency_key")
        po_id = require_non_empty_str(request, "po_id")
        shipment_id = require_non_empty_str(request, "shipment_id")

        # Idempotency invariant: a previously succeeded receipt event is
        # replayed verbatim with no additional ledger or state effects, while
        # a conflicting replay is rejected before any mutation happens.
        cached = self._idempotency_replay(
            self._receipt_seen, event_id, idempotency_key, po_id, shipment_id
        )
        if cached is not None:
            return cached

        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)

        store_id = po["store_id"]
        total_received_each = 0
        for line in po["lines"]:
            total_received_each += line["quantity_each"]

        if po["status"] == PO_STATUS_DISPATCHED:
            dispatched_shipment_id = po.get("shipment_id")
            if shipment_id != dispatched_shipment_id:
                raise DomainError(
                    "SHIPMENT_MISMATCH",
                    "shipment %s does not match dispatched shipment %s for po %s"
                    % (shipment_id, dispatched_shipment_id, po_id),
                )
            store_bucket = store_on_hand_bucket(store_id)
            # All checks passed: apply the mutation atomically.
            for line in po["lines"]:
                movement_id = self._next_receipt_movement_id(
                    event_id, line["sku_id"]
                )
                self._append_movement(
                    movement_id,
                    IN_TRANSIT,
                    store_bucket,
                    line["sku_id"],
                    line["quantity_each"],
                    cause_id=po_id,
                )
            self._lot_transit_to_store(po, store_id)
            po["status"] = PO_STATUS_DELIVERED
            self._append_outbox_event(
                "GOODS_RECEIVED",
                po_id,
                store_id,
                po["dc_id"],
                self._po_single_sku(po),
                total_received_each,
                po.get("total_cost", 0),
            )
            response = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": PO_STATUS_DELIVERED,
                "total_received_each": total_received_each,
                "anomaly": None,
            }
        elif po["status"] == PO_STATUS_RESERVED:
            # Out-of-order: the dispatch has not been ingested yet. Defer the
            # ledger legs so IN_TRANSIT never goes negative.
            po["pending_shipment_id"] = shipment_id
            po["status"] = PO_STATUS_RECEIPT_PENDING_DISPATCH
            response = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": PO_STATUS_RECEIPT_PENDING_DISPATCH,
                "total_received_each": total_received_each,
                "anomaly": ANOMALY_OUT_OF_ORDER_RECEIPT,
            }
        else:
            raise DomainError(
                "INVALID_STATE",
                "po %s must be DISPATCHED or RESERVED to receive a store receipt (is %s)"
                % (po_id, po["status"]),
            )

        self._remember_idempotency(
            self._receipt_seen,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
            response,
        )
        return dict(response)

    # ------------------------------------------------------------------
    # Ledger reconciliation & drift handling
    # ------------------------------------------------------------------
    def _inject_balance_drift(self, request):
        bucket = require_non_empty_str(request, "bucket")
        sku_id = require_non_empty_str(request, "sku_id")
        delta_each = require_strict_int(request, "delta_each")
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if delta_each == 0:
            raise DomainError(
                "INVALID_VALUE", "field 'delta_each' must be non-zero"
            )
        # Only the materialized projection is touched: no ledger movement.
        self._adjust_materialized(bucket, sku_id, delta_each)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": self._materialized_for(bucket, sku_id),
        }

    def _reconcile_sku(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        available_materialized = self._materialized_for(available_bucket, sku_id)
        available_replayed = self._balance_for(available_bucket, sku_id)
        reserved_materialized = self._materialized_for(reserved_bucket, sku_id)
        reserved_replayed = self._balance_for(reserved_bucket, sku_id)

        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        if drift_detected:
            self._frozen.add((dc_id, sku_id))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": (dc_id, sku_id) in self._frozen,
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def _rebuild_projection(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        available_each = self._balance_for(available_bucket, sku_id)
        reserved_each = self._balance_for(reserved_bucket, sku_id)

        self._materialized[(available_bucket, sku_id)] = available_each
        self._materialized[(reserved_bucket, sku_id)] = reserved_each
        self._frozen.discard((dc_id, sku_id))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }

    # ------------------------------------------------------------------
    # Inter-DC stock transfers
    # ------------------------------------------------------------------
    @staticmethod
    def _copy_transfer(transfer):
        """Return a defensive copy of a stored transfer record."""
        return {
            "transfer_id": transfer["transfer_id"],
            "from_dc_id": transfer["from_dc_id"],
            "to_dc_id": transfer["to_dc_id"],
            "sku_id": transfer["sku_id"],
            "quantity_each": transfer["quantity_each"],
            "status": transfer["status"],
        }

    def _next_transfer_movement_id(self, transfer_id, phase, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._transfer_movement_counter += 1
            candidate = "TRANSFER:%s:%s:%s:%d" % (
                transfer_id,
                phase,
                sku_id,
                self._transfer_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _initiate_dc_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        from_dc_id = require_non_empty_str(request, "from_dc_id")
        to_dc_id = require_non_empty_str(request, "to_dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)

        if transfer_id in self._transfers:
            raise DomainError(
                "DUPLICATE_ID", "transfer already exists: %s" % transfer_id
            )
        if from_dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % from_dc_id)
        if to_dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % to_dc_id)
        if from_dc_id == to_dc_id:
            raise DomainError(
                "INVALID_VALUE",
                "from_dc_id and to_dc_id must be distinct: %s" % from_dc_id,
            )
        from_dc = self._dcs[from_dc_id]
        to_dc = self._dcs[to_dc_id]
        if from_dc["region"] != to_dc["region"]:
            raise DomainError(
                "REGION_MISMATCH",
                "inter-dc transfers must stay within a region "
                "(%s is %s, %s is %s); use initiate_region_transfer"
                % (
                    from_dc_id,
                    from_dc["region"],
                    to_dc_id,
                    to_dc["region"],
                ),
            )
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if (from_dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, from_dc_id),
            )
        if (to_dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, to_dc_id),
            )

        quantity_each = self._to_each(sku, quantity, unit)
        from_bucket = dc_available_bucket(from_dc_id)
        available = self._balance_for(from_bucket, sku_id)
        if available < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s" % (from_bucket, sku_id),
            )

        movement_id = self._next_transfer_movement_id(
            transfer_id, "OUT", sku_id
        )
        self._append_movement(
            movement_id,
            from_bucket,
            IN_TRANSIT_INTER_DC,
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": TRANSFER_STATUS_IN_TRANSIT,
        }
        self._transfers[transfer_id] = transfer
        return self._copy_transfer(transfer)

    def _complete_dc_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(
                "NOT_FOUND", "unknown transfer: %s" % transfer_id
            )
        if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                "INVALID_STATE",
                "transfer %s must be IN_TRANSIT to be completed (is %s)"
                % (transfer_id, transfer["status"]),
            )
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if (to_dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, to_dc_id),
            )

        quantity_each = transfer["quantity_each"]
        in_transit = self._balance_for(IN_TRANSIT_INTER_DC, sku_id)
        if in_transit < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (IN_TRANSIT_INTER_DC, sku_id),
            )

        movement_id = self._next_transfer_movement_id(
            transfer_id, "IN", sku_id
        )
        self._append_movement(
            movement_id,
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(to_dc_id),
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )
        transfer["status"] = TRANSFER_STATUS_COMPLETED
        return self._copy_transfer(transfer)

    def _get_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(
                "NOT_FOUND", "unknown transfer: %s" % transfer_id
            )
        return self._copy_transfer(transfer)

    # ------------------------------------------------------------------
    # Store region assignment & inter-region transfers
    # ------------------------------------------------------------------
    def _set_store_region(self, request):
        store_id = require_non_empty_str(request, "store_id")
        region = require_non_empty_str(request, "region")
        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        self._store_regions[store_id] = region
        return {"store_id": store_id, "region": region}

    @staticmethod
    def _copy_region_transfer(transfer):
        """Return a defensive copy of a stored inter-region transfer."""
        return {
            "transfer_id": transfer["transfer_id"],
            "from_dc_id": transfer["from_dc_id"],
            "to_dc_id": transfer["to_dc_id"],
            "from_region": transfer["from_region"],
            "to_region": transfer["to_region"],
            "sku_id": transfer["sku_id"],
            "quantity_each": transfer["quantity_each"],
            "status": transfer["status"],
        }

    def _next_region_transfer_movement_id(self, transfer_id, phase, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._region_transfer_movement_counter += 1
            candidate = "REGION_TRANSFER:%s:%s:%s:%d" % (
                transfer_id,
                phase,
                sku_id,
                self._region_transfer_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _initiate_region_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        from_dc_id = require_non_empty_str(request, "from_dc_id")
        to_dc_id = require_non_empty_str(request, "to_dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)

        if (
            transfer_id in self._region_transfers
            or transfer_id in self._transfers
        ):
            raise DomainError(
                "DUPLICATE_ID", "transfer already exists: %s" % transfer_id
            )
        if from_dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % from_dc_id)
        if to_dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % to_dc_id)
        from_dc = self._dcs[from_dc_id]
        to_dc = self._dcs[to_dc_id]
        if from_dc["region"] == to_dc["region"]:
            raise DomainError(
                "SAME_REGION",
                "inter-region transfers require distinct regions "
                "(%s and %s are both %s)"
                % (from_dc_id, to_dc_id, from_dc["region"]),
            )
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if (from_dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, from_dc_id),
            )
        if (to_dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, to_dc_id),
            )

        quantity_each = self._to_each(sku, quantity, unit)
        from_bucket = dc_available_bucket(from_dc_id)
        available = self._balance_for(from_bucket, sku_id)
        if available < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (from_bucket, sku_id),
            )

        transit_bucket = region_transit_bucket(from_dc_id, to_dc_id)
        movement_id = self._next_region_transfer_movement_id(
            transfer_id, "OUT", sku_id
        )
        self._append_movement(
            movement_id,
            from_bucket,
            transit_bucket,
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "from_region": from_dc["region"],
            "to_region": to_dc["region"],
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": TRANSFER_STATUS_IN_TRANSIT,
        }
        self._region_transfers[transfer_id] = transfer
        return self._copy_region_transfer(transfer)

    def _complete_region_transfer(self, request):
        transfer_id = require_non_empty_str(request, "transfer_id")
        transfer = self._region_transfers.get(transfer_id)
        if transfer is None:
            raise DomainError(
                "NOT_FOUND", "unknown region transfer: %s" % transfer_id
            )
        if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
            raise DomainError(
                "INVALID_STATE",
                "region transfer %s must be IN_TRANSIT to be completed "
                "(is %s)" % (transfer_id, transfer["status"]),
            )
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if (to_dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, to_dc_id),
            )

        quantity_each = transfer["quantity_each"]
        transit_bucket = region_transit_bucket(
            transfer["from_dc_id"], to_dc_id
        )
        in_transit = self._balance_for(transit_bucket, sku_id)
        if in_transit < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (transit_bucket, sku_id),
            )

        movement_id = self._next_region_transfer_movement_id(
            transfer_id, "IN", sku_id
        )
        self._append_movement(
            movement_id,
            transit_bucket,
            dc_available_bucket(to_dc_id),
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )
        transfer["status"] = TRANSFER_STATUS_COMPLETED
        return self._copy_region_transfer(transfer)

    def _get_region_summary(self, request):
        region = require_non_empty_str(request, "region")
        sku_id = require_non_empty_str(request, "sku_id")
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        dc_available_each = 0
        dc_reserved_each = 0
        for dc_id, dc in self._dcs.items():
            if dc["region"] != region:
                continue
            dc_available_each += self._balance_for(
                dc_available_bucket(dc_id), sku_id
            )
            dc_reserved_each += self._balance_for(
                dc_reserved_bucket(dc_id), sku_id
            )

        in_transit_outbound_each = 0
        in_transit_inbound_each = 0
        for transfer in self._region_transfers.values():
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if transfer["from_region"] == region:
                in_transit_outbound_each += transfer["quantity_each"]
            if transfer["to_region"] == region:
                in_transit_inbound_each += transfer["quantity_each"]

        return {
            "region": region,
            "sku_id": sku_id,
            "dc_available_each": dc_available_each,
            "dc_reserved_each": dc_reserved_each,
            "in_transit_outbound_each": in_transit_outbound_each,
            "in_transit_inbound_each": in_transit_inbound_each,
        }

    # ------------------------------------------------------------------
    # Priority fair-share allocation
    # ------------------------------------------------------------------
    def _next_allocation_movement_id(self, allocation_id, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._allocation_movement_counter += 1
            candidate = "ALLOC:%s:%s:%d" % (
                allocation_id,
                sku_id,
                self._allocation_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _parse_allocation_requests(self, request):
        """Validate ``requests`` and return them in input order.

        Each returned entry carries ``store_id``, ``quantity``, ``unit``,
        ``tier`` and ``weight``. Store registration and uniqueness are both
        enforced here.
        """
        if "requests" not in request:
            raise DomainError(
                "MISSING_FIELD", "missing required field: requests"
            )
        raw_requests = request["requests"]
        if not isinstance(raw_requests, list):
            raise DomainError("INVALID_TYPE", "field 'requests' must be a list")
        if not raw_requests:
            raise DomainError(
                "INVALID_VALUE", "field 'requests' must be a non-empty list"
            )

        parsed = []
        seen_stores = set()
        for index, raw in enumerate(raw_requests):
            if not isinstance(raw, dict):
                raise DomainError(
                    "INVALID_TYPE", "requests[%d] must be a dict" % index
                )
            store_id = require_non_empty_str(raw, "store_id")
            quantity = require_strict_int(raw, "quantity", exclusive_minimum=0)
            unit = require_enum(raw, "unit", UOMS)
            if store_id in seen_stores:
                raise DomainError(
                    "DUPLICATE_ID",
                    "duplicate store in requests: %s" % store_id,
                )
            seen_stores.add(store_id)
            store = self._stores.get(store_id)
            if store is None:
                raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
            tier = store["tier"]
            parsed.append(
                {
                    "store_id": store_id,
                    "quantity": quantity,
                    "unit": unit,
                    "tier": tier,
                    "weight": TIER_WEIGHTS[tier],
                }
            )
        return parsed

    @staticmethod
    def _fair_share_allocate(entries, available):
        """Ration ``available`` Each across ``entries`` (input order).

        Returns a list of granted Each quantities, one per entry. Whole Each
        units only; proportional shares are floored with the leftover pool
        handed out one unit at a time by ``(-weight, store_id)``.
        """
        allocated = [0] * len(entries)
        total_requested = 0
        for entry in entries:
            total_requested += entry["requested_each"]

        if total_requested <= available:
            for index, entry in enumerate(entries):
                allocated[index] = entry["requested_each"]
            return allocated

        weights = [entry["weight"] for entry in entries]
        remaining_need = [entry["requested_each"] for entry in entries]
        pool = available if available > 0 else 0

        # Proportional rounds: every round recomputes floored weighted shares
        # from the pool that remains, until a round grants nothing at all.
        while pool > 0:
            active = [
                index
                for index in range(len(entries))
                if remaining_need[index] > 0
            ]
            if not active:
                break
            active_weight_sum = 0
            for index in active:
                active_weight_sum += weights[index]
            if active_weight_sum <= 0:
                break
            round_pool = pool
            grants = []
            for index in active:
                share = (round_pool * weights[index]) // active_weight_sum
                grant = share
                if grant > remaining_need[index]:
                    grant = remaining_need[index]
                if grant > 0:
                    grants.append((index, grant))
            if not grants:
                break
            for index, grant in grants:
                allocated[index] += grant
                remaining_need[index] -= grant
                pool -= grant

        # Leftover single Each units, one at a time, by (-weight, store_id).
        if pool > 0:
            order = [
                index
                for index in range(len(entries))
                if remaining_need[index] > 0
            ]
            order.sort(
                key=lambda index: (-weights[index], entries[index]["store_id"])
            )
            while pool > 0 and order:
                for index in list(order):
                    if pool <= 0:
                        break
                    allocated[index] += 1
                    remaining_need[index] -= 1
                    pool -= 1
                    if remaining_need[index] <= 0:
                        order.remove(index)

        return allocated

    def _allocate_fair_share(self, request):
        allocation_id = require_non_empty_str(request, "allocation_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        # Optional fair-share weighting policy (defaults to tier weighting).
        raw_policy = request.get("policy")
        if raw_policy is None:
            fair_share_policy = DEFAULT_FAIR_SHARE_POLICY
        else:
            fair_share_policy = require_enum(
                request, "policy", FAIR_SHARE_POLICIES
            )
        # Consumption-weighted rationing is date-relative: resolve the
        # business date up front so a missing date rejects before any mutation.
        consumption_as_of_date = None
        if fair_share_policy == FAIR_SHARE_PROPORTIONAL_TO_CONSUMPTION:
            consumption_as_of_date = self._resolve_as_of_date(request)
        expires_at = self._parse_ttl_days(request)
        allow_cross_region = self._parse_allow_cross_region(request)

        if allocation_id in self._allocations:
            raise DomainError(
                "DUPLICATE_ID", "allocation already exists: %s" % allocation_id
            )
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if (dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, dc_id),
            )

        parsed = self._parse_allocation_requests(request)

        if not allow_cross_region:
            dc_region = self._dcs[dc_id]["region"]
            for item in parsed:
                store_region = self._store_regions.get(item["store_id"])
                if store_region is not None and store_region != dc_region:
                    raise DomainError(
                        "REGION_MISMATCH",
                        "store %s (region %s) may not be allocated from dc %s "
                        "(region %s) without allow_cross_region"
                        % (
                            item["store_id"],
                            store_region,
                            dc_id,
                            dc_region,
                        ),
                    )

        entries = []
        for item in parsed:
            entries.append(
                {
                    "store_id": item["store_id"],
                    "tier": item["tier"],
                    "weight": item["weight"],
                    "requested_each": self._to_each(
                        sku, item["quantity"], item["unit"]
                    ),
                }
            )

        # Consumption-weighted policies replace the tier weight with each
        # store's trailing-7-day consumption (floored at 1) for this SKU.
        if fair_share_policy == FAIR_SHARE_PROPORTIONAL_TO_CONSUMPTION:
            for entry in entries:
                consumed = self._trailing_consumption_each(
                    entry["store_id"], sku_id, consumption_as_of_date
                )
                entry["weight"] = consumed if consumed > 1 else 1

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available = self._balance_for(available_bucket, sku_id)

        mult = self._order_multiple_for(sku_id)
        for entry in entries:
            if entry["requested_each"] % mult != 0:
                raise DomainError(
                    "ORDER_MULTIPLE_VIOLATION",
                    "requested %d each for store %s is not a multiple of %d"
                    % (entry["requested_each"], entry["store_id"], mult),
                )

        # Ration whole order multiples: the pool and every request are
        # expressed in units of ``mult`` (any remainder stays AVAILABLE).
        pool_units = (available if available > 0 else 0) // mult
        unit_entries = [
            {
                "store_id": entry["store_id"],
                "tier": entry["tier"],
                "weight": entry["weight"],
                "requested_each": entry["requested_each"] // mult,
            }
            for entry in entries
        ]
        allocated_units = self._fair_share_allocate(unit_entries, pool_units)
        allocated = [units * mult for units in allocated_units]

        allocations = []
        total_allocated_each = 0
        for index, entry in enumerate(entries):
            amount = allocated[index]
            total_allocated_each += amount
            allocations.append(
                {
                    "store_id": entry["store_id"],
                    "tier": entry["tier"],
                    "requested_each": entry["requested_each"],
                    "allocated_each": amount,
                }
            )

        # All checks passed: move the granted Each into the reserved bucket,
        # one movement per store that was actually granted stock.
        for allocation in allocations:
            amount = allocation["allocated_each"]
            if amount <= 0:
                continue
            movement_id = self._next_allocation_movement_id(
                allocation_id, sku_id
            )
            self._append_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                amount,
                cause_id=allocation_id,
            )

        result = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated_each,
            "allocations": allocations,
        }
        record = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated_each,
            "allocations": [dict(item) for item in allocations],
            "status": ALLOCATION_STATUS_ACTIVE,
        }
        if expires_at is not None:
            record["expires_at"] = expires_at
            result["expires_at"] = expires_at
        self._allocations[allocation_id] = record
        return result

    def _release_allocation(self, request):
        allocation_id = require_non_empty_str(request, "allocation_id")
        allocation = self._allocations.get(allocation_id)
        if allocation is None:
            raise DomainError(
                "NOT_FOUND", "unknown allocation: %s" % allocation_id
            )
        current_status = allocation.get("status", ALLOCATION_STATUS_ACTIVE)
        if current_status != ALLOCATION_STATUS_ACTIVE:
            raise DomainError(
                "INVALID_STATE",
                "allocation %s is not active (is %s)"
                % (allocation_id, current_status),
            )

        dc_id = allocation["dc_id"]
        sku_id = allocation["sku_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        granted = []
        released_each = 0
        for entry in allocation.get("allocations", []):
            amount = entry.get("allocated_each", 0)
            if amount <= 0:
                continue
            granted.append(amount)
            released_each += amount

        # All checks passed: apply the mutation atomically.
        for amount in granted:
            movement_id = self._next_allocation_movement_id(
                allocation_id, sku_id
            )
            self._append_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                amount,
                cause_id=allocation_id,
            )
        allocation["status"] = ALLOCATION_STATUS_RELEASED

        return {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "released_each": released_each,
            "status": ALLOCATION_STATUS_RELEASED,
        }

    # ------------------------------------------------------------------
    # Lot-level expiry tracking & FEFO reservation
    # ------------------------------------------------------------------
    def _next_lot_movement_id(self, tag, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._lot_movement_counter += 1
            candidate = "LOT:%s:%s:%d" % (
                tag,
                sku_id,
                self._lot_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    @staticmethod
    def _copy_lot(lot):
        """Return a defensive copy of a stored lot record."""
        return {
            "lot_id": lot["lot_id"],
            "dc_id": lot["dc_id"],
            "sku_id": lot["sku_id"],
            "expiry_date": lot["expiry_date"],
            "status": lot["status"],
            "available_each": lot["available_each"],
            "reserved_each": lot["reserved_each"],
            "in_transit_each": lot["in_transit_each"],
            "store_on_hand_each": lot["store_on_hand_each"],
            "quarantined_each": lot["quarantined_each"],
            "expired_each": lot["expired_each"],
            "in_transit_flagged_each": lot["in_transit_flagged_each"],
            "store_each": dict(lot["store_each"]),
            "in_transit_by_store": dict(lot["in_transit_by_store"]),
        }

    @staticmethod
    def _lot_bump(mapping, key, delta):
        """Add ``delta`` to ``mapping[key]``, dropping non-positive entries."""
        new_value = mapping.get(key, 0) + delta
        if new_value > 0:
            mapping[key] = new_value
        else:
            mapping.pop(key, None)
        return new_value

    def _lots_at(self, dc_id, sku_id):
        """Return every lot tracked at ``(dc_id, sku_id)``."""
        return [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
        ]

    def _lot_dispatch_to_transit(self, po):
        """Move a PO's lot-allocated quantity from RESERVED to IN_TRANSIT."""
        for lot_allocation in po.get("lot_allocations", []):
            lot = self._lots.get(lot_allocation["lot_id"])
            if lot is None:
                continue
            quantity_each = lot_allocation.get("quantity_each", 0)
            if quantity_each <= 0:
                continue
            take = quantity_each
            if take > lot["reserved_each"]:
                take = lot["reserved_each"]
            if take <= 0:
                continue
            lot["reserved_each"] -= take
            lot["in_transit_each"] += take
            self._lot_bump(lot["in_transit_by_store"], po["store_id"], take)

    def _lot_transit_to_store(self, po, store_id):
        """Move a PO's lot-allocated quantity from IN_TRANSIT to store on-hand."""
        for lot_allocation in po.get("lot_allocations", []):
            lot = self._lots.get(lot_allocation["lot_id"])
            if lot is None:
                continue
            quantity_each = lot_allocation.get("quantity_each", 0)
            if quantity_each <= 0:
                continue
            take = quantity_each
            if take > lot["in_transit_each"]:
                take = lot["in_transit_each"]
            if take <= 0:
                continue
            lot["in_transit_each"] -= take
            self._lot_bump(lot["in_transit_by_store"], store_id, -take)
            lot["store_on_hand_each"] += take
            self._lot_bump(lot["store_each"], store_id, take)

    def _receive_lot(self, request):
        lot_id = require_non_empty_str(request, "lot_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)
        expiry_date = require_iso_date(request, "expiry_date")

        if lot_id in self._lots:
            raise DomainError("DUPLICATE_ID", "lot already exists: %s" % lot_id)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if (dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, dc_id),
            )

        pack = self._resolve_pack(sku, request.get("supplier_id"))
        quantity_each = self._convert_with_pack(pack, quantity, unit)

        # All checks passed: apply the mutation atomically.
        from_bucket = EXTERNAL_VENDOR
        to_bucket = dc_available_bucket(dc_id)
        movement_id = self._next_lot_movement_id(lot_id, sku_id)
        self._append_movement(
            movement_id,
            from_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=lot_id,
        )

        lot = {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "status": LOT_STATUS_ACTIVE,
            "available_each": quantity_each,
            "reserved_each": 0,
            "in_transit_each": 0,
            "store_on_hand_each": 0,
            "quarantined_each": 0,
            "expired_each": 0,
            "in_transit_flagged_each": 0,
            "store_each": {},
            "in_transit_by_store": {},
        }
        self._lots[lot_id] = lot
        return {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": quantity_each,
            "reserved_each": 0,
            "expired_each": 0,
        }

    def _resolve_fefo_unit_price(self, store_id, sku_id, supplier_id, unit_price):
        """Return ``(unit_price, fx_rate_ppm)`` for a FEFO reservation.

        An explicit ``unit_price`` is quoted in the system base currency and
        therefore locks the identity FX rate. When it is omitted, the price
        list entry for ``(sku_id, supplier_id)`` in the store's transacting
        currency supplies the unit price, converted into the base currency at
        the effective rate. A missing price list entry rejects the order with
        the same error a missing ``unit_price`` field used to raise.
        """
        if unit_price is not None:
            return unit_price, PPM_SCALE
        currency = self._store_currency(store_id)
        price = self._price_list_price(sku_id, supplier_id, currency)
        if price is None:
            raise DomainError(
                "MISSING_FIELD", "missing required field: unit_price"
            )
        return price, self._require_fx_rate(currency)

    def _reserve_fefo_po(self, request):
        po_id = require_non_empty_str(request, "po_id")
        store_id = require_non_empty_str(request, "store_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)
        # ``unit_price`` is optional here: when omitted it is resolved from the
        # store's registered price list (see ``_resolve_fefo_unit_price``).
        unit_price = self._parse_optional_unit_price(request)
        as_of_date = self._resolve_as_of_date(request)
        expires_at = self._parse_ttl_days(request)
        allow_cross_region = self._parse_allow_cross_region(request)

        if po_id in self._pos:
            raise DomainError("DUPLICATE_ID", "po already exists: %s" % po_id)
        store = self._stores.get(store_id)
        if store is None:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        self._require_store_region_match(store_id, dc_id, allow_cross_region)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if sku_id in self._discontinued:
            raise DomainError(
                "INVALID_STATE", "sku %s is discontinued" % sku_id
            )
        if (dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, dc_id),
            )

        quantity_each = self._to_each(sku, quantity, unit)
        self._require_order_multiple(sku_id, quantity_each, "quantity")
        supplier_id = sku["supplier_id"]
        unit_price, fx_rate_ppm = self._resolve_fefo_unit_price(
            store_id, sku_id, supplier_id, unit_price
        )
        total_cost = (quantity_each * unit_price * fx_rate_ppm) // PPM_SCALE
        self._require_credit_headroom(store_id, supplier_id, total_cost)

        # Eligible lots only: ACTIVE (never recalled), non-expired
        # (expiry_date > as_of_date) with available stock. Earliest expiry
        # first, tie-break by lot_id.
        eligible = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["status"] != LOT_STATUS_RECALLED
            and lot["available_each"] > 0
            and lot["expiry_date"] > as_of_date
        ]
        eligible.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))

        remaining = quantity_each
        plan = []
        for lot in eligible:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            plan.append((lot, take))
            remaining -= take
        if remaining > 0:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient eligible lot stock in %s for sku %s"
                % (dc_available_bucket(dc_id), sku_id),
            )

        # All checks passed: apply the mutation atomically.
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        lot_allocations = []
        for lot, take in plan:
            lot["available_each"] -= take
            lot["reserved_each"] += take
            movement_id = self._next_lot_movement_id(po_id, sku_id)
            self._append_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                take,
                cause_id=po_id,
            )
            lot_allocations.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": take,
                }
            )
        self._charge_credit(store_id, [(supplier_id, total_cost)])

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": [
                {
                    "sku_id": sku_id,
                    "quantity_each": quantity_each,
                    "suppliers": {supplier_id: quantity_each},
                }
            ],
            "unit_price": unit_price,
            "lot_allocations": [dict(item) for item in lot_allocations],
            "credit_charges": {},
        }
        if fx_rate_ppm != PPM_SCALE:
            po["fx_rate_ppm"] = fx_rate_ppm
        if total_cost > 0:
            self._record_po_charge(po, supplier_id, total_cost)
        if expires_at is not None:
            po["expires_at"] = expires_at
        self._pos[po_id] = po
        result = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": lot_allocations,
        }
        if expires_at is not None:
            result["expires_at"] = expires_at
        self._append_outbox_event(
            "PO_RESERVED",
            po_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            total_cost,
        )
        return result

    def _quarantine_expired_lots(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        as_of_date = self._resolve_as_of_date(request)

        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        expired = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["expiry_date"] <= as_of_date
            and lot["available_each"] > 0
            and lot["status"] != LOT_STATUS_RECALLED
        ]
        expired.sort(key=lambda lot: lot["lot_id"])

        available_bucket = dc_available_bucket(dc_id)
        quarantined_total = 0
        lots = []
        for lot in expired:
            moved = lot["available_each"]
            movement_id = self._next_lot_movement_id(
                "QUARANTINE:%s" % lot["lot_id"], sku_id
            )
            self._append_movement(
                movement_id,
                available_bucket,
                EXPIRED_LOSS_BUCKET,
                sku_id,
                moved,
                cause_id=lot["lot_id"],
            )
            lot["available_each"] = 0
            lot["expired_each"] += moved
            quarantined_total += moved
            lots.append(
                {"lot_id": lot["lot_id"], "quarantined_each": moved}
            )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_total,
            "lots": lots,
        }

    # ------------------------------------------------------------------
    # End-to-end lot identity: trace & recall
    # ------------------------------------------------------------------
    def _get_lot_trace(self, request):
        """Return the current location breakdown of one lot (read-only)."""
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        lot_id = require_non_empty_str(request, "lot_id")
        lot = self._lots.get(lot_id)
        if lot is None:
            raise DomainError("NOT_FOUND", "unknown lot: %s" % lot_id)

        store_breakdown = []
        for store_id in sorted(lot["store_each"]):
            quantity_each = lot["store_each"][store_id]
            if quantity_each <= 0:
                continue
            store_breakdown.append(
                {"store_id": store_id, "quantity_each": quantity_each}
            )
        return {
            "lot_id": lot["lot_id"],
            "dc_id": lot["dc_id"],
            "sku_id": lot["sku_id"],
            "expiry_date": lot["expiry_date"],
            "status": lot["status"],
            "available_each": lot["available_each"],
            "reserved_each": lot["reserved_each"],
            "in_transit_each": lot["in_transit_each"],
            "store_on_hand_each": lot["store_on_hand_each"],
            "quarantined_each": lot["quarantined_each"],
            "expired_each": lot["expired_each"],
            "store_breakdown": store_breakdown,
        }

    def _recall_repick_eligible(
        self, dc_id, sku_id, excluded_lot_id, as_of_date
    ):
        """Return ACTIVE lots another PO may be re-picked from (FEFO order)."""
        eligible = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["lot_id"] != excluded_lot_id
            and lot["status"] != LOT_STATUS_RECALLED
            and lot["available_each"] > 0
            and (as_of_date is None or lot["expiry_date"] > as_of_date)
        ]
        eligible.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))
        return eligible

    def _recall_lot(self, request):
        """Recall a lot: quarantine every unit and repair dependent POs."""
        if "lot_id" not in request:
            raise DomainError(
                "NOT_FOUND", "unknown lot: %s" % request.get("lot_id")
            )
        lot_id = require_non_empty_str(request, "lot_id")
        lot = self._lots.get(lot_id)
        if lot is None:
            raise DomainError("NOT_FOUND", "unknown lot: %s" % lot_id)
        reason = require_non_empty_str(request, "reason")
        if lot["status"] == LOT_STATUS_RECALLED:
            raise DomainError(
                "INVALID_STATE", "lot %s is already RECALLED" % lot_id
            )

        raw_as_of_date = request.get("as_of_date")
        as_of_date = None
        if raw_as_of_date is not None:
            as_of_date = require_iso_date(request, "as_of_date")
        elif self._clock is not None:
            as_of_date = self._clock

        dc_id = lot["dc_id"]
        sku_id = lot["sku_id"]
        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        quarantine_bucket = dc_quarantine_bucket(dc_id)

        # All checks passed: apply the recall.
        lot["status"] = LOT_STATUS_RECALLED

        # 1. DC available stock -> quarantine.
        quarantined_available_each = 0
        if lot["available_each"] > 0:
            quantity_each = lot["available_each"]
            movement_id = self._next_lot_movement_id(
                "RECALL:%s:AVAILABLE" % lot_id, sku_id
            )
            self._append_movement(
                movement_id,
                available_bucket,
                quarantine_bucket,
                sku_id,
                quantity_each,
                cause_id=lot_id,
            )
            lot["available_each"] = 0
            lot["quarantined_each"] += quantity_each
            quarantined_available_each = quantity_each

        # 2. Undispatched RESERVED FEFO POs holding recalled stock.
        quarantined_reserved_each = 0
        repicked_pos = []
        backordered_pos = []
        for po_id in sorted(self._pos):
            po = self._pos[po_id]
            if po["status"] != PO_STATUS_RESERVED:
                continue
            allocations = po.get("lot_allocations") or []
            held = 0
            for allocation in allocations:
                if allocation["lot_id"] == lot_id:
                    held += allocation["quantity_each"]
            if held <= 0:
                continue

            # Quarantine the recalled quantity this PO was holding.
            movement_id = self._next_lot_movement_id(
                "RECALL:%s:RESERVED:%s" % (lot_id, po_id), sku_id
            )
            self._append_movement(
                movement_id,
                reserved_bucket,
                quarantine_bucket,
                sku_id,
                held,
                cause_id=po_id,
            )
            lot["reserved_each"] -= held
            if lot["reserved_each"] < 0:
                lot["reserved_each"] = 0
            lot["quarantined_each"] += held
            quarantined_reserved_each += held

            remaining_allocations = [
                dict(allocation)
                for allocation in allocations
                if allocation["lot_id"] != lot_id
            ]

            # Re-pick the lost quantity from other eligible ACTIVE lots.
            plan = []
            remaining = held
            for other in self._recall_repick_eligible(
                dc_id, sku_id, lot_id, as_of_date
            ):
                if remaining <= 0:
                    break
                take = other["available_each"]
                if take > remaining:
                    take = remaining
                plan.append((other, take))
                remaining -= take

            if remaining <= 0:
                for other, take in plan:
                    movement_id = self._next_lot_movement_id(
                        "RECALL:%s:REPICK:%s" % (lot_id, po_id), sku_id
                    )
                    self._append_movement(
                        movement_id,
                        available_bucket,
                        reserved_bucket,
                        sku_id,
                        take,
                        cause_id=po_id,
                    )
                    other["available_each"] -= take
                    other["reserved_each"] += take
                    remaining_allocations.append(
                        {
                            "lot_id": other["lot_id"],
                            "expiry_date": other["expiry_date"],
                            "quantity_each": take,
                        }
                    )
                po["lot_allocations"] = remaining_allocations
                repicked_pos.append(po_id)
            else:
                # Not enough eligible stock: release every remaining
                # non-recalled allocation and backorder the whole PO.
                for allocation in remaining_allocations:
                    quantity_each = allocation["quantity_each"]
                    if quantity_each <= 0:
                        continue
                    movement_id = self._next_lot_movement_id(
                        "RECALL:%s:RELEASE:%s" % (lot_id, po_id), sku_id
                    )
                    self._append_movement(
                        movement_id,
                        reserved_bucket,
                        available_bucket,
                        sku_id,
                        quantity_each,
                        cause_id=po_id,
                    )
                    other = self._lots.get(allocation["lot_id"])
                    if other is not None:
                        restore = quantity_each
                        if restore > other["reserved_each"]:
                            restore = other["reserved_each"]
                        if restore > 0:
                            other["reserved_each"] -= restore
                            other["available_each"] += restore
                po["lot_allocations"] = []
                store_id = po["store_id"]
                for supplier_id, amount in self._po_charges(po).items():
                    if amount > 0:
                        self._refund_credit(store_id, supplier_id, amount)
                po["credit_charges"] = {}
                po["total_cost"] = 0
                po["status"] = PO_STATUS_BACKORDERED
                backordered_pos.append(po_id)

        # 3. Store on-hand stock -> quarantine, one recall RMA per store.
        quarantined_store_each = 0
        recall_rmas = []
        for store_id in sorted(lot["store_each"]):
            quantity_each = lot["store_each"].get(store_id, 0)
            if quantity_each <= 0:
                continue
            movement_id = self._next_lot_movement_id(
                "RECALL:%s:STORE:%s" % (lot_id, store_id), sku_id
            )
            self._append_movement(
                movement_id,
                store_on_hand_bucket(store_id),
                quarantine_bucket,
                sku_id,
                quantity_each,
                cause_id=lot_id,
            )
            lot["store_each"].pop(store_id, None)
            lot["store_on_hand_each"] -= quantity_each
            if lot["store_on_hand_each"] < 0:
                lot["store_on_hand_each"] = 0
            lot["quarantined_each"] += quantity_each
            quarantined_store_each += quantity_each

            rma_id = "%s-%s-%s" % (LOT_RECALL_RMA_PREFIX, lot_id, store_id)
            self._rmas[rma_id] = {
                "rma_id": rma_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "sku_id": sku_id,
                "quantity_each": quantity_each,
                "total_credit": 0,
                "reason": reason,
                "status": RMA_STATUS_IN_QUARANTINE,
            }
            recall_rmas.append(rma_id)

        # 4. In-transit stock is flagged and stays IN_TRANSIT until receipt.
        in_transit_flagged_each = lot["in_transit_each"]
        lot["in_transit_flagged_each"] = in_transit_flagged_each

        # 5. Outbox notification.
        total_quarantined_now = (
            quarantined_available_each
            + quarantined_reserved_each
            + quarantined_store_each
        )
        self._append_outbox_event(
            "LOT_RECALLED",
            lot_id,
            None,
            dc_id,
            sku_id,
            total_quarantined_now,
            0,
        )

        return {
            "lot_id": lot_id,
            "status": LOT_STATUS_RECALLED,
            "quarantined_available_each": quarantined_available_each,
            "quarantined_reserved_each": quarantined_reserved_each,
            "quarantined_store_each": quarantined_store_each,
            "in_transit_flagged_each": in_transit_flagged_each,
            "repicked_pos": repicked_pos,
            "backordered_pos": backordered_pos,
            "recall_rmas": recall_rmas,
        }

    # ------------------------------------------------------------------
    # Cross-echelon available-to-promise (read-only)
    # ------------------------------------------------------------------
    def _get_atp(self, request):
        """Synthesize an availability snapshot across every supply echelon.

        Strictly read-only: no ledger movement, projection or registry entry
        is touched by this query.
        """
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")

        raw_as_of_date = request.get("as_of_date")
        as_of_date = None
        if raw_as_of_date is not None:
            as_of_date = require_iso_date(request, "as_of_date")
        elif self._clock is not None:
            as_of_date = self._clock

        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        lots_at = self._lots_at(dc_id, sku_id)

        # Materialized ledger balance, adjusted for expired lot stock.
        available_each = self._materialized_for(
            dc_available_bucket(dc_id), sku_id
        )
        if as_of_date is not None:
            expired_remaining = 0
            for lot in lots_at:
                if lot["expiry_date"] <= as_of_date:
                    expired_remaining += lot["available_each"]
            available_each -= expired_remaining

        reserved_each = self._materialized_for(
            dc_reserved_bucket(dc_id), sku_id
        )

        inbound_po_each = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in SPO_INBOUND_STATUSES:
                continue
            inbound_po_each += spo["ordered_each"] - spo["received_each"]

        in_transit_in_each = 0
        for transfer in self._transfers.values():
            if transfer["to_dc_id"] != dc_id:
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            in_transit_in_each += transfer["quantity_each"]

        backordered_each = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id or po["status"] != PO_STATUS_BACKORDERED:
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id:
                    backordered_each += line["quantity_each"]

        net_atp_each = (
            available_each
            + inbound_po_each
            + in_transit_in_each
            - backordered_each
        )

        lots = []
        for lot in lots_at:
            if lot["status"] == LOT_STATUS_RECALLED:
                continue
            if lot["available_each"] <= 0:
                continue
            if as_of_date is not None and lot["expiry_date"] <= as_of_date:
                continue
            lots.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "available_each": lot["available_each"],
                }
            )
        lots.sort(key=lambda item: (item["expiry_date"], item["lot_id"]))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": net_atp_each,
            "lots": lots,
        }

    # ------------------------------------------------------------------
    # Cross-dock available-to-promise (read-only)
    # ------------------------------------------------------------------
    def _get_cross_dock_atp(self, request):
        """Report dock/staging balances alongside the standard ATP view.

        Strictly read-only. ``net_atp_each`` mirrors ``get_atp``'s formula and
        deliberately excludes staged (outbound staging) stock.
        """
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        as_of_date = self._resolve_as_of_date(request)

        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        lots_at = self._lots_at(dc_id, sku_id)

        # Materialized ledger balance, adjusted for expired lot stock.
        available_each = self._materialized_for(
            dc_available_bucket(dc_id), sku_id
        )
        expired_remaining = 0
        for lot in lots_at:
            if lot["expiry_date"] <= as_of_date:
                expired_remaining += lot["available_each"]
        available_each -= expired_remaining

        staged_each = self._materialized_for(
            dc_outbound_staging_bucket(dc_id), sku_id
        )
        inbound_dock_each = self._materialized_for(
            dc_inbound_dock_bucket(dc_id), sku_id
        )

        inbound_po_each = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in SPO_INBOUND_STATUSES:
                continue
            inbound_po_each += spo["ordered_each"] - spo["received_each"]

        in_transit_in_each = 0
        for transfer in self._transfers.values():
            if transfer["to_dc_id"] != dc_id:
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            in_transit_in_each += transfer["quantity_each"]

        backordered_each = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id or po["status"] != PO_STATUS_BACKORDERED:
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id:
                    backordered_each += line["quantity_each"]

        net_atp_each = (
            available_each
            + inbound_po_each
            + in_transit_in_each
            - backordered_each
        )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": available_each,
            "staged_each": staged_each,
            "inbound_dock_each": inbound_dock_each,
            "net_atp_each": net_atp_each,
        }

    # ------------------------------------------------------------------
    # Store discrepancy receipts (strict conservation of units)
    # ------------------------------------------------------------------
    def _next_discrepancy_movement_id(self, receipt_id, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._discrepancy_movement_counter += 1
            candidate = "DISCREPANCY:%s:%s:%d" % (
                receipt_id,
                sku_id,
                self._discrepancy_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _record_store_discrepancy_receipt(self, request):
        receipt_id = require_non_empty_str(request, "receipt_id")
        po_id = require_non_empty_str(request, "po_id")
        sku_id = require_non_empty_str(request, "sku_id")
        good_each = require_strict_int(request, "good_each", minimum=0)
        damaged_each = require_strict_int(request, "damaged_each", minimum=0)

        if receipt_id in self._discrepancy_receipts:
            raise DomainError(
                "DUPLICATE_ID", "receipt already exists: %s" % receipt_id
            )
        po = self._pos.get(po_id)
        if po is None:
            raise DomainError("NOT_FOUND", "unknown po: %s" % po_id)
        if po["status"] != PO_STATUS_DISPATCHED:
            raise DomainError(
                "INVALID_STATE",
                "po %s must be DISPATCHED to record a discrepancy receipt (is %s)"
                % (po_id, po["status"]),
            )
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        shipped_each = 0
        matched = False
        for line in po["lines"]:
            if line["sku_id"] == sku_id:
                shipped_each += line["quantity_each"]
                matched = True
        if not matched:
            raise DomainError(
                "NOT_FOUND",
                "po %s has no line for sku %s" % (po_id, sku_id),
            )

        if good_each + damaged_each > shipped_each:
            raise DomainError(
                "INVALID_VALUE",
                "good_each + damaged_each (%d) exceeds shipped %d each for po %s"
                % (good_each + damaged_each, shipped_each, po_id),
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        store_id = po["store_id"]

        # All checks passed: apply the mutation atomically. Movements are only
        # appended for strictly positive quantities so conservation holds.
        if good_each > 0:
            movement_id = self._next_discrepancy_movement_id(receipt_id, sku_id)
            self._append_movement(
                movement_id,
                IN_TRANSIT,
                store_on_hand_bucket(store_id),
                sku_id,
                good_each,
                cause_id=receipt_id,
            )
        if loss_each > 0:
            movement_id = self._next_discrepancy_movement_id(receipt_id, sku_id)
            self._append_movement(
                movement_id,
                IN_TRANSIT,
                LOSS_UNSELLABLE,
                sku_id,
                loss_each,
                cause_id=receipt_id,
            )

        status = (
            PO_STATUS_DELIVERED_WITH_DISCREPANCY
            if loss_each > 0
            else PO_STATUS_DELIVERED
        )
        po["status"] = status

        receipt = {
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
        self._discrepancy_receipts[receipt_id] = dict(receipt)
        unit_price = po.get("unit_price", 0)
        # The event is keyed by the purchase order the discrepancy was recorded
        # against (mirroring SPO_RECEIVED, which is keyed by the supplier PO
        # rather than by the goods-receipt document).
        self._append_outbox_event(
            "DISCREPANCY_RECORDED",
            po_id,
            store_id,
            po["dc_id"],
            sku_id,
            loss_each,
            loss_each * unit_price,
        )
        return dict(receipt)

    # ------------------------------------------------------------------
    # Reverse logistics: store -> DC quarantine -> restock / vendor credit
    # ------------------------------------------------------------------
    def _next_rma_movement_id(self, rma_id, phase, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._rma_movement_counter += 1
            candidate = "RMA:%s:%s:%s:%d" % (
                rma_id,
                phase,
                sku_id,
                self._rma_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _create_rma(self, request):
        rma_id = require_non_empty_str(request, "rma_id")
        store_id = require_non_empty_str(request, "store_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)
        unit_credit = require_strict_int(request, "unit_credit", minimum=0)
        reason = require_non_empty_str(request, "reason")

        if rma_id in self._rmas:
            raise DomainError("DUPLICATE_ID", "rma already exists: %s" % rma_id)
        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        quantity_each = self._to_each(sku, quantity, unit)
        from_bucket = store_on_hand_bucket(store_id)
        on_hand = self._balance_for(from_bucket, sku_id)
        if on_hand < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s" % (from_bucket, sku_id),
            )

        # All checks passed: apply the mutation atomically.
        to_bucket = dc_quarantine_bucket(dc_id)
        movement_id = self._next_rma_movement_id(rma_id, "IN", sku_id)
        self._append_movement(
            movement_id,
            from_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )

        rma = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": quantity_each * unit_credit,
            "reason": reason,
            "status": RMA_STATUS_IN_QUARANTINE,
        }
        self._rmas[rma_id] = rma
        self._append_outbox_event(
            "RMA_CREATED",
            rma_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            rma["total_credit"],
        )
        return dict(rma)

    def _dispose_rma(self, request):
        rma_id = require_non_empty_str(request, "rma_id")
        disposition = require_enum(request, "disposition", RMA_DISPOSITIONS)

        rma = self._rmas.get(rma_id)
        if rma is None:
            raise DomainError("NOT_FOUND", "unknown rma: %s" % rma_id)
        if rma["status"] != RMA_STATUS_IN_QUARANTINE:
            raise DomainError(
                "INVALID_STATE",
                "rma %s must be IN_QUARANTINE to be disposed (is %s)"
                % (rma_id, rma["status"]),
            )

        dc_id = rma["dc_id"]
        sku_id = rma["sku_id"]
        quantity_each = rma["quantity_each"]
        from_bucket = dc_quarantine_bucket(dc_id)

        if disposition == RMA_DISPOSITION_RESTOCK:
            if (dc_id, sku_id) in self._frozen:
                raise DomainError(
                    "FROZEN",
                    "sku %s at dc %s is frozen pending reconciliation"
                    % (sku_id, dc_id),
                )
            to_bucket = dc_available_bucket(dc_id)
            new_status = RMA_STATUS_RESTOCKED
        else:
            to_bucket = vendor_credit_bucket(self._skus[sku_id]["supplier_id"])
            new_status = RMA_STATUS_RETURNED_TO_VENDOR

        # All checks passed: apply the mutation atomically.
        movement_id = self._next_rma_movement_id(rma_id, "OUT", sku_id)
        self._append_movement(
            movement_id,
            from_bucket,
            to_bucket,
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )
        rma["status"] = new_status

        store_id = rma["store_id"]
        supplier_id = self._sku_supplier_id(sku_id)
        self._refund_credit(store_id, supplier_id, rma["total_credit"])
        store_credit_used = self._store_credit_used_total(store_id)

        result = dict(rma)
        result["store_credit_used"] = store_credit_used
        self._append_outbox_event(
            "RMA_DISPOSED",
            rma_id,
            store_id,
            dc_id,
            sku_id,
            quantity_each,
            rma["total_credit"],
        )
        return result

    # ------------------------------------------------------------------
    # Vendor-managed inventory (VMI)
    # ------------------------------------------------------------------
    def _set_vmi_config(self, request):
        supplier_id = require_non_empty_str(request, "supplier_id")
        store_id = require_non_empty_str(request, "store_id")
        sku_id = require_non_empty_str(request, "sku_id")
        dc_id = require_non_empty_str(request, "dc_id")
        cover_days = require_strict_int(request, "cover_days", minimum=1)
        unit_price = require_strict_int(request, "unit_price", minimum=0)

        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        # Raises SUPPLIER_MISMATCH unless ``supplier_id`` is the SKU's default
        # supplier or owns a registered vendor pack for the SKU.
        self._resolve_pack(sku, supplier_id)

        config = {
            "supplier_id": supplier_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "dc_id": dc_id,
            "cover_days": cover_days,
            "unit_price": unit_price,
        }
        self._vmi_configs[(supplier_id, store_id, sku_id)] = config
        return dict(config)

    def _report_store_consumption(self, request):
        store_id = require_non_empty_str(request, "store_id")
        sku_id = require_non_empty_str(request, "sku_id")
        consumed_each = require_strict_int(
            request, "consumed_each", exclusive_minimum=0
        )
        day = require_iso_date(request, "day")

        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        key = (store_id, sku_id, day)
        total = self._store_consumption.get(key, 0) + consumed_each
        self._store_consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    def _trailing_consumption_each(self, store_id, sku_id, as_of_date):
        """Sum consumption for (store, sku) over [as_of - 6 days, as_of]."""
        end = datetime.date(
            int(as_of_date[0:4]),
            int(as_of_date[5:7]),
            int(as_of_date[8:10]),
        )
        start = end - datetime.timedelta(days=6)
        total = 0
        for (c_store_id, c_sku_id, day), consumed in self._store_consumption.items():
            if c_store_id != store_id or c_sku_id != sku_id:
                continue
            day_date = datetime.date(
                int(day[0:4]), int(day[5:7]), int(day[8:10])
            )
            if start <= day_date <= end:
                total += consumed
        return total

    def _vmi_replenish(self, request):
        po_id = require_non_empty_str(request, "po_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        store_id = require_non_empty_str(request, "store_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity = require_strict_int(request, "quantity", exclusive_minimum=0)
        unit = require_enum(request, "unit", UOMS)
        as_of_date = self._resolve_as_of_date(request)

        config = self._vmi_configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise DomainError(
                "NOT_FOUND",
                "no vmi config for supplier %s, store %s, sku %s"
                % (supplier_id, store_id, sku_id),
            )
        if po_id in self._pos:
            raise DomainError("DUPLICATE_ID", "po already exists: %s" % po_id)

        store = self._stores.get(store_id)
        if store is None:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        sku = self._skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        dc_id = config["dc_id"]
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)

        # Convert using the supplier's own pack configuration.
        pack = self._resolve_pack(sku, supplier_id)
        quantity_each = self._convert_with_pack(pack, quantity, unit)

        trailing_7d_each = self._trailing_consumption_each(
            store_id, sku_id, as_of_date
        )
        cover_days = config["cover_days"]
        max_replenish_each = (trailing_7d_each * cover_days) // 7
        if quantity_each > max_replenish_each:
            raise DomainError(
                "VMI_CAP_EXCEEDED",
                "quantity %d each exceeds the vmi replenishment cap of %d each"
                % (quantity_each, max_replenish_each),
            )
        self._require_order_multiple(sku_id, quantity_each, "quantity")
        if (dc_id, sku_id) in self._frozen:
            raise DomainError(
                "FROZEN",
                "sku %s at dc %s is frozen pending reconciliation"
                % (sku_id, dc_id),
            )
        available_bucket = dc_available_bucket(dc_id)
        if self._balance_for(available_bucket, sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (available_bucket, sku_id),
            )
        unit_price = config["unit_price"]
        total_cost = quantity_each * unit_price
        self._require_credit_headroom(store_id, supplier_id, total_cost)

        # All checks passed: apply the mutation atomically.
        reserved_bucket = dc_reserved_bucket(dc_id)
        movement_id = self._next_po_movement_id(po_id, sku_id)
        self._append_movement(
            movement_id,
            available_bucket,
            reserved_bucket,
            sku_id,
            quantity_each,
            cause_id=po_id,
        )
        self._charge_credit(store_id, [(supplier_id, total_cost)])

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": [
                {
                    "sku_id": sku_id,
                    "quantity_each": quantity_each,
                    "suppliers": {supplier_id: quantity_each},
                }
            ],
            "unit_price": unit_price,
            "credit_charges": {},
        }
        if total_cost > 0:
            self._record_po_charge(po, supplier_id, total_cost)
        self._pos[po_id] = po
        self._append_outbox_event(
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
            "status": PO_STATUS_RESERVED,
        }

    # ------------------------------------------------------------------
    # Deterministic business clock & reservation time-to-live
    # ------------------------------------------------------------------
    def _parse_ttl_days(self, request):
        """Return the ISO expiry date implied by ``ttl_days`` (or ``None``).

        ``ttl_days`` may be omitted or explicitly ``None`` (the reservation
        then never expires). Otherwise it must be a strict ``int >= 1`` and
        the business clock must already be set.
        """
        if "ttl_days" not in request:
            return None
        raw = request["ttl_days"]
        if raw is None:
            return None
        if not is_strict_int(raw):
            raise DomainError(
                "INVALID_TYPE", "field 'ttl_days' must be an integer"
            )
        if raw < 1:
            raise DomainError("INVALID_VALUE", "field 'ttl_days' must be >= 1")
        if self._clock is None:
            raise DomainError(
                "INVALID_STATE",
                "the business clock must be set before ttl_days can be used",
            )
        base = datetime.date(
            int(self._clock[0:4]), int(self._clock[5:7]), int(self._clock[8:10])
        )
        return (base + datetime.timedelta(days=raw)).isoformat()

    def _resolve_as_of_date(self, request):
        """Resolve ``as_of_date``, defaulting to the business clock date."""
        raw = request.get("as_of_date")
        if raw is not None:
            return require_iso_date(request, "as_of_date")
        if self._clock is not None:
            return self._clock
        raise DomainError(
            "MISSING_FIELD",
            "field 'as_of_date' is required when the business clock is not set",
        )

    def _set_clock(self, request):
        now = require_iso_date(request, "now")
        if self._clock is not None and now < self._clock:
            raise DomainError(
                "INVALID_VALUE",
                "business clock cannot move backwards: %s < %s"
                % (now, self._clock),
            )
        self._clock = now
        return {"now": now}

    def _get_clock(self, request):
        return {"now": self._clock}

    def _expire_po(self, po):
        """Expire a RESERVED PO with full release semantics.

        Returns ``(released_each, refunded_credit)``.
        """
        po_id = po["po_id"]
        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        released_each = 0
        for line in po["lines"]:
            quantity_each = line["quantity_each"]
            if quantity_each <= 0:
                continue
            movement_id = self._next_po_movement_id(po_id, line["sku_id"])
            self._append_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                line["sku_id"],
                quantity_each,
                cause_id=po_id,
            )
            released_each += quantity_each

        for lot_allocation in po.get("lot_allocations", []):
            lot = self._lots.get(lot_allocation["lot_id"])
            if lot is None:
                continue
            restore = lot_allocation["quantity_each"]
            if restore <= 0:
                continue
            if restore > lot["reserved_each"]:
                restore = lot["reserved_each"]
            lot["reserved_each"] -= restore
            lot["available_each"] += restore

        refunded_credit = 0
        store_id = po["store_id"]
        for supplier_id, amount in self._po_charges(po).items():
            if amount <= 0:
                continue
            refunded_credit += self._refund_credit(store_id, supplier_id, amount)
        if "credit_charges" in po:
            po["credit_charges"] = {}

        po["status"] = PO_STATUS_EXPIRED
        return released_each, refunded_credit

    def _expire_allocation(self, allocation):
        """Expire an ACTIVE fair-share allocation; return released Each."""
        allocation_id = allocation["allocation_id"]
        dc_id = allocation["dc_id"]
        sku_id = allocation["sku_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_bucket = dc_available_bucket(dc_id)

        released_each = 0
        for entry in allocation.get("allocations", []):
            amount = entry.get("allocated_each", 0)
            if amount <= 0:
                continue
            movement_id = self._next_allocation_movement_id(
                allocation_id, sku_id
            )
            self._append_movement(
                movement_id,
                reserved_bucket,
                available_bucket,
                sku_id,
                amount,
                cause_id=allocation_id,
            )
            released_each += amount
        allocation["status"] = ALLOCATION_STATUS_EXPIRED
        return released_each

    def _apply_expiry_root_updates(self, expired_po_ids):
        """Propagate expiry up any parent SPLIT / PARTIALLY_CANCELLED root."""
        for po_id in expired_po_ids:
            current = po_id
            seen = set()
            while current not in seen:
                seen.add(current)
                parent = None
                for candidate in self._pos.values():
                    children = candidate.get("children")
                    if not children:
                        continue
                    if current in children:
                        parent = candidate
                        break
                if parent is None:
                    break
                if parent["status"] not in (
                    PO_STATUS_SPLIT,
                    PO_STATUS_PARTIALLY_CANCELLED,
                ):
                    break
                child_statuses = []
                for child_id in parent.get("children", []):
                    child = self._pos.get(child_id)
                    child_statuses.append(
                        None if child is None else child["status"]
                    )
                if child_statuses and all(
                    status == PO_STATUS_EXPIRED for status in child_statuses
                ):
                    new_status = PO_STATUS_EXPIRED
                elif child_statuses and all(
                    status == PO_STATUS_CANCELLED for status in child_statuses
                ):
                    new_status = PO_STATUS_CANCELLED
                else:
                    new_status = PO_STATUS_PARTIALLY_CANCELLED
                parent["status"] = new_status
                current = parent["po_id"]

    def _advance_clock(self, request):
        to = require_iso_date(request, "to")
        if self._clock is None:
            raise DomainError(
                "INVALID_STATE",
                "the business clock must be set before it can be advanced",
            )
        if to < self._clock:
            raise DomainError(
                "INVALID_VALUE",
                "business clock cannot move backwards: %s < %s"
                % (to, self._clock),
            )
        self._clock = to

        # Deterministic expiry order: (expires_at, id, kind).
        candidates = []
        for po_id, po in self._pos.items():
            if po["status"] != PO_STATUS_RESERVED:
                continue
            expires_at = po.get("expires_at")
            if expires_at is None or expires_at > to:
                continue
            candidates.append((expires_at, po_id, "po"))
        for allocation_id, allocation in self._allocations.items():
            if allocation.get("status", ALLOCATION_STATUS_ACTIVE) != (
                ALLOCATION_STATUS_ACTIVE
            ):
                continue
            expires_at = allocation.get("expires_at")
            if expires_at is None or expires_at > to:
                continue
            candidates.append((expires_at, allocation_id, "allocation"))
        candidates.sort(key=lambda item: (item[0], item[1], item[2]))

        expired_ids = []
        released_each = 0
        refunded_credit = 0
        expired_po_ids = []
        for _expires_at, target_id, kind in candidates:
            if kind == "po":
                po = self._pos[target_id]
                if po["status"] != PO_STATUS_RESERVED:
                    continue
                released, refunded = self._expire_po(po)
                expired_po_ids.append(target_id)
                self._append_outbox_event(
                    "PO_EXPIRED",
                    target_id,
                    po["store_id"],
                    po["dc_id"],
                    self._po_single_sku(po),
                    released,
                    refunded,
                )
            else:
                allocation = self._allocations[target_id]
                if allocation.get("status", ALLOCATION_STATUS_ACTIVE) != (
                    ALLOCATION_STATUS_ACTIVE
                ):
                    continue
                released = self._expire_allocation(allocation)
                refunded = 0
            released_each += released
            refunded_credit += refunded
            expired_ids.append(target_id)

        self._apply_expiry_root_updates(expired_po_ids)

        return {
            "now": to,
            "expired_ids": expired_ids,
            "released_each": released_each,
            "refunded_credit": refunded_credit,
        }

    # ------------------------------------------------------------------
    # Per-(store, supplier) credit policy administration
    # ------------------------------------------------------------------
    def _set_supplier_credit(self, request):
        store_id = require_non_empty_str(request, "store_id")
        supplier_id = require_non_empty_str(request, "supplier_id")
        credit_limit = require_strict_int(request, "credit_limit", minimum=0)

        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if supplier_id not in self._suppliers:
            raise DomainError("NOT_FOUND", "unknown supplier: %s" % supplier_id)

        # Overrides only this (store, supplier) bucket; other suppliers and the
        # already-consumed credit of every bucket are left untouched.
        self._supplier_credit_limits[(store_id, supplier_id)] = credit_limit
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def _get_supplier_credit(self, request):
        store_id = require_non_empty_str(request, "store_id")
        supplier_id = require_non_empty_str(request, "supplier_id")

        if store_id not in self._stores:
            raise DomainError("NOT_FOUND", "unknown store: %s" % store_id)
        if supplier_id not in self._suppliers:
            raise DomainError("NOT_FOUND", "unknown supplier: %s" % supplier_id)

        credit_limit = self._supplier_credit_limit_for(store_id, supplier_id)
        credit_used = self._credit_used_for(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }

    # ------------------------------------------------------------------
    # Physical cycle counts during activity
    # ------------------------------------------------------------------
    def _next_cycle_count_movement_id(self, count_id, phase, sku_id):
        """Generate a movement id that is unique across the whole ledger."""
        while True:
            self._cycle_count_movement_counter += 1
            candidate = "CYCLE_COUNT:%s:%s:%s:%d" % (
                count_id,
                phase,
                sku_id,
                self._cycle_count_movement_counter,
            )
            if candidate not in self._movement_ids:
                return candidate

    def _cycle_count_reduce_lots(self, dc_id, sku_id, quantity_each):
        """Reduce available lot stock in nearest-expiry order.

        Only lots with ``available_each > 0`` are touched; the earliest
        ``(expiry_date, lot_id)`` are consumed first. Returns the total Each
        actually removed from lot records.
        """
        if quantity_each <= 0:
            return 0
        lots = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["available_each"] > 0
        ]
        lots.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))
        remaining = quantity_each
        for lot in lots:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            lot["available_each"] -= take
            remaining -= take
        return quantity_each - remaining

    def _cycle_count_short_po_lots(self, po, shorted):
        """Release FEFO lot reservations of ``po`` (reverse lot order)."""
        lot_allocations = po.get("lot_allocations")
        if not lot_allocations:
            return
        remaining = shorted
        for allocation in reversed(lot_allocations):
            if remaining <= 0:
                break
            allocated = allocation.get("quantity_each", 0)
            if allocated <= 0:
                continue
            take = allocated if allocated < remaining else remaining
            lot = self._lots.get(allocation.get("lot_id"))
            if lot is not None:
                release = take
                if release > lot["reserved_each"]:
                    release = lot["reserved_each"]
                lot["reserved_each"] -= release
            allocation["quantity_each"] = allocated - take
            remaining -= take
        po["lot_allocations"] = [
            allocation
            for allocation in lot_allocations
            if allocation.get("quantity_each", 0) > 0
        ]

    def _cycle_count_short_reserved_pos(self, dc_id, sku_id, remaining_loss):
        """Shorten the newest active RESERVED POs at ``(dc_id, sku_id)``.

        Returns ``(short_picked_pos, total_shorted_each)``.
        """
        short_picked_pos = []
        total_shorted = 0
        remaining = remaining_loss
        if remaining <= 0:
            return short_picked_pos, total_shorted

        candidates = []
        for po in self._pos.values():
            if po["status"] != PO_STATUS_RESERVED:
                continue
            if po["dc_id"] != dc_id:
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id and line["quantity_each"] > 0:
                    candidates.append(po)
                    break

        for po in reversed(candidates):
            if remaining <= 0:
                break
            line = None
            for candidate_line in po["lines"]:
                if (
                    candidate_line["sku_id"] == sku_id
                    and candidate_line["quantity_each"] > 0
                ):
                    line = candidate_line
                    break
            if line is None:
                continue

            line_qty = line["quantity_each"]
            shorted = line_qty if line_qty < remaining else remaining
            if shorted <= 0:
                continue
            unit_price = po.get("unit_price", 0)
            store_id = po["store_id"]

            # Split the shorted quantity across the line's suppliers so the
            # exact (store, supplier) credit buckets get refunded.
            taken = self._apportion_line_suppliers(line, shorted)
            line["suppliers"] = self._complement_suppliers(
                self._line_supplier_each_or_default(line), taken
            )
            line["quantity_each"] = line_qty - shorted

            self._cycle_count_short_po_lots(po, shorted)

            refunded = 0
            charges = po.get("credit_charges")
            for supplier_id, quantity in taken.items():
                amount = quantity * unit_price
                refunded += self._refund_credit(store_id, supplier_id, amount)
                if charges is not None:
                    outstanding = charges.get(supplier_id, 0)
                    released = (
                        amount if amount <= outstanding else outstanding
                    )
                    charges[supplier_id] = outstanding - released

            po["total_cost"] = max(
                0, po.get("total_cost", 0) - shorted * unit_price
            )
            po["status"] = PO_STATUS_SHORT_PICKED
            short_picked_pos.append(
                {
                    "po_id": po["po_id"],
                    "shorted_each": shorted,
                    "refunded_credit": refunded,
                }
            )
            total_shorted += shorted
            remaining -= shorted

        return short_picked_pos, total_shorted

    def _submit_cycle_count(self, request):
        count_id = require_non_empty_str(request, "count_id")
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        counted_each = require_strict_int(request, "counted_each", minimum=0)

        if count_id in self._cycle_counts:
            raise DomainError(
                "DUPLICATE_ID", "cycle count already exists: %s" % count_id
            )
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_materialized = self._materialized_for(
            available_bucket, sku_id
        )
        reserved_materialized = self._materialized_for(reserved_bucket, sku_id)

        expected_each = max(0, available_materialized) + max(
            0, reserved_materialized
        )
        variance_each = counted_each - expected_each

        short_picked_pos = []
        if variance_each > 0:
            movement_id = self._next_cycle_count_movement_id(
                count_id, "GAIN", sku_id
            )
            self._append_movement(
                movement_id,
                EXTERNAL_ADJUSTMENT,
                available_bucket,
                sku_id,
                variance_each,
                cause_id=count_id,
            )
        elif variance_each < 0:
            loss = -variance_each

            # 1. Deduct up to the available stock first.
            take_avail = min(max(0, available_materialized), loss)
            if take_avail > 0:
                movement_id = self._next_cycle_count_movement_id(
                    count_id, "AVAILABLE", sku_id
                )
                self._append_movement(
                    movement_id,
                    available_bucket,
                    EXTERNAL_ADJUSTMENT,
                    sku_id,
                    take_avail,
                    cause_id=count_id,
                )
                self._cycle_count_reduce_lots(dc_id, sku_id, take_avail)

            # 2. Any remaining loss comes out of reservations, newest first.
            remaining_loss = loss - take_avail
            if remaining_loss > 0:
                short_picked_pos, _total_shorted = (
                    self._cycle_count_short_reserved_pos(
                        dc_id, sku_id, remaining_loss
                    )
                )
                deduct = min(remaining_loss, max(0, reserved_materialized))
                if deduct > 0:
                    movement_id = self._next_cycle_count_movement_id(
                        count_id, "RESERVED", sku_id
                    )
                    self._append_movement(
                        movement_id,
                        reserved_bucket,
                        EXTERNAL_ADJUSTMENT,
                        sku_id,
                        deduct,
                        cause_id=count_id,
                    )

        if variance_each != 0:
            self._append_outbox_event(
                "CYCLE_COUNT_ADJUSTED",
                count_id,
                None,
                dc_id,
                sku_id,
                abs(variance_each),
                0,
            )

        result = {
            "count_id": count_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expected_each": expected_each,
            "counted_each": counted_each,
            "variance_each": variance_each,
            "short_picked_pos": [dict(entry) for entry in short_picked_pos],
        }
        self._cycle_counts[count_id] = {
            "count_id": count_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expected_each": expected_each,
            "counted_each": counted_each,
            "variance_each": variance_each,
            "short_picked_pos": [dict(entry) for entry in short_picked_pos],
        }
        return result

    # ------------------------------------------------------------------
    # Deterministic seeded batch execution
    # ------------------------------------------------------------------
    @staticmethod
    def _batch_order(size, seed):
        """Return the deterministic Fisher-Yates index permutation for ``seed``.

        Uses a 31-bit linear congruential generator; the algorithm is fixed so
        that identical seeds always yield identical execution orders.
        """
        order = list(range(size))
        state = seed & 0x7FFFFFFF
        for i in range(len(order) - 1, 0, -1):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            j = state % (i + 1)
            order[i], order[j] = order[j], order[i]
        return order

    def _submit_batch(self, request):
        """Apply a list of requests in a deterministic seed-permuted order.

        Validation is atomic: every batch-level check runs before any inner
        request is executed, so a rejected batch has zero side effects. Once
        execution starts, each inner request is applied through the normal
        ``handle`` path (own actor checks, own atomicity); a failing inner
        request is simply recorded and never rolls back earlier successes.
        """
        batch_id = require_non_empty_str(request, "batch_id")
        if batch_id in self._batches:
            raise DomainError(
                "CONFLICT", "batch already submitted: %s" % batch_id
            )

        if "requests" not in request:
            raise DomainError(
                "MISSING_FIELD", "missing required field: requests"
            )
        requests = request["requests"]
        if type(requests) is not list:
            raise DomainError(
                "INVALID_TYPE", "field 'requests' must be a list"
            )
        if not requests:
            raise DomainError(
                "INVALID_VALUE",
                "field 'requests' must be a non-empty list",
            )
        for position, inner in enumerate(requests):
            if type(inner) is not dict:
                raise DomainError(
                    "INVALID_TYPE",
                    "requests[%d] must be a plain dict" % position,
                )

        seed = require_strict_int(request, "seed")

        for position, inner in enumerate(requests):
            if inner.get("op") == "submit_batch":
                raise DomainError(
                    "INVALID_VALUE",
                    "requests[%d]: nested submit_batch is not permitted"
                    % position,
                )

        order = self._batch_order(len(requests), seed)
        # Consume the batch id before executing so no nested submission (which
        # is rejected anyway) or replay can reuse it.
        self._batches[batch_id] = seed

        saved_op = self._active_op
        saved_occurred_at = self._active_occurred_at
        results = []
        succeeded = 0
        failed = 0
        try:
            for index in order:
                inner_request = requests[index]
                response = self.handle(inner_request)
                if type(response) is dict and response.get("ok") is True:
                    ok = True
                    succeeded += 1
                else:
                    ok = False
                    failed += 1
                results.append(
                    {"index": index, "ok": ok, "response": response}
                )
        finally:
            # Inner handle() calls clear the active request context; restore
            # the outer one so nothing downstream observes a stale value.
            self._active_op = saved_op
            self._active_occurred_at = saved_occurred_at

        return {
            "batch_id": batch_id,
            "seed": seed,
            "total": len(requests),
            "succeeded": succeeded,
            "failed": failed,
            "execution_order": list(order),
            "results": results,
        }

    # ------------------------------------------------------------------
    # Pluggable allocation policies & unified order placement
    # ------------------------------------------------------------------
    def _parse_policy_scope(self, request):
        """Validate an allocation-policy ``scope`` field.

        Accepts ``"GLOBAL"`` or ``"DC:<dc_id>"``. Returns the normalized
        ``scope`` string plus the ``dc_id`` (``None`` for the global scope);
        unknown DCs are rejected with NOT_FOUND.
        """
        scope = require_non_empty_str(request, "scope")
        if scope == POLICY_SCOPE_GLOBAL:
            return POLICY_SCOPE_GLOBAL, None
        if not scope.startswith(POLICY_SCOPE_DC_PREFIX):
            raise DomainError(
                "INVALID_VALUE",
                "field 'scope' must be 'GLOBAL' or 'DC:<dc_id>'",
            )
        dc_id = scope[len(POLICY_SCOPE_DC_PREFIX):].strip()
        if not dc_id:
            raise DomainError(
                "INVALID_VALUE",
                "field 'scope' must be 'GLOBAL' or 'DC:<dc_id>'",
            )
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        return "%s%s" % (POLICY_SCOPE_DC_PREFIX, dc_id), dc_id

    def _set_allocation_policy(self, request):
        scope, dc_id = self._parse_policy_scope(request)
        policy = require_enum(request, "policy", ALLOCATION_POLICIES)
        if dc_id is None:
            self._global_allocation_policy = policy
        else:
            self._dc_allocation_policies[dc_id] = policy
        return {"scope": scope, "policy": policy}

    def _get_allocation_policy(self, request):
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        scope, dc_id = self._parse_policy_scope(request)
        if dc_id is None:
            policy = self._global_allocation_policy
        else:
            policy = self._dc_allocation_policies.get(
                dc_id, self._global_allocation_policy
            )
        return {"scope": scope, "policy": policy}

    def _resolve_allocation_policy(self, request):
        """Resolve the policy governing a ``place_order`` request.

        An explicit ``policy`` override wins; otherwise the DC-level policy
        for the request's ``dc_id`` applies, falling back to ``GLOBAL``.
        """
        raw_policy = request.get("policy")
        if raw_policy is not None:
            if type(raw_policy) is not str:
                raise DomainError(
                    "INVALID_TYPE", "field 'policy' must be a string"
                )
            if raw_policy not in ALLOCATION_POLICIES:
                raise DomainError(
                    "INVALID_VALUE",
                    "field 'policy' must be one of %s"
                    % ", ".join(ALLOCATION_POLICIES),
                )
            return raw_policy
        dc_id = self._target_id_from_request(request, "dc_id")
        if dc_id is not None:
            override = self._dc_allocation_policies.get(dc_id)
            if override is not None:
                return override
        return self._global_allocation_policy

    @staticmethod
    def _fefo_order_request(request):
        """Build the ``reserve_fefo_po`` request behind a FEFO_STRICT order.

        FEFO reservations are single-SKU, so callers may either supply a
        single-line ``lines`` list or the direct ``sku_id``/``quantity``/
        ``unit`` fields.
        """
        raw_lines = request.get("lines")
        if raw_lines is not None:
            if not isinstance(raw_lines, list):
                raise DomainError(
                    "INVALID_TYPE", "field 'lines' must be a list"
                )
            if len(raw_lines) != 1:
                raise DomainError(
                    "INVALID_VALUE",
                    "policy FEFO_STRICT requires exactly one order line",
                )
            line = raw_lines[0]
            if not isinstance(line, dict):
                raise DomainError("INVALID_TYPE", "lines[0] must be a dict")
            sku_id = require_non_empty_str(line, "sku_id")
            quantity = require_strict_int(
                line, "quantity", exclusive_minimum=0
            )
            unit = require_enum(line, "unit", UOMS)
        else:
            sku_id = require_non_empty_str(request, "sku_id")
            quantity = require_strict_int(
                request, "quantity", exclusive_minimum=0
            )
            unit = require_enum(request, "unit", UOMS)

        sub_request = {
            "op": "reserve_fefo_po",
            "sku_id": sku_id,
            "quantity": quantity,
            "unit": unit,
        }
        for key in (
            "po_id",
            "store_id",
            "dc_id",
            "unit_price",
            "as_of_date",
            "allow_cross_region",
            "ttl_days",
        ):
            if key in request and request[key] is not None:
                sub_request[key] = request[key]
        return sub_request

    def _place_order(self, request):
        """Unified order entry point dispatching on the resolved policy."""
        policy = self._resolve_allocation_policy(request)
        if policy == POLICY_FEFO_STRICT:
            data = self._reserve_fefo_po(self._fefo_order_request(request))
        else:
            sub_request = dict(request)
            sub_request["op"] = "submit_po"
            sub_request.pop("policy", None)
            sub_request["allow_split"] = policy == POLICY_SPLIT_ALLOWED
            data = self._submit_po(sub_request)
        result = dict(data)
        result["policy_applied"] = policy
        return result

    # ------------------------------------------------------------------
    # SKU lifecycle (discontinuation) & substitution
    # ------------------------------------------------------------------
    def _discontinue_sku(self, request):
        """Mark a SKU as DISCONTINUED with an optional replacement SKU."""
        sku_id = require_non_empty_str(request, "sku_id")
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if sku_id in self._discontinued:
            raise DomainError(
                "INVALID_STATE", "sku %s is already discontinued" % sku_id
            )

        replacement_sku_id = None
        raw_replacement = request.get("replacement_sku_id")
        if raw_replacement is not None:
            if type(raw_replacement) is not str:
                raise DomainError(
                    "INVALID_TYPE",
                    "field 'replacement_sku_id' must be a string",
                )
            replacement_sku_id = raw_replacement.strip()
            if not replacement_sku_id:
                raise DomainError(
                    "INVALID_VALUE",
                    "field 'replacement_sku_id' must be a non-empty string",
                )
            if replacement_sku_id == sku_id:
                raise DomainError(
                    "INVALID_VALUE",
                    "sku %s cannot be its own replacement" % sku_id,
                )
            if replacement_sku_id not in self._skus:
                raise DomainError(
                    "NOT_FOUND",
                    "unknown replacement sku: %s" % replacement_sku_id,
                )
            if replacement_sku_id in self._discontinued:
                raise DomainError(
                    "INVALID_STATE",
                    "replacement sku %s is already discontinued"
                    % replacement_sku_id,
                )

        self._discontinued[sku_id] = replacement_sku_id
        return {
            "sku_id": sku_id,
            "status": SKU_STATUS_DISCONTINUED,
            "replacement_sku_id": replacement_sku_id,
        }

    def _set_substitution(self, request):
        """Define the ordered substitution priority list for a SKU."""
        sku_id = require_non_empty_str(request, "sku_id")
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if "substitutes" not in request:
            raise DomainError(
                "MISSING_FIELD", "missing required field: substitutes"
            )
        raw_substitutes = request["substitutes"]
        if not isinstance(raw_substitutes, list):
            raise DomainError(
                "INVALID_TYPE", "field 'substitutes' must be a list"
            )
        if not raw_substitutes:
            raise DomainError(
                "INVALID_VALUE", "field 'substitutes' must be a non-empty list"
            )

        parsed = []
        seen = set()
        for index, raw in enumerate(raw_substitutes):
            if not isinstance(raw, dict):
                raise DomainError(
                    "INVALID_TYPE", "substitutes[%d] must be a dict" % index
                )
            substitute_sku_id = require_non_empty_str(raw, "sku_id")
            ratio = require_strict_int(raw, "ratio", exclusive_minimum=0)
            if substitute_sku_id == sku_id:
                raise DomainError(
                    "INVALID_VALUE",
                    "sku %s cannot substitute itself" % sku_id,
                )
            if substitute_sku_id not in self._skus:
                raise DomainError(
                    "NOT_FOUND",
                    "unknown substitute sku: %s" % substitute_sku_id,
                )
            if substitute_sku_id in seen:
                raise DomainError(
                    "INVALID_VALUE",
                    "duplicate substitute sku: %s" % substitute_sku_id,
                )
            if substitute_sku_id in self._discontinued:
                raise DomainError(
                    "INVALID_STATE",
                    "substitute sku %s is discontinued" % substitute_sku_id,
                )
            seen.add(substitute_sku_id)
            parsed.append({"sku_id": substitute_sku_id, "ratio": ratio})

        self._substitutions[sku_id] = parsed
        return {
            "sku_id": sku_id,
            "substitutes": [dict(item) for item in parsed],
        }

    def _get_substitutable_atp(self, request):
        """Report direct plus substitute-inclusive availability (read-only)."""
        self._parse_actor(request)
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        available_bucket = dc_available_bucket(dc_id)
        if sku_id in self._discontinued or (dc_id, sku_id) in self._frozen:
            direct_available_each = 0
        else:
            direct_available_each = self._balance_for(
                available_bucket, sku_id
            )
            if direct_available_each < 0:
                direct_available_each = 0

        substitute_available_equiv_each = 0
        for substitute in self._substitutions.get(sku_id, []):
            substitute_sku_id = substitute["sku_id"]
            if substitute_sku_id in self._discontinued:
                continue
            if (dc_id, substitute_sku_id) in self._frozen:
                continue
            available = self._balance_for(available_bucket, substitute_sku_id)
            if available <= 0:
                continue
            substitute_available_equiv_each += available // substitute["ratio"]

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "direct_available_each": direct_available_each,
            "substitute_available_equiv_each": substitute_available_equiv_each,
            "total_available_equiv_each": direct_available_each
            + substitute_available_equiv_each,
        }

    # ------------------------------------------------------------------
    # Bins & zones sub-ledger
    # ------------------------------------------------------------------
    def _bin_sku_quantity(self, dc_id, bin_id, sku_id):
        """Return the quantity of ``sku_id`` held in ``(dc_id, bin_id)``."""
        holdings = self._bin_holdings.get((dc_id, bin_id))
        if not holdings:
            return 0
        return holdings.get(sku_id, 0)

    def _bin_total_quantity(self, dc_id, bin_id):
        """Return the total quantity held in ``(dc_id, bin_id)`` (all SKUs)."""
        holdings = self._bin_holdings.get((dc_id, bin_id))
        if not holdings:
            return 0
        return sum(holdings.values())

    def _assigned_each_for(self, dc_id, sku_id):
        """Return the total quantity of ``sku_id`` assigned to named bins."""
        total = 0
        for bin_id in self._dc_bin_ids.get(dc_id, ()):
            total += self._bin_sku_quantity(dc_id, bin_id, sku_id)
        return total

    def _total_available_each_for(self, dc_id, sku_id):
        """Return the DC's AVAILABLE ledger balance for ``sku_id``."""
        return self._balance_for(dc_available_bucket(dc_id), sku_id)

    def _register_bin(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        bin_id = require_non_empty_str(request, "bin_id")
        zone = require_non_empty_str(request, "zone")
        capacity_each = require_strict_int(
            request, "capacity_each", exclusive_minimum=0
        )
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if (dc_id, bin_id) in self._bins:
            raise DomainError(
                "CONFLICT",
                "bin already exists: %s at dc %s" % (bin_id, dc_id),
            )
        record = {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "zone": zone,
            "capacity_each": capacity_each,
        }
        self._bins[(dc_id, bin_id)] = record
        self._dc_bin_ids.setdefault(dc_id, set()).add(bin_id)
        self._bin_dcs_by_bucket[dc_available_bucket(dc_id)] = dc_id
        return dict(record)

    def _put_away(self, request):
        dc_id = require_non_empty_str(request, "dc_id")
        bin_id = require_non_empty_str(request, "bin_id")
        sku_id = require_non_empty_str(request, "sku_id")
        quantity_each = require_strict_int(
            request, "quantity_each", exclusive_minimum=0
        )
        lot_id = None
        raw_lot_id = request.get("lot_id")
        if raw_lot_id is not None:
            lot_id = require_non_empty_str(request, "lot_id")

        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        bin_record = self._bins.get((dc_id, bin_id))
        if bin_record is None:
            raise DomainError(
                "NOT_FOUND", "unknown bin: %s at dc %s" % (bin_id, dc_id)
            )
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        if lot_id is not None:
            lot = self._lots.get(lot_id)
            if (
                lot is None
                or lot["dc_id"] != dc_id
                or lot["sku_id"] != sku_id
            ):
                raise DomainError("NOT_FOUND", "unknown lot: %s" % lot_id)

        bin_total = self._bin_total_quantity(dc_id, bin_id)
        if bin_total + quantity_each > bin_record["capacity_each"]:
            raise DomainError(
                "VALIDATION",
                "bin %s at dc %s has insufficient capacity: %d + %d > %d"
                % (
                    bin_id,
                    dc_id,
                    bin_total,
                    quantity_each,
                    bin_record["capacity_each"],
                ),
            )

        total_available = self._total_available_each_for(dc_id, sku_id)
        unassigned = total_available - self._assigned_each_for(dc_id, sku_id)
        if quantity_each > unassigned:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                "insufficient unassigned stock at dc %s for sku %s"
                % (dc_id, sku_id),
            )

        # All checks passed: apply the mutation atomically.
        holdings = self._bin_holdings.setdefault((dc_id, bin_id), {})
        holdings[sku_id] = holdings.get(sku_id, 0) + quantity_each

        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "bin_total_each": self._bin_total_quantity(dc_id, bin_id),
            "unassigned_each": total_available
            - self._assigned_each_for(dc_id, sku_id),
        }

    def _get_bin_balance(self, request):
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        dc_id = require_non_empty_str(request, "dc_id")
        bin_id = require_non_empty_str(request, "bin_id")
        sku_id = require_non_empty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        bin_record = self._bins.get((dc_id, bin_id))
        if bin_record is None:
            raise DomainError(
                "NOT_FOUND", "unknown bin: %s at dc %s" % (bin_id, dc_id)
            )
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        capacity_each = bin_record["capacity_each"]
        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "sku_id": sku_id,
            "quantity_each": self._bin_sku_quantity(dc_id, bin_id, sku_id),
            "capacity_each": capacity_each,
            "available_capacity_each": capacity_each
            - self._bin_total_quantity(dc_id, bin_id),
        }

    def _get_dc_bins_summary(self, request):
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        total_available_each = self._total_available_each_for(dc_id, sku_id)
        assigned_each = 0
        bins = []
        for bin_id in sorted(self._dc_bin_ids.get(dc_id, ())):
            quantity_each = self._bin_sku_quantity(dc_id, bin_id, sku_id)
            if quantity_each <= 0:
                continue
            assigned_each += quantity_each
            bins.append(
                {
                    "bin_id": bin_id,
                    "zone": self._bins[(dc_id, bin_id)]["zone"],
                    "quantity_each": quantity_each,
                }
            )
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_available_each": total_available_each,
            "assigned_each": assigned_each,
            "unassigned_each": total_available_each - assigned_each,
            "bins": bins,
        }

    # ------------------------------------------------------------------
    # Automated replenishment planning
    # ------------------------------------------------------------------
    def _set_replenishment_policy(self, request):
        """Configure the min/max/safety-stock policy for a (dc, sku) pair."""
        dc_id = require_non_empty_str(request, "dc_id")
        sku_id = require_non_empty_str(request, "sku_id")
        min_each = require_strict_int(request, "min_each", minimum=0)
        max_each = require_strict_int(request, "max_each", minimum=0)
        safety_stock_each = require_strict_int(
            request, "safety_stock_each", minimum=0
        )
        if min_each > max_each:
            raise DomainError(
                "INVALID_VALUE",
                "min_each (%d) must be <= max_each (%d)"
                % (min_each, max_each),
            )
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)

        policy = {
            "min_each": min_each,
            "max_each": max_each,
            "safety_stock_each": safety_stock_each,
        }
        self._replenishment_policies[(dc_id, sku_id)] = policy
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "min_each": min_each,
            "max_each": max_each,
            "safety_stock_each": safety_stock_each,
        }

    def _set_supplier_lead_time(self, request):
        """Configure the contracted lead time (days) for a (supplier, sku)."""
        supplier_id = require_non_empty_str(request, "supplier_id")
        sku_id = require_non_empty_str(request, "sku_id")
        lead_time_days = require_strict_int(
            request, "lead_time_days", exclusive_minimum=0
        )
        if supplier_id not in self._suppliers:
            raise DomainError(
                "NOT_FOUND", "unknown supplier: %s" % supplier_id
            )
        if sku_id not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_id)
        self._supplier_lead_times[(supplier_id, sku_id)] = lead_time_days
        return {
            "supplier_id": supplier_id,
            "sku_id": sku_id,
            "lead_time_days": lead_time_days,
        }

    def _replenishment_position_each(self, dc_id, sku_id):
        """Return the net inventory position (Each) for a (dc, sku) pair."""
        available = self._materialized_for(
            dc_available_bucket(dc_id), sku_id
        )
        staged = self._materialized_for(
            dc_outbound_staging_bucket(dc_id), sku_id
        )

        open_spo_remaining = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in SPO_INBOUND_STATUSES:
                continue
            open_spo_remaining += spo["ordered_each"] - spo["received_each"]

        inbound_transfer = 0
        for transfer in self._transfers.values():
            if transfer["to_dc_id"] != dc_id:
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            inbound_transfer += transfer["quantity_each"]
        for transfer in self._region_transfers.values():
            if transfer["to_dc_id"] != dc_id:
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            inbound_transfer += transfer["quantity_each"]

        backordered = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id or po["status"] != PO_STATUS_BACKORDERED:
                continue
            for line in po["lines"]:
                if line["sku_id"] == sku_id:
                    backordered += line["quantity_each"]

        return (
            available
            + open_spo_remaining
            + inbound_transfer
            + staged
            - backordered
        )

    def _replenishment_supplier_rank(self, sku_id, supplier_id):
        """Return the deterministic ranking key for one eligible supplier."""
        lead_time = self._supplier_lead_times.get((supplier_id, sku_id))
        if lead_time is None:
            lead_time = REPLENISHMENT_NO_LEAD_TIME
        usd_price = self._price_lists.get(
            (sku_id, supplier_id, BASE_CURRENCY)
        )
        if usd_price is None:
            usd_price = REPLENISHMENT_NO_PRICE
        return (lead_time, usd_price, supplier_id)

    def _replenishment_eligible_suppliers(self, sku):
        """Return the SKU's eligible suppliers (primary + vendor packs)."""
        sku_id = sku["sku_id"]
        supplier_ids = []
        primary = sku["supplier_id"]
        supplier_ids.append(primary)
        for pack_sku_id, supplier_id in self._vendor_packs:
            if pack_sku_id != sku_id or supplier_id == primary:
                continue
            supplier_ids.append(supplier_id)
        return supplier_ids

    def _run_replenishment(self, request):
        """Create replenishment SPOs for every policy configured at a DC."""
        dc_id = require_non_empty_str(request, "dc_id")
        as_of_date = self._resolve_as_of_date(request)
        if dc_id not in self._dcs:
            raise DomainError("NOT_FOUND", "unknown dc: %s" % dc_id)

        created_spos = []
        skipped_count = 0

        policy_skus = sorted(
            sku_id
            for (policy_dc_id, sku_id) in self._replenishment_policies
            if policy_dc_id == dc_id
        )
        for sku_id in policy_skus:
            sku = self._skus.get(sku_id)
            if sku is None:
                continue
            # Discontinued SKUs and frozen (dc, sku) pairs are silently
            # skipped: no SPO and no skipped_count increment.
            if sku_id in self._discontinued:
                continue
            if (dc_id, sku_id) in self._frozen:
                continue

            policy = self._replenishment_policies[(dc_id, sku_id)]
            min_each = policy["min_each"]
            max_each = policy["max_each"]
            safety_stock_each = policy["safety_stock_each"]

            # Idempotency: a run for this DC / date already produced an SPO
            # for this SKU. Skip creation and count it as skipped.
            spo_id = "%s-%s-%s-%s" % (
                REPLENISHMENT_SPO_PREFIX,
                dc_id,
                sku_id,
                as_of_date,
            )
            if spo_id in self._supplier_pos:
                skipped_count += 1
                continue

            position_each = self._replenishment_position_each(dc_id, sku_id)
            if position_each >= min_each + safety_stock_each:
                continue

            needed = (max_each + safety_stock_each) - position_each
            candidates = self._replenishment_eligible_suppliers(sku)
            candidates.sort(
                key=lambda supplier_id: self._replenishment_supplier_rank(
                    sku_id, supplier_id
                )
            )
            supplier_id = candidates[0]

            pack = self._resolve_pack(sku, supplier_id)
            units_per_case = pack["units_per_case"]
            moq = self._supplier_moq_for(sku_id, supplier_id)
            case_rounded = (
                (needed + units_per_case - 1) // units_per_case
            ) * units_per_case
            order_each = max(moq, case_rounded)

            self._supplier_pos[spo_id] = {
                "spo_id": spo_id,
                "supplier_id": supplier_id,
                "dc_id": dc_id,
                "sku_id": sku_id,
                "ordered_each": order_each,
                "received_each": 0,
                "status": SPO_STATUS_CREATED,
            }
            created_spos.append(
                {
                    "spo_id": spo_id,
                    "sku_id": sku_id,
                    "supplier_id": supplier_id,
                    "ordered_each": order_each,
                    "position_each": position_each,
                }
            )

        return {
            "dc_id": dc_id,
            "as_of_date": as_of_date,
            "created_spos": created_spos,
            "skipped_count": skipped_count,
        }

    # ------------------------------------------------------------------
    # Query & read-model API (read-only, keyset paginated)
    # ------------------------------------------------------------------
    @staticmethod
    def _optional_str_filter(request, key):
        """Return the stripped optional string filter ``request[key]``.

        Absent keys and explicit ``None`` both mean "no filter". Any other
        non-string value (or an empty string) is rejected.
        """
        if key not in request:
            return None
        value = request[key]
        if value is None:
            return None
        if type(value) is not str:
            raise DomainError(
                "INVALID_TYPE", "field '%s' must be a string" % key
            )
        stripped = value.strip()
        if not stripped:
            raise DomainError(
                "INVALID_VALUE",
                "field '%s' must be a non-empty string" % key,
            )
        return stripped

    @staticmethod
    def _optional_date_filter(request, key):
        """Return the optional strict ISO date filter ``request[key]``."""
        if key not in request:
            return None
        if request[key] is None:
            return None
        return require_iso_date(request, key)

    @staticmethod
    def _optional_limit(request):
        """Return the optional strict positive page size (default 50)."""
        if "limit" not in request or request["limit"] is None:
            return QUERY_DEFAULT_LIMIT
        return require_strict_int(request, "limit", minimum=1)

    @staticmethod
    def _optional_cursor(request):
        """Return the optional raw cursor string (or None)."""
        if "cursor" not in request or request["cursor"] is None:
            return None
        value = request["cursor"]
        if type(value) is not str:
            raise DomainError(
                "INVALID_TYPE", "field 'cursor' must be a string"
            )
        if not value or value.strip() != value:
            raise DomainError(
                "INVALID_VALUE", "malformed cursor: %r" % (value,)
            )
        return value

    @staticmethod
    def _parse_seq_cursor(cursor):
        """Parse a ledger cursor into a non-negative ``seq`` int (or None)."""
        if cursor is None:
            return None
        if _CURSOR_SEQ_RE.match(cursor) is None:
            raise DomainError(
                "INVALID_VALUE", "malformed cursor: %s" % cursor
            )
        return int(cursor)

    @staticmethod
    def _parse_total_cost_cursor(cursor):
        """Parse a ``"<total_cost>:<po_id>"`` cursor into a tuple (or None)."""
        if cursor is None:
            return None
        head, sep, tail = cursor.partition(":")
        if (
            sep != ":"
            or not tail
            or _CURSOR_INT_RE.match(head) is None
        ):
            raise DomainError(
                "INVALID_VALUE", "malformed cursor: %s" % cursor
            )
        return (int(head), tail)

    def _query_pos(self, request):
        """Filter, sort and keyset-paginate the store purchase orders."""
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        store_id = self._optional_str_filter(request, "store_id")
        dc_id = self._optional_str_filter(request, "dc_id")
        status = self._optional_str_filter(request, "status")

        sort_by = "po_id"
        if "sort_by" in request and request["sort_by"] is not None:
            raw_sort_by = request["sort_by"]
            if type(raw_sort_by) is not str:
                raise DomainError(
                    "INVALID_TYPE", "field 'sort_by' must be a string"
                )
            if raw_sort_by not in QUERY_POS_SORT_KEYS:
                raise DomainError(
                    "INVALID_VALUE",
                    "field 'sort_by' must be one of %s"
                    % ", ".join(QUERY_POS_SORT_KEYS),
                )
            sort_by = raw_sort_by

        limit = self._optional_limit(request)
        cursor = self._optional_cursor(request)

        if cursor is not None and sort_by == "total_cost":
            cursor_key = self._parse_total_cost_cursor(cursor)
        elif cursor is not None:
            cursor_key = cursor
        else:
            cursor_key = None

        def sort_key(po):
            if sort_by == "total_cost":
                return (po["total_cost"], po["po_id"])
            return po["po_id"]

        matched = []
        for po in self._pos.values():
            if store_id is not None and po["store_id"] != store_id:
                continue
            if dc_id is not None and po["dc_id"] != dc_id:
                continue
            if status is not None and po["status"] != status:
                continue
            matched.append(po)
        matched.sort(key=sort_key)

        # Keyset pagination: skip everything up to and including the cursor.
        start = len(matched)
        if cursor_key is None:
            start = 0
        else:
            for index, po in enumerate(matched):
                if sort_key(po) > cursor_key:
                    start = index
                    break

        page = matched[start : start + limit]
        has_more = len(matched) > start + limit
        next_cursor = None
        if has_more and page:
            last = page[-1]
            if sort_by == "total_cost":
                next_cursor = "%d:%s" % (last["total_cost"], last["po_id"])
            else:
                next_cursor = last["po_id"]

        return {
            "items": [self._copy_po(po) for po in page],
            "next_cursor": next_cursor,
            "total_matched": len(matched),
        }

    def _query_movements(self, request):
        """Filter and keyset-paginate the append-only stock ledger."""
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        sku_id = self._optional_str_filter(request, "sku_id")
        bucket = self._optional_str_filter(request, "bucket")
        # ``op`` is reserved for the request envelope, so the operation-name
        # filter is carried on ``cause_op``.
        cause_op = self._optional_str_filter(request, "cause_op")
        from_date = self._optional_date_filter(request, "from_date")
        to_date = self._optional_date_filter(request, "to_date")
        limit = self._optional_limit(request)
        cursor_seq = self._parse_seq_cursor(self._optional_cursor(request))
        date_filtered = from_date is not None or to_date is not None

        total_matched = 0
        page = []
        more_after_page = False
        for index, record in enumerate(self._movements):
            seq = index + 1
            movement_id, from_bucket, to_bucket, m_sku, quantity_each = record
            meta = self._movement_meta.get(movement_id) or {}
            occurred_at = meta.get("occurred_at")
            cause_ref = meta.get("cause_ref") or {}
            op_name = cause_ref.get("op")

            if sku_id is not None and m_sku != sku_id:
                continue
            if (
                bucket is not None
                and from_bucket != bucket
                and to_bucket != bucket
            ):
                continue
            if cause_op is not None and op_name != cause_op:
                continue
            if date_filtered:
                if occurred_at is None:
                    continue
                if from_date is not None and occurred_at < from_date:
                    continue
                if to_date is not None and occurred_at > to_date:
                    continue

            total_matched += 1
            if cursor_seq is not None and seq <= cursor_seq:
                continue
            if len(page) < limit:
                page.append(
                    {
                        "seq": seq,
                        "movement_id": movement_id,
                        "from_bucket": from_bucket,
                        "to_bucket": to_bucket,
                        "sku_id": m_sku,
                        "quantity_each": quantity_each,
                        "occurred_at": occurred_at,
                        "op": op_name,
                    }
                )
            else:
                more_after_page = True

        next_cursor = None
        if more_after_page and page:
            next_cursor = str(page[-1]["seq"])
        return {
            "items": page,
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    def _bucket_sku_balances(self):
        """Return ``{(bucket, sku_id): quantity_each}`` from the ledger.

        Mirrors ``self._ledger_balances``, which is maintained incrementally as
        movements are appended, so this is a shallow copy rather than a full
        ledger replay.
        """
        return dict(self._ledger_balances)

    @staticmethod
    def _sum_balances(balances, bucket, sku_ids):
        """Sum ``balances`` for one bucket across every sku in ``sku_ids``."""
        total = 0
        for sku_id in sku_ids:
            total += balances.get((bucket, sku_id), 0)
        return total

    def _inventory_summary(self, request):
        """Aggregate ledger balances along one inventory dimension."""
        # Read-only: every valid actor type (or no actor at all) may read it.
        self._parse_actor(request)
        group_by = require_non_empty_str(request, "group_by")
        if group_by not in INVENTORY_SUMMARY_GROUPS:
            raise DomainError(
                "INVALID_VALUE",
                "field 'group_by' must be one of %s"
                % ", ".join(INVENTORY_SUMMARY_GROUPS),
            )
        sku_filter = self._optional_str_filter(request, "sku_id")
        if sku_filter is not None and sku_filter not in self._skus:
            raise DomainError("NOT_FOUND", "unknown sku: %s" % sku_filter)

        balances = self._bucket_sku_balances()
        sku_ids = (
            [sku_filter] if sku_filter is not None else sorted(self._skus)
        )
        dc_ids = sorted(self._dcs)
        store_ids = sorted(self._stores)
        groups = []

        if group_by == "dc":
            for dc_id in dc_ids:
                groups.append(
                    {
                        "dc_id": dc_id,
                        "available_each": self._sum_balances(
                            balances, dc_available_bucket(dc_id), sku_ids
                        ),
                        "reserved_each": self._sum_balances(
                            balances, dc_reserved_bucket(dc_id), sku_ids
                        ),
                        "staged_each": self._sum_balances(
                            balances,
                            dc_outbound_staging_bucket(dc_id),
                            sku_ids,
                        ),
                        "quarantine_each": self._sum_balances(
                            balances, dc_quarantine_bucket(dc_id), sku_ids
                        ),
                    }
                )
        elif group_by == "region":
            regions = sorted(
                {dc["region"] for dc in self._dcs.values()}
            )
            for region in regions:
                region_dc_ids = [
                    dc_id
                    for dc_id in dc_ids
                    if self._dcs[dc_id]["region"] == region
                ]
                available = 0
                reserved = 0
                for dc_id in region_dc_ids:
                    available += self._sum_balances(
                        balances, dc_available_bucket(dc_id), sku_ids
                    )
                    reserved += self._sum_balances(
                        balances, dc_reserved_bucket(dc_id), sku_ids
                    )
                inbound = 0
                outbound = 0
                for transfer in self._region_transfers.values():
                    if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                        continue
                    if (
                        sku_filter is not None
                        and transfer["sku_id"] != sku_filter
                    ):
                        continue
                    if transfer["to_region"] == region:
                        inbound += transfer["quantity_each"]
                    if transfer["from_region"] == region:
                        outbound += transfer["quantity_each"]
                groups.append(
                    {
                        "region": region,
                        "available_each": available,
                        "reserved_each": reserved,
                        "in_transit_inbound_each": inbound,
                        "in_transit_outbound_each": outbound,
                    }
                )
        elif group_by == "sku":
            for sku_id in sku_ids:
                dc_available = 0
                dc_reserved = 0
                for dc_id in dc_ids:
                    dc_available += balances.get(
                        (dc_available_bucket(dc_id), sku_id), 0
                    )
                    dc_reserved += balances.get(
                        (dc_reserved_bucket(dc_id), sku_id), 0
                    )
                in_transit = balances.get((IN_TRANSIT, sku_id), 0)
                store_on_hand = 0
                for store_id in store_ids:
                    store_on_hand += balances.get(
                        (store_on_hand_bucket(store_id), sku_id), 0
                    )
                groups.append(
                    {
                        "sku_id": sku_id,
                        "dc_available_each": dc_available,
                        "dc_reserved_each": dc_reserved,
                        "in_transit_each": in_transit,
                        "store_on_hand_each": store_on_hand,
                    }
                )
        else:
            for lot_id in sorted(self._lots):
                lot = self._lots[lot_id]
                if sku_filter is not None and lot["sku_id"] != sku_filter:
                    continue
                groups.append(
                    {
                        "lot_id": lot["lot_id"],
                        "dc_id": lot["dc_id"],
                        "sku_id": lot["sku_id"],
                        "status": lot["status"],
                        "available_each": lot["available_each"],
                        "reserved_each": lot["reserved_each"],
                        "in_transit_each": lot["in_transit_each"],
                        "quarantined_each": lot["quarantined_each"],
                        "expired_each": lot["expired_each"],
                    }
                )

        return {"group_by": group_by, "groups": groups}

    # ------------------------------------------------------------------
    # Full state checkpoint & restore
    # ------------------------------------------------------------------
    # Instance attributes that are never captured inside (nor replaced by) a
    # checkpoint snapshot: the dispatch table holds bound methods, the
    # checkpoint registry must survive a restore, and the per-request active
    # context is transient bookkeeping owned by ``handle``.
    _CHECKPOINT_EXCLUDED_ATTRS = frozenset(
        (
            "_handlers",
            "_checkpoints",
            "_active_op",
            "_active_occurred_at",
        )
    )

    def _state_snapshot(self):
        """Return a deep, fully isolated copy of all observable state.

        Every state attribute is copied in a single ``deepcopy`` pass so that
        internal aliasing between attributes (for example the append-only
        movement list and its id index) is preserved inside the snapshot.
        """
        raw = {}
        for name, value in self.__dict__.items():
            if name in self._CHECKPOINT_EXCLUDED_ATTRS:
                continue
            raw[name] = value
        return copy.deepcopy(raw)

    def _apply_state_snapshot(self, snapshot):
        """Replace live state with a fresh deep copy of ``snapshot``.

        The saved snapshot is never mutated, so it can be restored repeatedly
        and always yields an identical replay. Excluded attributes (dispatch
        table, checkpoint registry, transient request context) are preserved
        as-is, and any live attribute absent from the snapshot is dropped so
        no state can leak across a restore.
        """
        restored = copy.deepcopy(snapshot)
        preserved = {}
        for name in self._CHECKPOINT_EXCLUDED_ATTRS:
            if name in self.__dict__:
                preserved[name] = self.__dict__[name]
        for name in list(self.__dict__):
            if name not in restored and name not in preserved:
                del self.__dict__[name]
        self.__dict__.update(restored)
        self.__dict__.update(preserved)

    def _checkpoint_summary(self, checkpoint_id):
        """Return the public create/restore response payload."""
        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": len(self._movements),
            "outbox_last_seq": self._outbox_seq,
        }

    def _create_checkpoint(self, request):
        checkpoint_id = require_non_empty_str(request, "checkpoint_id")
        if checkpoint_id in self._checkpoints:
            raise DomainError(
                "DUPLICATE_ID", "checkpoint already exists: %s" % checkpoint_id
            )
        self._checkpoints[checkpoint_id] = self._state_snapshot()
        return self._checkpoint_summary(checkpoint_id)

    def _restore_checkpoint(self, request):
        checkpoint_id = require_non_empty_str(request, "checkpoint_id")
        snapshot = self._checkpoints.get(checkpoint_id)
        if snapshot is None:
            raise DomainError(
                "NOT_FOUND", "unknown checkpoint: %s" % checkpoint_id
            )
        self._apply_state_snapshot(snapshot)
        return self._checkpoint_summary(checkpoint_id)
