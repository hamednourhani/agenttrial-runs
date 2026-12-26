"""In-memory B2B retail system.

Implements:
  * core master data (suppliers, DCs, stores, SKUs) and strict integral UOM conversion
  * an append-only double-entry stock ledger
  * store replenishment PO submission (credit checks, atomic single-DC reservation)
  * inbound supplier POs (EDI 855 acknowledgment) and DC dock receiving (GRN)
  * idempotent WMS dispatch event ingestion
  * idempotent store receipt ingestion (order-independent with dispatch)
  * store receipt discrepancy recording and reverse logistics (RMA)
  * inter-DC stock transfers through an explicit IN_TRANSIT_INTER_DC bucket
  * priority fair-share (tier-weighted) allocation under scarcity
  * batch & FEFO lot management (lot receiving, FEFO reservation, expiry)
  * cross-echelon available-to-promise (ATP) query
  * dock-to-staging cross-docking of inbound supplier goods onto backorders
  * pre-dispatch PO cancellation, decrease-only PO amendment and fair-share
    allocation release (with full stock, lot and credit restoration)
  * a deterministic, monotonic business clock with optional reservation
    time-to-live (ttl_days) and automatic expiry on clock advance
  * cross-cutting actor authorization on every mutating operation
  * vendor-managed inventory (VMI) configuration, store consumption reporting
    and consumption-capped VMI replenishment
  * per-(store, supplier) store credit buckets with explicit limit overrides
    (defaulting to the store's registered credit_limit)
  * an append-only, gap-free event outbox covering every state- and
    money-changing transition, plus a read-side settlement summary per store
  * physical cycle count reconciliation (available stock, active lots and,
    when losses exceed available stock, the newest active reservations)
  * business-time (`occurred_at`) and causal (`cause_ref`) metadata on every
    ledger movement, with point-in-time balance and movement lineage queries
  * regional partitioning (optional store region assignment, region-aware PO
    routing and DC restriction, same-region-only inter-DC transfers), two-phase
    inter-region transfers through an explicit IN_TRANSIT_REGION bucket and a
    per-region stock summary
  * idempotency hardening on event ingestion: conflicting replays of a seen
    `event_id` / `idempotency_key` are rejected with IDEMPOTENCY_CONFLICT
  * a canonical public error code set (VALIDATION, NOT_FOUND, CONFLICT,
    INSUFFICIENT_STOCK, INSUFFICIENT_CREDIT, FROZEN, FORBIDDEN, INVALID_STATE,
    IDEMPOTENCY_CONFLICT) used by every rejection
  * deterministic seeded batch execution (`submit_batch`): a validated batch
    of inner requests applied in a Fisher-Yates permutation driven by a
    31-bit LCG
  * pluggable allocation policies (`ALL_OR_NOTHING`, `SPLIT_ALLOWED`,
    `FEFO_STRICT`) settable per scope ("GLOBAL" or "DC:<dc_id>"), a unified
    `place_order` entry point dispatching on the resolved policy, and
    consumption-weighted fair-share allocation
    (`PROPORTIONAL_TO_CONSUMPTION`)
  * SKU lifecycle: discontinuation with an optional replacement sku, ordered
    substitution priority lists, substitute-aware `submit_po` reservation and
    substitute-inclusive available-to-promise
  * multi-currency price lists and FX rates: per-store currency
    (`set_store_currency`), parts-per-million FX rates with effective dates
    (`set_fx_rate`), per-(sku, supplier, currency) price lists
    (`register_price_list`), optional PO unit prices resolved from the price
    list, base-currency (USD) PO costing, supplier credit and settlement
    accruals, FX-locked per-PO pricing (`get_po_pricing`) and FX-locked
    refunds on cancellation, expiry, amendment and recall backordering
  * a bins & zones sub-ledger inside DC available stock: named bin
    registration (`register_bin`), deterministic put-away of unassigned
    available stock (`put_away`), bin balance / remaining capacity
    (`get_bin_balance`), per-DC bin summaries (`get_dc_bins_summary`) and
    deterministic consumption of named bins (ascending bin_id) whenever DC
    available stock is deducted
  * a query & read-model API: keyset-paginated purchase order queries
    (`query_pos`), ledger movement queries (`query_movements`) and
    multi-dimensional inventory summaries (`inventory_summary`), all
    deterministic and read-only
  * a scale & performance budget: O(1) `get_balance` / `get_system_stats`,
    `(bucket, sku)`-indexed `get_balance_as_of`, page-slicing ledger export
    (`export_ledger_paged`) and a `(bucket, sku)`/cause index over the ledger
  * automated replenishment planning: per-(DC, SKU) min/max/safety-stock
    policies (`set_replenishment_policy`), per-(supplier, SKU) contracted
    lead times (`set_supplier_lead_time`) and a deterministic replenishment
    run (`run_replenishment`) computing the net inventory position, ranking
    eligible suppliers by (lead time, USD price list price, supplier_id),
    rounding up to supplier cases under the MOQ and creating idempotent
    `REPL-<dc>-<sku>-<date>` supplier POs
  * full-state checkpoint / restore (`create_checkpoint`, `restore_checkpoint`)
    capturing an isolated deep snapshot of every observable state attribute and
    a canonical read-only state digest (`get_state_digest`)
"""

import copy
import datetime
import math
import re

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
UNITS = ("EACH", "CASE", "PALLET")
ENTITY_TYPES = ("supplier", "dc", "store", "sku")

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"
EXTERNAL_ADJUSTMENT = "EXTERNAL_ADJUSTMENT"

ISO_DATE_PATTERN = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"

# Lot lifecycle statuses (lot identity tracking).
LOT_STATUS_ACTIVE = "ACTIVE"
LOT_STATUS_RECALLED = "RECALLED"

# Prefix of the RMA auto-created for store-held recalled lot stock.
RECALL_RMA_PREFIX = "RCL"

TIER_WEIGHTS = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

# Pluggable allocation policies (dispatched by `place_order`).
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

# Fair-share allocation weighting policies (`allocate_fair_share`).
FAIR_SHARE_POLICY_TIER_WEIGHTED = "TIER_WEIGHTED"
FAIR_SHARE_POLICY_PROPORTIONAL = "PROPORTIONAL_TO_CONSUMPTION"
FAIR_SHARE_POLICIES = (
    FAIR_SHARE_POLICY_TIER_WEIGHTED,
    FAIR_SHARE_POLICY_PROPORTIONAL,
)
DEFAULT_FAIR_SHARE_POLICY = FAIR_SHARE_POLICY_TIER_WEIGHTED

# Monetary base currency of the system (credit limits, credit usage, PO
# `total_cost`, refunds and settlement all accrue in this currency).
BASE_CURRENCY = "USD"

# FX rates are registered in parts per million: 1_000_000 means 1.0.
FX_PPM = 1000000
FX_IDENTITY_PPM = 1000000


def _currency_scale_key(entry):
    """Sort key selecting the most recent rate registration."""
    return entry["seq"]


PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"
PO_STATUS_SHORT_PICKED = "SHORT_PICKED"

# Pre-dispatch cancellation is only possible for these PO states.
PO_CANCELLABLE_STATUSES = (
    PO_STATUS_RESERVED,
    PO_STATUS_STAGED,
    PO_STATUS_BACKORDERED,
    PO_STATUS_SPLIT,
    PO_STATUS_PARTIALLY_CANCELLED,
)

# Fair-share allocation lifecycle states.
ALLOC_STATUS_ACTIVE = "ACTIVE"
ALLOC_STATUS_RELEASED = "RELEASED"
ALLOC_STATUS_EXPIRED = "EXPIRED"

SKU_STATUS_ACTIVE = "ACTIVE"
SKU_STATUS_DISCONTINUED = "DISCONTINUED"

RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
DISPOSITIONS = (DISPOSITION_RESTOCK, DISPOSITION_RETURN_TO_VENDOR)

SPO_STATUS_CREATED = "CREATED"
SPO_STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
SPO_STATUS_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SPO_STATUS_RECEIVED = "RECEIVED"

INBOUND_SPO_STATUSES = (
    SPO_STATUS_CREATED,
    SPO_STATUS_ACKNOWLEDGED,
    SPO_STATUS_PARTIALLY_RECEIVED,
)

# Outbox event types.
EVENT_PO_RESERVED = "PO_RESERVED"
EVENT_PO_STAGED = "PO_STAGED"
EVENT_PO_CANCELLED = "PO_CANCELLED"
EVENT_PO_AMENDED = "PO_AMENDED"
EVENT_PO_EXPIRED = "PO_EXPIRED"
EVENT_PO_DISPATCHED = "PO_DISPATCHED"
EVENT_GOODS_RECEIVED = "GOODS_RECEIVED"
EVENT_DISCREPANCY_RECORDED = "DISCREPANCY_RECORDED"
EVENT_RMA_CREATED = "RMA_CREATED"
EVENT_RMA_DISPOSED = "RMA_DISPOSED"
EVENT_SPO_RECEIVED = "SPO_RECEIVED"
EVENT_CYCLE_COUNT_ADJUSTED = "CYCLE_COUNT_ADJUSTED"
EVENT_LOT_RECALLED = "LOT_RECALLED"

OUTBOX_DEFAULT_LIMIT = 100

# --------------------------------------------------------------------------- #
# Query & read-model API (task 22)
# --------------------------------------------------------------------------- #

# Accepted `sort_by` values of `query_pos` (ascending, tie-broken by po_id).
QUERY_POS_SORT_BY = ("po_id", "total_cost")
QUERY_POS_DEFAULT_SORT_BY = "po_id"

# Default page size of the keyset-paginated read-model queries.
QUERY_DEFAULT_LIMIT = 50

# Accepted `group_by` values of `inventory_summary`.
SUMMARY_GROUP_BY = ("dc", "region", "sku", "lot")

# Strict unsigned-integer string (used by sequence cursors).
UINT_PATTERN = re.compile(r"\A[0-9]+\Z")

# --------------------------------------------------------------------------- #
# Actor authorization
# --------------------------------------------------------------------------- #

ACTOR_TYPE_STORE = "STORE"
ACTOR_TYPE_SUPPLIER = "SUPPLIER"
ACTOR_TYPE_WMS = "WMS"
ACTOR_TYPE_ADMIN = "ADMIN"
ACTOR_TYPE_SYSTEM = "SYSTEM"

ACTOR_TYPES = (
    ACTOR_TYPE_STORE,
    ACTOR_TYPE_SUPPLIER,
    ACTOR_TYPE_WMS,
    ACTOR_TYPE_ADMIN,
    ACTOR_TYPE_SYSTEM,
)

# The default actor (used when "actor" is omitted or None).
DEFAULT_ACTOR_TYPE = ACTOR_TYPE_SYSTEM
DEFAULT_ACTOR_ID = "SYSTEM"

# Read-only operations are never gated by actor authorization.
READ_ONLY_OPS = frozenset(
    [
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
        "get_movement_meta",
        "get_balance_as_of",
        "trace_movement",
        "get_region_summary",
        "get_allocation_policy",
        "get_substitutable_atp",
        "get_lot_trace",
        "get_po_pricing",
        "get_bin_balance",
        "get_dc_bins_summary",
        "query_pos",
        "query_movements",
        "inventory_summary",
        "get_system_stats",
        "export_ledger_paged",
        "get_state_digest",
    ]
)

# Mutating operations a WMS actor is permitted to perform.
WMS_PERMITTED_OPS = frozenset(
    [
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
    ]
)

# Mutating operations a STORE actor is permitted to perform, mapped to how the
# target store_id is resolved: (source, request_field).
STORE_PERMITTED_OPS = {
    "submit_po": ("request", "store_id"),
    "reserve_fefo_po": ("request", "store_id"),
    "cancel_po": ("po", None),
    "amend_po": ("po", None),
    "ingest_store_receipt": ("po", None),
    "create_rma": ("request", "store_id"),
    "report_store_consumption": ("request", "store_id"),
    "place_order": ("request", "store_id"),
}

# Mutating operations a SUPPLIER actor is permitted to perform, mapped to how
# the target supplier_id is resolved: (source, request_field).
SUPPLIER_PERMITTED_OPS = {
    "create_supplier_po": ("request", "supplier_id"),
    "acknowledge_supplier_po": ("spo", None),
    "receive_supplier_goods": ("spo", None),
    "receive_cross_dock": ("spo", None),
    "vmi_replenish": ("request", "supplier_id"),
}

# Trailing consumption window (inclusive of `as_of_date`) for VMI replenishment.
VMI_CONSUMPTION_WINDOW_DAYS = 7


def dc_available(dc_id):
    return "DC:%s:AVAILABLE" % (dc_id,)


def dc_reserved(dc_id):
    return "DC:%s:RESERVED" % (dc_id,)


def dc_quarantine(dc_id):
    return "DC:%s:QUARANTINE" % (dc_id,)


def dc_inbound_dock(dc_id):
    return "DC:%s:INBOUND_DOCK" % (dc_id,)


def dc_outbound_staging(dc_id):
    return "DC:%s:OUTBOUND_STAGING" % (dc_id,)


def store_on_hand(store_id):
    return "STORE:%s:ON_HAND" % (store_id,)


def region_in_transit(from_dc_id, to_dc_id):
    return "IN_TRANSIT_REGION:%s:%s" % (from_dc_id, to_dc_id)


def vendor_credit(supplier_id):
    return "VENDOR_CREDIT:%s" % (supplier_id,)


# --------------------------------------------------------------------------- #
# Errors and validation helpers
# --------------------------------------------------------------------------- #

# The canonical public error code set. Every rejection returned by
# `handle()` uses exactly one of these codes.
ERROR_VALIDATION = "VALIDATION"
ERROR_NOT_FOUND = "NOT_FOUND"
ERROR_CONFLICT = "CONFLICT"
ERROR_INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
ERROR_INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT"
ERROR_FROZEN = "FROZEN"
ERROR_FORBIDDEN = "FORBIDDEN"
ERROR_INVALID_STATE = "INVALID_STATE"
ERROR_IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

CANONICAL_ERROR_CODES = frozenset(
    [
        ERROR_VALIDATION,
        ERROR_NOT_FOUND,
        ERROR_CONFLICT,
        ERROR_INSUFFICIENT_STOCK,
        ERROR_INSUFFICIENT_CREDIT,
        ERROR_FROZEN,
        ERROR_FORBIDDEN,
        ERROR_INVALID_STATE,
        ERROR_IDEMPOTENCY_CONFLICT,
    ]
)

# Internal (domain specific) rejection codes mapped onto the canonical set.
_ERROR_CODE_ALIASES = {
    # VALIDATION: malformed requests, bad field values, rule violations and
    # location / sku / shipment mismatches.
    "INVALID_REQUEST": ERROR_VALIDATION,
    "INVALID_INTEGER": ERROR_VALIDATION,
    "INVALID_UNIT": ERROR_VALIDATION,
    "INVALID_DATE": ERROR_VALIDATION,
    "INVALID_ACTOR": ERROR_VALIDATION,
    "INVALID_TIER": ERROR_VALIDATION,
    "INVALID_ENTITY_TYPE": ERROR_VALIDATION,
    "INVALID_LINES": ERROR_VALIDATION,
    "INVALID_REQUESTS": ERROR_VALIDATION,
    "INVALID_DISPOSITION": ERROR_VALIDATION,
    "UNKNOWN_OPERATION": ERROR_VALIDATION,
    "ORDER_MULTIPLE_VIOLATION": ERROR_VALIDATION,
    "MOQ_VIOLATION": ERROR_VALIDATION,
    "CASE_MULTIPLE_VIOLATION": ERROR_VALIDATION,
    "SUPPLIER_MISMATCH": ERROR_VALIDATION,
    "VMI_CAP_EXCEEDED": ERROR_VALIDATION,
    "PO_MISMATCH": ERROR_VALIDATION,
    "LINE_MISMATCH": ERROR_VALIDATION,
    "SKU_NOT_IN_PO": ERROR_VALIDATION,
    "SHIPMENT_MISMATCH": ERROR_VALIDATION,
    "CLOCK_NOT_SET": ERROR_VALIDATION,
    "NO_DC_AFFINITY": ERROR_VALIDATION,
    "REGION_MISMATCH": ERROR_VALIDATION,
    "NO_ELIGIBLE_DC_IN_REGION": ERROR_VALIDATION,
    "SEQ_OUT_OF_RANGE": ERROR_VALIDATION,
    # NOT_FOUND: referenced entities / configurations that do not exist.
    "DC_NOT_FOUND": ERROR_NOT_FOUND,
    "STORE_NOT_FOUND": ERROR_NOT_FOUND,
    "SKU_NOT_FOUND": ERROR_NOT_FOUND,
    "SUPPLIER_NOT_FOUND": ERROR_NOT_FOUND,
    "PO_NOT_FOUND": ERROR_NOT_FOUND,
    "SPO_NOT_FOUND": ERROR_NOT_FOUND,
    "TRANSFER_NOT_FOUND": ERROR_NOT_FOUND,
    "ALLOCATION_NOT_FOUND": ERROR_NOT_FOUND,
    "RMA_NOT_FOUND": ERROR_NOT_FOUND,
    "MOVEMENT_NOT_FOUND": ERROR_NOT_FOUND,
    "VMI_CONFIG_NOT_FOUND": ERROR_NOT_FOUND,
    "LOT_NOT_FOUND": ERROR_NOT_FOUND,
    "FX_RATE_NOT_FOUND": ERROR_NOT_FOUND,
    "PRICE_NOT_FOUND": ERROR_NOT_FOUND,
    "CHECKPOINT_NOT_FOUND": ERROR_NOT_FOUND,
    # CONFLICT: duplicate identifiers for new records.
    "DUPLICATE_ID": ERROR_CONFLICT,
    "DUPLICATE_MOVEMENT_ID": ERROR_CONFLICT,
    "DUPLICATE_CHECKPOINT": ERROR_CONFLICT,
    # INSUFFICIENT_STOCK: unavailable stock or eligible FEFO lots.
    "INSUFFICIENT_AVAILABILITY": ERROR_INSUFFICIENT_STOCK,
    "NO_ELIGIBLE_DC": ERROR_INSUFFICIENT_STOCK,
    # INSUFFICIENT_CREDIT: store-supplier credit limit exceeded.
    "CREDIT_LIMIT_EXCEEDED": ERROR_INSUFFICIENT_CREDIT,
    # FROZEN: un-reconciled projection drift freeze.
    "LOCATION_FROZEN": ERROR_FROZEN,
    # INVALID_STATE: entity exists but cannot perform the transition.
    "OVER_RECEIPT": ERROR_INVALID_STATE,
    "OVER_FULFILL": ERROR_INVALID_STATE,
    "SAME_REGION": ERROR_INVALID_STATE,
    "TRANSFER_REGION_MISMATCH": ERROR_INVALID_STATE,
}


def canonical_error_code(code):
    """Resolve an internal rejection code to a canonical error code."""
    if code in CANONICAL_ERROR_CODES:
        return code
    mapped = _ERROR_CODE_ALIASES.get(code)
    if mapped is not None:
        return mapped
    return ERROR_VALIDATION


class ApiError(Exception):
    """Raised internally to signal a rejected request.

    The public `code` is always one of the canonical error codes.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = canonical_error_code(code)
        self.message = message


def _require_mapping(request, label="request"):
    if not isinstance(request, dict):
        raise ApiError("INVALID_REQUEST", "%s must be an object" % (label,))


def _req_str(request, key):
    """Require a non-empty string (after stripping whitespace)."""
    value = request.get(key)
    if not isinstance(value, str):
        raise ApiError("INVALID_REQUEST", "%s must be a non-empty string" % (key,))
    stripped = value.strip()
    if not stripped:
        raise ApiError("INVALID_REQUEST", "%s must be a non-empty string" % (key,))
    return stripped


def _req_positive_int(request, key):
    """Require a strict Python int (bool/float/str rejected) strictly greater than 0."""
    value = request.get(key)
    if type(value) is not int:
        raise ApiError("INVALID_INTEGER", "%s must be an integer" % (key,))
    if value <= 0:
        raise ApiError("INVALID_INTEGER", "%s must be greater than 0" % (key,))
    return value


def _req_non_negative_int(request, key):
    """Require a strict Python int (bool/float/str rejected) greater or equal to 0."""
    value = request.get(key)
    if type(value) is not int:
        raise ApiError("INVALID_INTEGER", "%s must be an integer" % (key,))
    if value < 0:
        raise ApiError("INVALID_INTEGER", "%s must be greater than or equal to 0" % (key,))
    return value


def _req_strict_int(request, key):
    """Require a strict Python int (bool/float/str rejected)."""
    value = request.get(key)
    if type(value) is not int:
        raise ApiError("INVALID_INTEGER", "%s must be an integer" % (key,))
    return value


def _optional_strict_int(request, key, default, minimum):
    """Resolve an optional strict integral field with a minimum value."""
    if key not in request:
        return default
    value = request.get(key)
    if type(value) is not int:
        raise ApiError("INVALID_INTEGER", "%s must be an integer" % (key,))
    if value < minimum:
        raise ApiError(
            "INVALID_INTEGER",
            "%s must be greater than or equal to %d" % (key, minimum),
        )
    return value


def _req_unit(request):
    unit = request.get("unit")
    if not isinstance(unit, str) or unit not in UNITS:
        raise ApiError("INVALID_UNIT", "unit must be one of EACH, CASE, PALLET")
    return unit


def _parse_iso_date(value, key):
    """Validate a strict 10-character ISO calendar date ("YYYY-MM-DD")."""
    if not isinstance(value, str):
        raise ApiError(
            "INVALID_DATE", "%s must be a YYYY-MM-DD date string" % (key,)
        )
    if len(value) != 10 or ISO_DATE_PATTERN.match(value) is None:
        raise ApiError(
            "INVALID_DATE", "%s must be a YYYY-MM-DD date string" % (key,)
        )
    year = int(value[0:4])
    month = int(value[5:7])
    day = int(value[8:10])
    try:
        datetime.date(year, month, day)
    except ValueError:
        raise ApiError(
            "INVALID_DATE", "%s is not a valid calendar date" % (key,)
        )
    return value


def _req_date(request, key):
    """Require a strict ISO calendar date field."""
    if key not in request:
        raise ApiError("INVALID_REQUEST", "%s is required" % (key,))
    return _parse_iso_date(request.get(key), key)


def _to_each(sku, quantity, unit):
    """Convert an integral quantity in `unit` into integral EACH units."""
    return _to_each_with_pack(
        quantity, unit, sku["units_per_case"], sku["cases_per_pallet"]
    )


def _to_each_with_pack(quantity, unit, units_per_case, cases_per_pallet):
    """Convert an integral quantity using an explicit pack configuration."""
    if unit == "EACH":
        return quantity
    if unit == "CASE":
        return quantity * units_per_case
    return quantity * cases_per_pallet * units_per_case


def _optional_supplier_id(request, key="supplier_id"):
    """Return an optional supplier_id override; None when omitted or None."""
    if key not in request:
        return None
    value = request.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError("INVALID_REQUEST", "%s must be a non-empty string" % (key,))
    stripped = value.strip()
    if not stripped:
        raise ApiError("INVALID_REQUEST", "%s must be a non-empty string" % (key,))
    return stripped


def _optional_allow_cross_region(request):
    """Resolve the optional `allow_cross_region` flag of a request.

    Defaults to False when omitted; any non-boolean value is rejected.
    """
    if "allow_cross_region" not in request:
        return False
    value = request.get("allow_cross_region")
    if type(value) is not bool:
        raise ApiError("INVALID_REQUEST", "allow_cross_region must be a boolean")
    return value


def _parse_actor(request):
    """Resolve and validate the optional `actor` of a request.

    When `actor` is omitted or None it defaults to the SYSTEM actor, which
    preserves full backward compatibility.
    """
    raw = request.get("actor") if "actor" in request else None
    if raw is None:
        return {"type": DEFAULT_ACTOR_TYPE, "id": DEFAULT_ACTOR_ID}
    if not isinstance(raw, dict):
        raise ApiError("INVALID_ACTOR", "actor must be an object")
    actor_type = raw.get("type")
    if not isinstance(actor_type, str) or actor_type not in ACTOR_TYPES:
        raise ApiError(
            "INVALID_ACTOR",
            "actor.type must be one of STORE, SUPPLIER, WMS, ADMIN, SYSTEM",
        )
    actor_id = raw.get("id")
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise ApiError("INVALID_ACTOR", "actor.id must be a non-empty string")
    return {"type": actor_type, "id": actor_id.strip()}


def _iso_date_to_date(value):
    return datetime.date(
        int(value[0:4]), int(value[5:7]), int(value[8:10])
    )


# --------------------------------------------------------------------------- #
# System
# --------------------------------------------------------------------------- #


class B2BRetailSystem:
    """A fresh, isolated in-memory B2B retail system."""

    def __init__(self):
        # Master data
        self._suppliers = {}
        self._dcs = {}
        self._stores = {}
        self._skus = {}

        # Per-supplier store credit buckets keyed by (store_id, supplier_id).
        # `_supplier_credit_limits` holds explicit overrides; otherwise the
        # store's registered credit_limit applies.
        self._credit_used = {}
        self._supplier_credit_limits = {}

        # Append-only ledger
        self._movements = []
        self._movement_ids = set()
        self._movement_by_id = {}
        self._balances = {}
        # Secondary indexes over the append-only ledger, both kept in
        # ascending sequence order:
        #   * (bucket, sku_id) -> movements touching that bucket/sku pair
        #   * cause entity id  -> movements produced by that entity
        # They keep `get_balance_as_of` and `trace_movement` proportional to
        # the relevant slice of the ledger instead of the whole ledger.
        self._movements_by_bucket_sku = {}
        self._movements_by_cause = {}

        # Per-request context used to stamp ledger movement metadata
        # (business-time `occurred_at` and the causal `cause_ref`).
        self._current_op = None
        self._current_occurred_at = None

        # Store replenishment POs
        self._pos = {}

        # Reconciliation freeze state and store-to-DC affinity routing
        self._frozen = set()
        self._store_dc_priority = {}

        # Regional partitioning: optional store region assignment and the
        # two-phase inter-region transfer records.
        self._store_regions = {}
        self._region_transfers = {}

        # Supplier POs and dock receiving
        self._supplier_pos = {}
        self._grn_ids = set()

        # WMS dispatch idempotency caches
        self._dispatch_by_event = {}
        self._dispatch_by_idem = {}

        # Store receipt ingestion (idempotency caches, pending receipts, PO shipments)
        self._receipt_by_event = {}
        self._receipt_by_idem = {}
        self._pending_receipts = {}
        self._po_shipment_ids = {}

        # Store receipt discrepancies and RMA reverse logistics
        self._discrepancy_receipt_ids = set()
        self._rmas = {}

        # Inter-DC stock transfers
        self._transfers = {}

        # Priority fair-share allocations
        self._allocations = {}

        # Lot-level expiry tracking (FEFO)
        self._lots = {}

        # Vendor-specific pack configurations keyed by (sku_id, supplier_id)
        self._vendor_packs = {}

        # Order rules: per-SKU order multiple and per-(sku, supplier) MOQ
        self._sku_order_multiple = {}
        self._supplier_moq = {}

        # Unit prices of store POs (kept out of the PO payload shape)
        self._po_unit_price = {}

        # Multi-currency support: per-store currency (defaults to the base
        # currency), registered FX rates (parts per million) and price lists
        # keyed by (sku_id, supplier_id, currency).
        self._store_currencies = {}
        self._fx_rates = {}
        self._fx_rate_seq = 0
        self._price_lists = {}

        # Per-PO FX pricing metadata (po_id -> pricing record) exposed by
        # `get_po_pricing`, plus the per-(sku, supplier) unit prices charged
        # for each PO so refunds stay FX-locked.
        self._po_pricing = {}
        self._po_line_prices = {}

        # Supplier attribution of PO lines, kept out of the PO payload shape:
        # po_id -> [{"sku_id", "supplier_id", "quantity_each"}]
        self._po_line_breakdown = {}

        # Per-supplier credit actually charged for a PO
        # (po_id -> {supplier_id: amount}).
        self._po_credit_charges = {}

        # Number of partial cross-dock children created per target PO
        self._cross_dock_partial_counts = {}

        # Split-PO parent links (child po_id -> root po_id)
        self._po_parent = {}

        # PO reservation lifetime metadata (po_id -> "YYYY-MM-DD" expiry date)
        self._po_expires_at = {}

        # FEFO lot allocations held by a PO (po_id -> [ {lot_id, quantity_each} ])
        self._po_lot_allocations = {}

        # POs created through FEFO lot reservation (cannot be amended)
        self._fefo_po_ids = set()

        # Pre-dispatch cancellation reasons (po_id -> reason)
        self._po_cancel_reason = {}

        # Deterministic, monotonic business clock ("YYYY-MM-DD" or None)
        self._clock = None

        # Vendor-managed inventory: configs keyed by (supplier, store, sku)
        # and per-day store consumption keyed by (store, sku, "YYYY-MM-DD").
        self._vmi_configs = {}
        self._store_consumption = {}

        # Append-only, gap-free event outbox and its acknowledgement cursor.
        self._outbox = []
        self._outbox_acked_seq = 0

        # Physical cycle counts (count_id -> submitted reconciliation record)
        self._cycle_counts = {}

        # Pluggable allocation policies keyed by scope ("GLOBAL" / "DC:<id>").
        # A DC-level entry overrides the global policy.
        self._allocation_policies = {
            POLICY_SCOPE_GLOBAL: DEFAULT_ALLOCATION_POLICY
        }

        # Batch ids already submitted through `submit_batch`.
        self._batch_ids = set()

        # SKU lifecycle: discontinued skus mapped to their optional replacement
        # sku id (None when no replacement was declared).
        self._sku_discontinued = {}

        # Ordered substitution priority lists: sku_id -> [{"sku_id", "ratio"}].
        self._substitutions = {}

        # Bins & zones sub-ledger inside DC available stock.
        # `_bins` is keyed by (dc_id, bin_id); `_dc_bins` indexes the same
        # records per dc_id (bin_id -> record); `_bin_stock` holds the
        # per-(dc_id, bin_id) {sku_id: quantity_each} allocation (only
        # positive quantities are kept).
        self._bins = {}
        self._dc_bins = {}
        self._bin_stock = {}

        # Automated replenishment planning: per-(dc, sku) replenishment
        # policies, per-(supplier, sku) contracted lead times (in days) and the
        # deterministic supplier PO id prefix used by `run_replenishment`.
        self._replenishment_policies = {}
        self._supplier_lead_times = {}

        # Full-state checkpoints (checkpoint_id -> isolated deep snapshot of
        # every other attribute). The registry itself is never part of a
        # snapshot, so saved checkpoints survive any restore.
        self._checkpoints = {}

    # ------------------------------------------------------------------ #
    # Entry point
    # ------------------------------------------------------------------ #

    def handle(self, request):
        try:
            _require_mapping(request)
            op = request.get("op")
            if not isinstance(op, str):
                raise ApiError("INVALID_REQUEST", "op must be a string")
            handler = self._handlers().get(op)
            if handler is None:
                raise ApiError("UNKNOWN_OPERATION", "unknown op: %s" % (op,))
            # Authorization always runs before any state, credit or ledger
            # mutation performed by the handler.
            self._authorize(op, request)
            # An explicit `occurred_at` must be a strict ISO date; an invalid
            # value rejects the whole request before any mutation happens.
            occurred_at = self._parse_occurred_at(request)
            previous_op = self._current_op
            previous_occurred_at = self._current_occurred_at
            self._current_op = op
            self._current_occurred_at = occurred_at
            try:
                data = handler(request)
            finally:
                self._current_op = previous_op
                self._current_occurred_at = previous_occurred_at
            return {"ok": True, "data": data}
        except ApiError as exc:
            return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # defensive: never raise out of handle()
            # Rejections always surface one of the canonical error codes.
            return {
                "ok": False,
                "error": {"code": ERROR_VALIDATION, "message": str(exc)},
            }

    @staticmethod
    def _parse_occurred_at(request):
        """Validate the optional business-time `occurred_at` of a request.

        Returns the explicit strict ISO date, or None when the request did not
        override the business clock.
        """
        if "occurred_at" not in request:
            return None
        raw = request.get("occurred_at")
        if raw is None:
            return None
        return _parse_iso_date(raw, "occurred_at")

    def _handlers(self):
        return {
            "register_supplier": self._op_register_supplier,
            "register_dc": self._op_register_dc,
            "register_store": self._op_register_store,
            "register_sku": self._op_register_sku,
            "register_vendor_pack": self._op_register_vendor_pack,
            "set_store_currency": self._op_set_store_currency,
            "set_fx_rate": self._op_set_fx_rate,
            "register_price_list": self._op_register_price_list,
            "get_po_pricing": self._op_get_po_pricing,
            "set_sku_order_rules": self._op_set_sku_order_rules,
            "convert_uom": self._op_convert_uom,
            "get_entity": self._op_get_entity,
            "stock_in": self._op_stock_in,
            "stock_out": self._op_stock_out,
            "get_balance": self._op_get_balance,
            "export_ledger": self._op_export_ledger,
            "submit_po": self._op_submit_po,
            "get_po": self._op_get_po,
            "inject_balance_drift": self._op_inject_balance_drift,
            "reconcile_sku": self._op_reconcile_sku,
            "rebuild_projection": self._op_rebuild_projection,
            "set_store_dc_affinity": self._op_set_store_dc_affinity,
            "set_store_region": self._op_set_store_region,
            "initiate_region_transfer": self._op_initiate_region_transfer,
            "complete_region_transfer": self._op_complete_region_transfer,
            "get_region_summary": self._op_get_region_summary,
            "create_supplier_po": self._op_create_supplier_po,
            "acknowledge_supplier_po": self._op_acknowledge_supplier_po,
            "receive_supplier_goods": self._op_receive_supplier_goods,
            "receive_cross_dock": self._op_receive_cross_dock,
            "ingest_wms_dispatch": self._op_ingest_wms_dispatch,
            "ingest_store_receipt": self._op_ingest_store_receipt,
            "record_store_discrepancy_receipt": self._op_record_store_discrepancy_receipt,
            "create_rma": self._op_create_rma,
            "dispose_rma": self._op_dispose_rma,
            "initiate_dc_transfer": self._op_initiate_dc_transfer,
            "complete_dc_transfer": self._op_complete_dc_transfer,
            "get_transfer": self._op_get_transfer,
            "allocate_fair_share": self._op_allocate_fair_share,
            "receive_lot": self._op_receive_lot,
            "reserve_fefo_po": self._op_reserve_fefo_po,
            "quarantine_expired_lots": self._op_quarantine_expired_lots,
            "get_lot_trace": self._op_get_lot_trace,
            "recall_lot": self._op_recall_lot,
            "get_atp": self._op_get_atp,
            "get_cross_dock_atp": self._op_get_cross_dock_atp,
            "cancel_po": self._op_cancel_po,
            "amend_po": self._op_amend_po,
            "release_allocation": self._op_release_allocation,
            "set_clock": self._op_set_clock,
            "get_clock": self._op_get_clock,
            "advance_clock": self._op_advance_clock,
            "set_vmi_config": self._op_set_vmi_config,
            "report_store_consumption": self._op_report_store_consumption,
            "vmi_replenish": self._op_vmi_replenish,
            "set_supplier_credit": self._op_set_supplier_credit,
            "get_supplier_credit": self._op_get_supplier_credit,
            "submit_cycle_count": self._op_submit_cycle_count,
            "get_outbox": self._op_get_outbox,
            "ack_outbox": self._op_ack_outbox,
            "get_settlement": self._op_get_settlement,
            "get_movement_meta": self._op_get_movement_meta,
            "get_balance_as_of": self._op_get_balance_as_of,
            "trace_movement": self._op_trace_movement,
            "submit_batch": self._op_submit_batch,
            "set_allocation_policy": self._op_set_allocation_policy,
            "get_allocation_policy": self._op_get_allocation_policy,
            "place_order": self._op_place_order,
            "discontinue_sku": self._op_discontinue_sku,
            "set_substitution": self._op_set_substitution,
            "get_substitutable_atp": self._op_get_substitutable_atp,
            "register_bin": self._op_register_bin,
            "put_away": self._op_put_away,
            "get_bin_balance": self._op_get_bin_balance,
            "get_dc_bins_summary": self._op_get_dc_bins_summary,
            "set_replenishment_policy": self._op_set_replenishment_policy,
            "set_supplier_lead_time": self._op_set_supplier_lead_time,
            "run_replenishment": self._op_run_replenishment,
            "query_pos": self._op_query_pos,
            "query_movements": self._op_query_movements,
            "inventory_summary": self._op_inventory_summary,
            "get_system_stats": self._op_get_system_stats,
            "export_ledger_paged": self._op_export_ledger_paged,
            "create_checkpoint": self._op_create_checkpoint,
            "restore_checkpoint": self._op_restore_checkpoint,
            "get_state_digest": self._op_get_state_digest,
        }

    # ------------------------------------------------------------------ #
    # Cross-cutting actor authorization
    # ------------------------------------------------------------------ #

    def _authorize(self, op, request):
        """Enforce actor permissions before any state is mutated."""
        if op in READ_ONLY_OPS:
            return
        actor = _parse_actor(request)
        actor_type = actor["type"]
        if actor_type in (ACTOR_TYPE_SYSTEM, ACTOR_TYPE_ADMIN):
            return
        actor_id = actor["id"]

        if actor_type == ACTOR_TYPE_WMS:
            if op in WMS_PERMITTED_OPS:
                return
            raise ApiError(
                "FORBIDDEN",
                "actor type WMS is not permitted to perform %s" % (op,),
            )

        if actor_type == ACTOR_TYPE_STORE:
            table = STORE_PERMITTED_OPS
            label = "store"
        else:
            table = SUPPLIER_PERMITTED_OPS
            label = "supplier"

        rule = table.get(op)
        if rule is None:
            raise ApiError(
                "FORBIDDEN",
                "actor type %s is not permitted to perform %s"
                % (actor_type, op),
            )

        source, field = rule
        target_id = self._actor_target(source, field, request)
        if target_id is None:
            # The target cannot be resolved from the request/state; the
            # handler reports the domain error itself (nothing is mutated).
            return
        if target_id != actor_id:
            raise ApiError(
                "FORBIDDEN",
                "actor %s is not permitted to act on %s %s"
                % (actor_id, label, target_id),
            )

    def _actor_target(self, source, field, request):
        """Resolve the id an actor of a scoped type must match."""
        if source == "request":
            value = request.get(field)
            if not isinstance(value, str) or not value.strip():
                return None
            return value.strip()
        if source == "po":
            po_id = request.get("po_id")
            if not isinstance(po_id, str) or not po_id.strip():
                return None
            po = self._pos.get(po_id.strip())
            if po is None:
                return None
            return po.get("store_id")
        if source == "spo":
            spo_id = request.get("spo_id")
            if not isinstance(spo_id, str) or not spo_id.strip():
                return None
            spo = self._supplier_pos.get(spo_id.strip())
            if spo is None:
                return None
            return spo.get("supplier_id")
        return None

    # ------------------------------------------------------------------ #
    # Ledger internals
    # ------------------------------------------------------------------ #

    def _balance(self, bucket, sku_id):
        return self._balances.get((bucket, sku_id), 0)

    def _unique_movement_id(self, base):
        candidate = base
        suffix = 1
        while candidate in self._movement_ids:
            suffix += 1
            candidate = "%s#%d" % (base, suffix)
        return candidate

    def _index_movement(self, record):
        """Add one appended movement to the secondary ledger indexes."""
        sku_id = record["sku_id"]
        from_bucket = record["from_bucket"]
        to_bucket = record["to_bucket"]
        self._movements_by_bucket_sku.setdefault(
            (from_bucket, sku_id), []
        ).append(record)
        if to_bucket != from_bucket:
            self._movements_by_bucket_sku.setdefault(
                (to_bucket, sku_id), []
            ).append(record)
        entity_id = record["cause_ref"]["id"]
        self._movements_by_cause.setdefault(entity_id, []).append(record)

    def _apply_movement(
        self,
        movement_id,
        from_bucket,
        to_bucket,
        sku_id,
        quantity_each,
        cause_id=None,
        cause_op=None,
    ):
        """Append one movement, stamping its business-time and cause metadata.

        `occurred_at` is the request's explicit strict ISO date when given,
        otherwise the current business clock date, otherwise None.
        `cause_ref` records the operation that produced the movement and the
        primary entity identifier it belongs to (defaulting to the movement
        itself).
        """
        if self._current_occurred_at is not None:
            occurred_at = self._current_occurred_at
        else:
            occurred_at = self._clock
        op = cause_op if cause_op is not None else self._current_op
        entity_id = cause_id if cause_id is not None else movement_id
        record = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "occurred_at": occurred_at,
            "cause_ref": {"op": op, "id": entity_id},
        }
        self._movements.append(record)
        self._movement_ids.add(movement_id)
        self._movement_by_id[movement_id] = record
        self._index_movement(record)
        self._balances[(from_bucket, sku_id)] = (
            self._balance(from_bucket, sku_id) - quantity_each
        )
        self._balances[(to_bucket, sku_id)] = (
            self._balance(to_bucket, sku_id) + quantity_each
        )
        # Every deduction from a DC available bucket consumes named bins
        # holding the sku in ascending bin_id order first; any remainder is
        # taken from UNASSIGNED stock. Stock entering (or returning to) DC
        # available always lands in UNASSIGNED, so inflows need no work here.
        if from_bucket != to_bucket:
            source_dc_id = self._dc_available_dc_id(from_bucket)
            if source_dc_id is not None:
                self._deduct_bins(source_dc_id, sku_id, quantity_each)
        return record

    def _replayed_balance(self, bucket, sku_id):
        """Recompute a bucket/sku balance from the append-only ledger."""
        total = 0
        for movement in self._movements_by_bucket_sku.get((bucket, sku_id), ()):
            if movement["to_bucket"] == bucket:
                total += movement["quantity_each"]
            if movement["from_bucket"] == bucket:
                total -= movement["quantity_each"]
        return total

    def _is_frozen(self, dc_id, sku_id):
        return (dc_id, sku_id) in self._frozen

    def _is_discontinued(self, sku_id):
        """True when a sku has been discontinued."""
        return sku_id in self._sku_discontinued

    def _any_frozen(self, dc_id, sku_ids):
        for sku_id in sku_ids:
            if (dc_id, sku_id) in self._frozen:
                return True
        return False

    def _can_fulfill_all(self, dc_id, aggregated):
        available_bucket = dc_available(dc_id)
        for sku_id, requested in aggregated.items():
            if self._balance(available_bucket, sku_id) < requested:
                return False
        return True

    def _immediate_total(self, dc_id, aggregated):
        available_bucket = dc_available(dc_id)
        total = 0
        for sku_id, requested in aggregated.items():
            available = self._balance(available_bucket, sku_id)
            if available < 0:
                available = 0
            immediate = min(available, requested)
            mult = self._order_multiple(sku_id)
            if mult > 1:
                immediate = (immediate // mult) * mult
            total += immediate
        return total

    # ------------------------------------------------------------------ #
    # Event outbox internals
    # ------------------------------------------------------------------ #

    def _emit_event(
        self,
        event_type,
        entity_id,
        store_id=None,
        dc_id=None,
        sku_id=None,
        quantity_each=0,
        amount=0,
    ):
        """Append one gap-free event to the append-only outbox."""
        event = {
            "seq": len(self._outbox) + 1,
            "event_type": event_type,
            "entity_id": entity_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": int(quantity_each),
            "amount": int(amount),
        }
        self._outbox.append(event)
        return event

    @staticmethod
    def _single_sku_id(sku_ids):
        """Return the sole sku of a transition, or None when ambiguous."""
        unique = []
        for sku_id in sku_ids:
            if sku_id not in unique:
                unique.append(sku_id)
        if len(unique) == 1:
            return unique[0]
        return None

    def _po_single_sku_id(self, po):
        return self._single_sku_id(
            line["sku_id"] for line in po.get("lines", [])
        )

    @property
    def _last_seq(self):
        return len(self._outbox)

    # ------------------------------------------------------------------ #
    # Lookup helpers
    # ------------------------------------------------------------------ #

    def _require_dc(self, dc_id):
        dc = self._dcs.get(dc_id)
        if dc is None:
            raise ApiError("DC_NOT_FOUND", "unknown dc_id: %s" % (dc_id,))
        return dc

    def _require_store(self, store_id):
        store = self._stores.get(store_id)
        if store is None:
            raise ApiError("STORE_NOT_FOUND", "unknown store_id: %s" % (store_id,))
        return store

    def _require_sku(self, sku_id):
        sku = self._skus.get(sku_id)
        if sku is None:
            raise ApiError("SKU_NOT_FOUND", "unknown sku_id: %s" % (sku_id,))
        return sku

    def _require_supplier(self, supplier_id):
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise ApiError(
                "SUPPLIER_NOT_FOUND", "unknown supplier_id: %s" % (supplier_id,)
            )
        return supplier

    def _store_region(self, store_id):
        """Assigned region of a store, or None when unrestricted."""
        return self._store_regions.get(store_id)

    def _dc_region(self, dc_id):
        """Registered region of a DC, or None when the DC is unknown."""
        dc = self._dcs.get(dc_id)
        if dc is None:
            return None
        return dc.get("region")

    # ------------------------------------------------------------------ #
    # Per-supplier store credit buckets
    # ------------------------------------------------------------------ #

    def _credit_limit_for(self, store, supplier_id):
        """Effective credit limit of a (store, supplier) bucket."""
        override = self._supplier_credit_limits.get(
            (store["store_id"], supplier_id)
        )
        if override is not None:
            return override
        return store["credit_limit"]

    def _credit_used_for(self, store_id, supplier_id):
        return self._credit_used.get((store_id, supplier_id), 0)

    def _store_credit_used_total(self, store_id):
        """Sum of credit_used across every supplier bucket of a store."""
        total = 0
        for (key_store_id, _supplier_id), used in self._credit_used.items():
            if key_store_id == store_id:
                total += used
        return total

    def _check_credit(self, store, supplier_costs):
        """Atomically check headroom on every touched (store, supplier) bucket."""
        store_id = store["store_id"]
        for supplier_id in sorted(supplier_costs, key=str):
            cost = supplier_costs[supplier_id]
            used = self._credit_used_for(store_id, supplier_id)
            limit = self._credit_limit_for(store, supplier_id)
            if used + cost > limit:
                raise ApiError(
                    "CREDIT_LIMIT_EXCEEDED",
                    "credit limit exceeded for store %s supplier %s"
                    % (store_id, supplier_id),
                )

    def _charge_store_credit(self, store_id, supplier_id, amount):
        """Charge `amount` to the (store_id, supplier_id) credit bucket."""
        if amount <= 0:
            return
        key = (store_id, supplier_id)
        self._credit_used[key] = self._credit_used.get(key, 0) + amount

    def _refund_store_credit(self, store_id, supplier_id, amount):
        """Refund `amount` to the (store_id, supplier_id) bucket, floored at 0."""
        if amount <= 0:
            return 0
        key = (store_id, supplier_id)
        used = self._credit_used.get(key, 0) - amount
        if used < 0:
            used = 0
        self._credit_used[key] = used
        return amount

    def _record_po_line_breakdown(self, po_id, records):
        """Remember which supplier each PO line quantity was charged against."""
        breakdown = []
        for record in records:
            quantity_each = record["quantity_each"]
            if quantity_each <= 0:
                continue
            breakdown.append(
                {
                    "sku_id": record["sku_id"],
                    "supplier_id": record["supplier_id"],
                    "quantity_each": quantity_each,
                }
            )
        self._po_line_breakdown[po_id] = breakdown

    def _po_line_breakdown_for(self, po):
        """Return the supplier-level breakdown of a PO (derived if unknown)."""
        po_id = po.get("po_id")
        recorded = self._po_line_breakdown.get(po_id)
        if recorded is not None:
            return [dict(entry) for entry in recorded]
        breakdown = []
        for line in po.get("lines", []):
            sku_id = line["sku_id"]
            sku = self._skus.get(sku_id)
            if sku is None:
                continue
            breakdown.append(
                {
                    "sku_id": sku_id,
                    "supplier_id": sku["supplier_id"],
                    "quantity_each": line["quantity_each"],
                }
            )
        return breakdown

    def _po_line_supplier(self, po_id, sku_id):
        """Resolve the supplier a PO's sku quantity was charged against."""
        recorded = self._po_line_breakdown.get(po_id)
        if recorded:
            best = None
            for entry in recorded:
                if entry["sku_id"] != sku_id:
                    continue
                if best is None or entry["quantity_each"] > best["quantity_each"]:
                    best = entry
            if best is not None:
                return best["supplier_id"]
        sku = self._skus.get(sku_id)
        if sku is None:
            return None
        return sku["supplier_id"]

    def _record_po_credit_charges(self, po_id, supplier_costs):
        charges = {}
        for supplier_id, amount in supplier_costs.items():
            if amount > 0:
                charges[supplier_id] = charges.get(supplier_id, 0) + amount
        self._po_credit_charges[po_id] = charges

    def _po_credit_charges_for(self, po):
        """Return {supplier_id: charged_amount} for a leaf PO."""
        po_id = po.get("po_id")
        recorded = self._po_credit_charges.get(po_id)
        if recorded is not None:
            return dict(recorded)
        unit_price = self._po_unit_price.get(po_id)
        if unit_price is None:
            unit_price = self._po_unit_price_for(po)
        rate_ppm = self._po_rate_ppm(po_id)
        derived = {}
        for entry in self._po_line_breakdown_for(po):
            supplier_id = entry["supplier_id"]
            if supplier_id is None:
                continue
            line_price = self._po_line_price_for(
                po_id, entry["sku_id"], supplier_id
            )
            if line_price is None:
                line_price = unit_price
            derived[supplier_id] = derived.get(supplier_id, 0) + (
                self._to_base_amount(
                    entry["quantity_each"] * line_price, rate_ppm
                )
            )
        return derived

    def _resolve_supplier_pack(self, sku, supplier_id):
        """Resolve the pack configuration for a sku / supplier pair.

        Returns (units_per_case, cases_per_pallet, resolved_supplier_id).
        `supplier_id` of None means the sku's default registered pack.
        """
        sku_id = sku["sku_id"]
        if supplier_id is None:
            return (
                sku["units_per_case"],
                sku["cases_per_pallet"],
                sku["supplier_id"],
            )
        if not isinstance(supplier_id, str) or not supplier_id.strip():
            raise ApiError(
                "INVALID_REQUEST", "supplier_id must be a non-empty string"
            )
        sid = supplier_id.strip()
        if sid == sku["supplier_id"]:
            return (
                sku["units_per_case"],
                sku["cases_per_pallet"],
                sid,
            )
        pack = self._vendor_packs.get((sku_id, sid))
        if pack is not None:
            return pack["units_per_case"], pack["cases_per_pallet"], sid
        if sid not in self._suppliers:
            raise ApiError(
                "SUPPLIER_NOT_FOUND", "unknown supplier_id: %s" % (sid,)
            )
        raise ApiError(
            "SUPPLIER_MISMATCH",
            "supplier %s is not linked to sku %s" % (sid, sku_id),
        )

    def _order_multiple(self, sku_id):
        return self._sku_order_multiple.get(sku_id, 1)

    # ------------------------------------------------------------------ #
    # Business clock, reservation TTL and optional date defaulting
    # ------------------------------------------------------------------ #

    def _optional_ttl_days(self, req):
        """Return an optional reservation TTL in days (None == never expires)."""
        if "ttl_days" not in req:
            return None
        value = req.get("ttl_days")
        if value is None:
            return None
        if type(value) is not int:
            raise ApiError("INVALID_INTEGER", "ttl_days must be an integer")
        if value < 1:
            raise ApiError(
                "INVALID_INTEGER", "ttl_days must be greater than or equal to 1"
            )
        if self._clock is None:
            raise ApiError(
                "CLOCK_NOT_SET",
                "the business clock must be set before using ttl_days",
            )
        return value

    def _expiry_from_ttl(self, ttl_days):
        """Resolve the absolute expiry date of a reservation (or None)."""
        if ttl_days is None:
            return None
        current = datetime.date(
            int(self._clock[0:4]), int(self._clock[5:7]), int(self._clock[8:10])
        )
        return (current + datetime.timedelta(days=ttl_days)).isoformat()

    def _resolve_as_of_date(self, req, key="as_of_date"):
        """Resolve an optional `as_of_date`, defaulting to the business clock."""
        raw = req.get(key) if key in req else None
        if raw is not None:
            return _parse_iso_date(raw, key)
        if self._clock is not None:
            return self._clock
        raise ApiError(
            "INVALID_REQUEST",
            "%s is required when the business clock is not set" % (key,),
        )

    # ------------------------------------------------------------------ #
    # Part 22: multi-currency price lists and FX rates (helpers)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _validate_currency(value, key):
        """Require a non-empty uppercase currency code."""
        if not isinstance(value, str):
            raise ApiError(
                "INVALID_REQUEST",
                "%s must be a non-empty uppercase currency code" % (key,),
            )
        stripped = value.strip()
        if not stripped or stripped != stripped.upper():
            raise ApiError(
                "INVALID_REQUEST",
                "%s must be a non-empty uppercase currency code" % (key,),
            )
        return stripped

    @staticmethod
    def _optional_unit_price(req, key="unit_price"):
        """Resolve the optional explicit unit price of a request (or None)."""
        if key not in req:
            return None
        value = req.get(key)
        if type(value) is not int:
            raise ApiError("INVALID_INTEGER", "%s must be an integer" % (key,))
        if value < 0:
            raise ApiError(
                "INVALID_INTEGER",
                "%s must be greater than or equal to 0" % (key,),
            )
        return value

    def _store_currency(self, store_id):
        """Effective currency of a store (defaults to the base currency)."""
        return self._store_currencies.get(store_id, BASE_CURRENCY)

    def _order_date(self):
        """Date used to look up the effective FX rate of a request."""
        if self._current_occurred_at is not None:
            return self._current_occurred_at
        return self._clock

    def _fx_rate_lookup(self, from_currency, to_currency, date):
        """Effective FX rate in parts per million, or None when unknown."""
        if from_currency == to_currency:
            return FX_IDENTITY_PPM
        entries = self._fx_rates.get((from_currency, to_currency))
        if not entries:
            return None
        if date is None:
            best = max(entries, key=_currency_scale_key)
            return best["rate_ppm"]
        candidates = [
            entry for entry in entries if entry["effective_date"] <= date
        ]
        if not candidates:
            return None
        best = max(
            candidates,
            key=lambda entry: (entry["effective_date"], entry["seq"]),
        )
        return best["rate_ppm"]

    def _require_fx_rate(self, from_currency, to_currency, date):
        """Resolve an effective FX rate or reject with NOT_FOUND."""
        rate_ppm = self._fx_rate_lookup(from_currency, to_currency, date)
        if rate_ppm is None:
            raise ApiError(
                "FX_RATE_NOT_FOUND",
                "no effective fx rate from %s to %s"
                % (from_currency, to_currency),
            )
        return rate_ppm

    @staticmethod
    def _to_base_amount(amount, rate_ppm):
        """Convert an original-currency amount to the base currency."""
        return (amount * rate_ppm) // FX_PPM

    def _line_unit_price(self, sku_id, supplier_id, currency, explicit_price):
        """Resolve the unit price of a PO line in the store currency."""
        if explicit_price is not None:
            return explicit_price
        price = self._price_lists.get((sku_id, supplier_id, currency))
        if price is None:
            raise ApiError(
                "PRICE_NOT_FOUND",
                "no price list entry for sku %s supplier %s in %s"
                % (sku_id, supplier_id, currency),
            )
        return price

    @staticmethod
    def _uniform_price(line_prices):
        """The shared unit price of a PO, or None when lines differ."""
        values = set(line_prices.values())
        if len(values) == 1:
            for value in values:
                return value
        return None

    def _record_po_pricing(
        self, po_id, currency, original_total_cost, fx_rate_ppm
    ):
        """Store the FX-locked pricing metadata of a PO."""
        original_total_cost = int(original_total_cost)
        fx_rate_ppm = int(fx_rate_ppm)
        record = {
            "po_id": po_id,
            "currency": currency,
            "original_total_cost": original_total_cost,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": self._to_base_amount(
                original_total_cost, fx_rate_ppm
            ),
            "fx_rate_ppm": fx_rate_ppm,
        }
        self._po_pricing[po_id] = record
        return record

    def _po_rate_ppm(self, po_id):
        """The FX rate locked onto a PO (identity when unknown)."""
        record = self._po_pricing.get(po_id)
        if record is None:
            return FX_IDENTITY_PPM
        return record["fx_rate_ppm"]

    def _remember_po_prices(self, po_id, line_prices, explicit_price=None):
        """Remember the unit prices charged for a PO (original currency)."""
        self._po_line_prices[po_id] = dict(line_prices)
        if explicit_price is not None:
            self._po_unit_price[po_id] = explicit_price
            return
        uniform = self._uniform_price(line_prices)
        if uniform is not None:
            self._po_unit_price[po_id] = uniform

    def _po_line_price_for(self, po_id, sku_id, supplier_id):
        """Unit price charged for a PO line (original currency), or None."""
        prices = self._po_line_prices.get(po_id)
        if prices:
            price = prices.get((sku_id, supplier_id))
            if price is not None:
                return price
            for (key_sku_id, _key_supplier_id), key_price in prices.items():
                if key_sku_id == sku_id:
                    return key_price
        return None

    # ------------------------------------------------------------------ #
    # Part 1: master data and UOM conversion
    # ------------------------------------------------------------------ #

    def _op_register_supplier(self, req):
        supplier_id = _req_str(req, "supplier_id")
        name = _req_str(req, "name")
        if supplier_id in self._suppliers:
            raise ApiError("DUPLICATE_ID", "supplier already exists: %s" % (supplier_id,))
        entity = {"supplier_id": supplier_id, "name": name}
        self._suppliers[supplier_id] = entity
        return dict(entity)

    def _op_register_dc(self, req):
        dc_id = _req_str(req, "dc_id")
        name = _req_str(req, "name")
        region = _req_str(req, "region")
        if dc_id in self._dcs:
            raise ApiError("DUPLICATE_ID", "dc already exists: %s" % (dc_id,))
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self._dcs[dc_id] = entity
        return dict(entity)

    def _op_register_store(self, req):
        store_id = _req_str(req, "store_id")
        name = _req_str(req, "name")
        tier = req.get("tier")
        if not isinstance(tier, str) or tier not in TIERS:
            raise ApiError("INVALID_TIER", "tier must be one of FLAGSHIP, STANDARD, OUTLET")
        credit_limit = _req_non_negative_int(req, "credit_limit")
        if store_id in self._stores:
            raise ApiError("DUPLICATE_ID", "store already exists: %s" % (store_id,))
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self._stores[store_id] = entity
        return dict(entity)

    def _op_register_sku(self, req):
        sku_id = _req_str(req, "sku_id")
        name = _req_str(req, "name")
        supplier_id = _req_str(req, "supplier_id")
        if supplier_id not in self._suppliers:
            raise ApiError(
                "SUPPLIER_NOT_FOUND", "unknown supplier_id: %s" % (supplier_id,)
            )
        units_per_case = _req_positive_int(req, "units_per_case")
        cases_per_pallet = _req_positive_int(req, "cases_per_pallet")
        if sku_id in self._skus:
            raise ApiError("DUPLICATE_ID", "sku already exists: %s" % (sku_id,))
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._skus[sku_id] = entity
        return dict(entity)

    def _op_register_vendor_pack(self, req):
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        supplier_id = _req_str(req, "supplier_id")
        if supplier_id not in self._suppliers:
            raise ApiError(
                "SUPPLIER_NOT_FOUND", "unknown supplier_id: %s" % (supplier_id,)
            )
        units_per_case = _req_positive_int(req, "units_per_case")
        cases_per_pallet = _req_positive_int(req, "cases_per_pallet")
        if supplier_id == sku["supplier_id"] or (
            sku_id,
            supplier_id,
        ) in self._vendor_packs:
            raise ApiError(
                "DUPLICATE_ID",
                "pack configuration already exists for sku %s supplier %s"
                % (sku_id, supplier_id),
            )
        record = {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._vendor_packs[(sku_id, supplier_id)] = record
        return dict(record)

    def _op_set_store_currency(self, req):
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)
        currency = self._validate_currency(req.get("currency"), "currency")
        self._store_currencies[store_id] = currency
        return {"store_id": store_id, "currency": currency}

    def _op_set_fx_rate(self, req):
        from_currency = self._validate_currency(
            req.get("from_currency"), "from_currency"
        )
        to_currency = self._validate_currency(
            req.get("to_currency"), "to_currency"
        )
        rate_ppm = _req_positive_int(req, "rate_ppm")
        effective_date = _req_date(req, "effective_date")

        self._fx_rate_seq += 1
        entry = {
            "from_currency": from_currency,
            "to_currency": to_currency,
            "rate_ppm": rate_ppm,
            "effective_date": effective_date,
            "seq": self._fx_rate_seq,
        }
        self._fx_rates.setdefault((from_currency, to_currency), []).append(
            entry
        )
        return {
            "from_currency": from_currency,
            "to_currency": to_currency,
            "rate_ppm": rate_ppm,
            "effective_date": effective_date,
        }

    def _op_register_price_list(self, req):
        sku_id = _req_str(req, "sku_id")
        supplier_id = _req_str(req, "supplier_id")
        currency = self._validate_currency(req.get("currency"), "currency")
        unit_price = _req_non_negative_int(req, "unit_price")
        self._require_sku(sku_id)
        self._require_supplier(supplier_id)

        self._price_lists[(sku_id, supplier_id, currency)] = unit_price
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "currency": currency,
            "unit_price": unit_price,
        }

    def _op_get_po_pricing(self, req):
        # Read-only, but any supplied actor must still be well-formed.
        _parse_actor(req)
        po_id = _req_str(req, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))
        record = self._po_pricing.get(po_id)
        if record is None:
            total_cost = po.get("total_cost", 0)
            record = {
                "po_id": po_id,
                "currency": self._store_currency(po.get("store_id")),
                "original_total_cost": total_cost,
                "base_currency": BASE_CURRENCY,
                "base_total_cost": total_cost,
                "fx_rate_ppm": FX_IDENTITY_PPM,
            }
        return {
            "po_id": po_id,
            "currency": record["currency"],
            "original_total_cost": record["original_total_cost"],
            "base_currency": record["base_currency"],
            "base_total_cost": record["base_total_cost"],
            "fx_rate_ppm": record["fx_rate_ppm"],
        }

    def _op_set_sku_order_rules(self, req):
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)

        has_multiple = "order_multiple_each" in req
        has_supplier = "supplier_id" in req
        has_moq = "moq_each" in req

        if has_supplier != has_moq:
            raise ApiError(
                "INVALID_REQUEST",
                "supplier_id and moq_each must be provided together",
            )
        if not has_multiple and not has_supplier:
            raise ApiError(
                "INVALID_REQUEST",
                "must provide order_multiple_each or supplier_id with moq_each",
            )

        new_multiple = None
        if has_multiple:
            value = req.get("order_multiple_each")
            if type(value) is not int:
                raise ApiError(
                    "INVALID_INTEGER", "order_multiple_each must be an integer"
                )
            if value < 1:
                raise ApiError(
                    "INVALID_INTEGER",
                    "order_multiple_each must be greater than or equal to 1",
                )
            new_multiple = value

        new_moq = None
        moq_supplier_id = None
        if has_supplier:
            raw_supplier = req.get("supplier_id")
            if not isinstance(raw_supplier, str) or not raw_supplier.strip():
                raise ApiError(
                    "INVALID_REQUEST", "supplier_id must be a non-empty string"
                )
            moq_supplier_id = raw_supplier.strip()
            self._resolve_supplier_pack(sku, moq_supplier_id)
            value = req.get("moq_each")
            if type(value) is not int:
                raise ApiError("INVALID_INTEGER", "moq_each must be an integer")
            if value < 1:
                raise ApiError(
                    "INVALID_INTEGER",
                    "moq_each must be greater than or equal to 1",
                )
            new_moq = value

        # Apply after all validation so rejections mutate nothing.
        if new_multiple is not None:
            self._sku_order_multiple[sku_id] = new_multiple
        if new_moq is not None:
            self._supplier_moq[(sku_id, moq_supplier_id)] = new_moq

        supplier_moqs = {}
        for (rule_sku_id, rule_supplier_id), moq_each in self._supplier_moq.items():
            if rule_sku_id == sku_id:
                supplier_moqs[rule_supplier_id] = moq_each
        return {
            "sku_id": sku_id,
            "order_multiple_each": self._order_multiple(sku_id),
            "supplier_moqs": supplier_moqs,
        }

    def _op_convert_uom(self, req):
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        supplier_id = _optional_supplier_id(req)
        units_per_case, cases_per_pallet, _ = self._resolve_supplier_pack(
            sku, supplier_id
        )
        unit = _req_unit(req)
        quantity = _req_positive_int(req, "quantity")
        quantity_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    def _op_get_entity(self, req):
        entity_type = req.get("entity_type")
        if not isinstance(entity_type, str) or entity_type not in ENTITY_TYPES:
            raise ApiError(
                "INVALID_ENTITY_TYPE",
                "entity_type must be one of supplier, dc, store, sku",
            )
        entity_id = _req_str(req, "id")
        table = {
            "supplier": self._suppliers,
            "dc": self._dcs,
            "store": self._stores,
            "sku": self._skus,
        }[entity_type]
        entity = table.get(entity_id)
        if entity is None:
            raise ApiError(
                "NOT_FOUND", "%s not found: %s" % (entity_type, entity_id)
            )
        return dict(entity)

    # ------------------------------------------------------------------ #
    # Part 2: append-only stock ledger
    # ------------------------------------------------------------------ #

    def _validate_ledger_request(self, req):
        movement_id = _req_str(req, "movement_id")
        if movement_id in self._movement_ids:
            raise ApiError(
                "DUPLICATE_MOVEMENT_ID", "movement already exists: %s" % (movement_id,)
            )
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        quantity_each = _to_each(sku, quantity, unit)
        return movement_id, dc_id, sku_id, quantity_each

    def _op_stock_in(self, req):
        movement_id, dc_id, sku_id, quantity_each = self._validate_ledger_request(req)
        from_bucket = EXTERNAL_VENDOR
        to_bucket = dc_available(dc_id)
        self._apply_movement(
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

    def _op_stock_out(self, req):
        movement_id, dc_id, sku_id, quantity_each = self._validate_ledger_request(req)
        from_bucket = dc_available(dc_id)
        if self._balance(from_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s" % (from_bucket, sku_id),
            )
        to_bucket = OUTBOUND_CONSUMED
        self._apply_movement(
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

    def _op_get_balance(self, req):
        bucket = _req_str(req, "bucket")
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self._balance(bucket, sku_id),
        }

    @staticmethod
    def _movement_public_view(movement):
        """The exact 5-key public movement schema of `export_ledger`."""
        return {
            "movement_id": movement["movement_id"],
            "from_bucket": movement["from_bucket"],
            "to_bucket": movement["to_bucket"],
            "sku_id": movement["sku_id"],
            "quantity_each": movement["quantity_each"],
        }

    def _op_export_ledger(self, req):
        return {
            "movements": [
                self._movement_public_view(movement)
                for movement in self._movements
            ]
        }

    # ------------------------------------------------------------------ #
    # Part 3: store replenishment PO submission
    # ------------------------------------------------------------------ #

    def _parse_po_lines(self, raw_lines):
        """Parse PO lines into per-(sku, supplier) records.

        Returns a list of {"sku_id", "supplier_id", "quantity_each",
        "explicit_supplier"} records in first-seen order; lines sharing the
        same (sku, supplier) pair are merged.
        """
        if not isinstance(raw_lines, list) or not raw_lines:
            raise ApiError("INVALID_LINES", "lines must be a non-empty list")

        records = []
        index_by_key = {}
        for index, line in enumerate(raw_lines):
            if not isinstance(line, dict):
                raise ApiError(
                    "INVALID_LINES", "lines[%d] must be an object" % (index,)
                )
            sku_id = _req_str(line, "sku_id")
            sku = self._require_sku(sku_id)
            quantity = _req_positive_int(line, "quantity")
            unit = _req_unit(line)
            explicit_supplier_id = _optional_supplier_id(line)
            (
                units_per_case,
                cases_per_pallet,
                supplier_id,
            ) = self._resolve_supplier_pack(sku, explicit_supplier_id)
            quantity_each = _to_each_with_pack(
                quantity, unit, units_per_case, cases_per_pallet
            )
            key = (sku_id, supplier_id)
            position = index_by_key.get(key)
            if position is not None:
                records[position]["quantity_each"] += quantity_each
                if explicit_supplier_id is not None:
                    records[position]["explicit_supplier"] = True
                continue
            index_by_key[key] = len(records)
            records.append(
                {
                    "sku_id": sku_id,
                    "supplier_id": supplier_id,
                    "quantity_each": quantity_each,
                    "explicit_supplier": explicit_supplier_id is not None,
                }
            )
        return records

    @staticmethod
    def _sku_totals(records):
        """Aggregate line records into an ordered {sku_id: quantity_each} map."""
        totals = {}
        for record in records:
            sku_id = record["sku_id"]
            totals[sku_id] = totals.get(sku_id, 0) + record["quantity_each"]
        return totals

    @staticmethod
    def _supplier_totals(records):
        """Sum EACH quantities per supplier across PO line records."""
        totals = {}
        for record in records:
            supplier_id = record["supplier_id"]
            totals[supplier_id] = (
                totals.get(supplier_id, 0) + record["quantity_each"]
            )
        return totals

    @staticmethod
    def _lines_payload_from_records(records):
        """Build the public PO lines payload, aggregated per sku_id.

        Supplier attribution is kept out of the PO payload shape and tracked
        separately for credit accounting.
        """
        totals = {}
        order = []
        for record in records:
            sku_id = record["sku_id"]
            if sku_id not in totals:
                totals[sku_id] = 0
                order.append(sku_id)
            totals[sku_id] += record["quantity_each"]
        return [
            {"sku_id": sku_id, "quantity_each": totals[sku_id]}
            for sku_id in order
        ]

    @staticmethod
    def _lines_payload(pairs):
        return [
            {"sku_id": sku_id, "quantity_each": quantity_each}
            for sku_id, quantity_each in pairs
        ]

    def _submit_po_with_substitution(
        self,
        po_id,
        store,
        store_id,
        dc_id,
        explicit_unit_price,
        currency,
        fx_rate_ppm,
        line_records,
        aggregated,
        expires_at,
    ):
        """Reserve a PO against the requested skus and their substitutes.

        Direct availability of each requested original sku is consumed first
        (when the sku is neither discontinued nor frozen), rounded down to the
        sku's order multiple. Any remaining original-equivalent shortage is
        covered by the configured substitutes in priority order. The whole
        reservation is rejected atomically when the shortage cannot be covered
        or when a touched supplier credit bucket would be exceeded.
        """
        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)

        records_by_sku = {}
        sku_order = []
        for record in line_records:
            sku_id = record["sku_id"]
            if sku_id not in records_by_sku:
                records_by_sku[sku_id] = []
                sku_order.append(sku_id)
            records_by_sku[sku_id].append(record)

        # Quantity of each sku already planned to be taken from DC available
        # by this very reservation.
        planned_use = {}

        def planned_available(sku_id):
            available = self._balance(available_bucket, sku_id)
            if available < 0:
                available = 0
            available -= planned_use.get(sku_id, 0)
            if available < 0:
                available = 0
            return available

        reserved_plan = []
        breakdown = []
        substitutions = []
        supplier_costs = {}
        line_prices = {}

        for sku_id in sku_order:
            requested_each = aggregated[sku_id]
            direct_each = 0
            if not self._is_discontinued(sku_id) and not self._is_frozen(
                dc_id, sku_id
            ):
                available_each = planned_available(sku_id)
                direct_each = min(available_each, requested_each)
                mult = self._order_multiple(sku_id)
                if mult > 1:
                    direct_each = (direct_each // mult) * mult

            if direct_each > 0:
                remaining = direct_each
                for record in records_by_sku[sku_id]:
                    if remaining <= 0:
                        break
                    take = record["quantity_each"]
                    if take > remaining:
                        take = remaining
                    if take <= 0:
                        continue
                    supplier_id = record["supplier_id"]
                    line_price = record["unit_price"]
                    line_prices[(sku_id, supplier_id)] = line_price
                    breakdown.append(
                        {
                            "sku_id": sku_id,
                            "supplier_id": supplier_id,
                            "quantity_each": take,
                        }
                    )
                    supplier_costs[supplier_id] = (
                        supplier_costs.get(supplier_id, 0) + take * line_price
                    )
                    remaining -= take
                reserved_plan.append((sku_id, direct_each))
                planned_use[sku_id] = planned_use.get(sku_id, 0) + direct_each

            rem_equiv = requested_each - direct_each
            if rem_equiv > 0:
                for substitution in self._substitutions.get(sku_id, []):
                    if rem_equiv <= 0:
                        break
                    sub_sku_id = substitution["sku_id"]
                    ratio = substitution["ratio"]
                    if self._is_discontinued(sub_sku_id):
                        continue
                    if self._is_frozen(dc_id, sub_sku_id):
                        continue
                    available_sub = planned_available(sub_sku_id)
                    take_equiv = available_sub // ratio
                    if take_equiv > rem_equiv:
                        take_equiv = rem_equiv
                    if take_equiv <= 0:
                        continue
                    sub_mult = self._order_multiple(sub_sku_id)
                    if sub_mult > 1:
                        step = sub_mult // math.gcd(ratio, sub_mult)
                        take_equiv = (take_equiv // step) * step
                    if take_equiv <= 0:
                        continue
                    take_sub = take_equiv * ratio
                    sub_supplier_id = self._skus[sub_sku_id]["supplier_id"]
                    sub_price = self._line_unit_price(
                        sub_sku_id,
                        sub_supplier_id,
                        currency,
                        explicit_unit_price,
                    )
                    line_prices[(sub_sku_id, sub_supplier_id)] = sub_price
                    breakdown.append(
                        {
                            "sku_id": sub_sku_id,
                            "supplier_id": sub_supplier_id,
                            "quantity_each": take_sub,
                        }
                    )
                    supplier_costs[sub_supplier_id] = (
                        supplier_costs.get(sub_supplier_id, 0)
                        + take_equiv * sub_price
                    )
                    reserved_plan.append((sub_sku_id, take_sub))
                    planned_use[sub_sku_id] = (
                        planned_use.get(sub_sku_id, 0) + take_sub
                    )
                    substitutions.append(
                        {
                            "original_sku_id": sku_id,
                            "substitute_sku_id": sub_sku_id,
                            "original_equiv_each": take_equiv,
                            "substitute_each": take_sub,
                        }
                    )
                    rem_equiv -= take_equiv

            if rem_equiv > 0:
                raise ApiError(
                    "INSUFFICIENT_STOCK",
                    "insufficient substitutable stock for sku %s in %s"
                    % (sku_id, available_bucket),
                )

        # Every touched (store, supplier) bucket is checked before any of
        # them is charged. Costs are converted to the base currency with the
        # FX rate locked at order time.
        original_total_cost = sum(supplier_costs.values())
        base_costs = dict(
            (
                supplier_id,
                self._to_base_amount(amount, fx_rate_ppm),
            )
            for supplier_id, amount in supplier_costs.items()
        )
        self._check_credit(store, base_costs)

        # ---- All validations passed: apply mutations atomically. -------- #
        for index, (sku_id, quantity_each) in enumerate(reserved_plan, start=1):
            movement_id = self._unique_movement_id("PO:%s:L%d" % (po_id, index))
            self._apply_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                quantity_each,
                cause_id=po_id,
            )

        for supplier_id, cost in base_costs.items():
            self._charge_store_credit(store_id, supplier_id, cost)

        line_totals = {}
        line_order = []
        for sku_id, quantity_each in reserved_plan:
            if sku_id not in line_totals:
                line_totals[sku_id] = 0
                line_order.append(sku_id)
            line_totals[sku_id] += quantity_each

        total_cost = self._to_base_amount(original_total_cost, fx_rate_ppm)
        total_each = sum(quantity_each for _, quantity_each in reserved_plan)
        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": self._lines_payload(
                [(sku_id, line_totals[sku_id]) for sku_id in line_order]
            ),
            "substitutions": substitutions,
        }
        self._pos[po_id] = po
        self._remember_po_prices(po_id, line_prices, explicit_unit_price)
        self._record_po_line_breakdown(po_id, breakdown)
        self._record_po_credit_charges(po_id, base_costs)
        self._record_po_pricing(
            po_id, currency, original_total_cost, fx_rate_ppm
        )
        if expires_at is not None:
            self._po_expires_at[po_id] = expires_at
        self._emit_event(
            EVENT_PO_RESERVED,
            po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=self._single_sku_id(line_order),
            quantity_each=total_each,
            amount=total_cost,
        )
        return copy.deepcopy(po)

    def _op_submit_po(self, req):
        po_id = _req_str(req, "po_id")
        if po_id in self._pos:
            raise ApiError("DUPLICATE_ID", "po already exists: %s" % (po_id,))
        store_id = _req_str(req, "store_id")
        store = self._require_store(store_id)

        if "allow_split" in req:
            allow_split = req.get("allow_split")
            if type(allow_split) is not bool:
                raise ApiError(
                    "INVALID_REQUEST", "allow_split must be a boolean"
                )
        else:
            allow_split = False

        if "allow_substitution" in req:
            allow_substitution = req.get("allow_substitution")
            if type(allow_substitution) is not bool:
                raise ApiError(
                    "INVALID_REQUEST", "allow_substitution must be a boolean"
                )
        else:
            allow_substitution = False

        allow_cross_region = _optional_allow_cross_region(req)
        store_region = self._store_region(store_id)

        raw_dc_id = req.get("dc_id")
        if raw_dc_id is None:
            requested_dc_id = None
        else:
            requested_dc_id = _req_str(req, "dc_id")
            self._require_dc(requested_dc_id)
            # A store with an assigned region may only be served by DCs of
            # that region unless the caller explicitly opts into cross-region
            # sourcing.
            if store_region is not None and not allow_cross_region:
                if self._dc_region(requested_dc_id) != store_region:
                    raise ApiError(
                        "REGION_MISMATCH",
                        "dc %s is not in the region %s of store %s"
                        % (requested_dc_id, store_region, store_id),
                    )

        ttl_days = self._optional_ttl_days(req)
        expires_at = self._expiry_from_ttl(ttl_days)

        explicit_unit_price = self._optional_unit_price(req)
        line_records = self._parse_po_lines(req.get("lines"))
        store_currency = self._store_currency(store_id)
        aggregated = self._sku_totals(line_records)

        for sku_id, quantity_each in aggregated.items():
            mult = self._order_multiple(sku_id)
            if quantity_each % mult != 0:
                raise ApiError(
                    "ORDER_MULTIPLE_VIOLATION",
                    "quantity %d for sku %s is not a multiple of %d"
                    % (quantity_each, sku_id, mult),
                )

        # The FX rate is locked at order time; a non-USD store without an
        # effective (store_currency, "USD") rate is rejected atomically.
        fx_rate_ppm = self._require_fx_rate(
            store_currency, BASE_CURRENCY, self._order_date()
        )
        for record in line_records:
            record["unit_price"] = self._line_unit_price(
                record["sku_id"],
                record["supplier_id"],
                store_currency,
                explicit_unit_price,
            )

        # Substitute-aware reservation: only applies to a single, explicitly
        # chosen DC with all-or-nothing semantics.
        if allow_substitution and requested_dc_id is not None and not allow_split:
            return self._submit_po_with_substitution(
                po_id=po_id,
                store=store,
                store_id=store_id,
                dc_id=requested_dc_id,
                explicit_unit_price=explicit_unit_price,
                currency=store_currency,
                fx_rate_ppm=fx_rate_ppm,
                line_records=line_records,
                aggregated=aggregated,
                expires_at=expires_at,
            )

        # New POs may never reference a discontinued sku.
        for sku_id in aggregated:
            if self._is_discontinued(sku_id):
                raise ApiError(
                    "INVALID_STATE",
                    "sku %s is discontinued" % (sku_id,),
                )

        total_each = sum(aggregated.values())
        line_prices = {}
        supplier_original_costs = {}
        for record in line_records:
            price = record["unit_price"]
            line_prices[(record["sku_id"], record["supplier_id"])] = price
            supplier_id = record["supplier_id"]
            supplier_original_costs[supplier_id] = (
                supplier_original_costs.get(supplier_id, 0)
                + record["quantity_each"] * price
            )
        original_total_cost = sum(supplier_original_costs.values())
        total_cost = self._to_base_amount(original_total_cost, fx_rate_ppm)

        supplier_costs = dict(
            (
                supplier_id,
                self._to_base_amount(amount, fx_rate_ppm),
            )
            for supplier_id, amount in supplier_original_costs.items()
        )
        # Every touched (store, supplier) bucket is checked before any bucket
        # is charged.
        self._check_credit(store, supplier_costs)

        # -------------------------------------------------------------- #
        # DC selection
        # -------------------------------------------------------------- #
        if requested_dc_id is not None:
            dc_id = requested_dc_id
            if self._any_frozen(dc_id, aggregated):
                raise ApiError(
                    "LOCATION_FROZEN",
                    "frozen stock location for dc %s" % (dc_id,),
                )
            if not allow_split:
                available_bucket = dc_available(dc_id)
                for sku_id, quantity_each in aggregated.items():
                    if self._balance(available_bucket, sku_id) < quantity_each:
                        raise ApiError(
                            "INSUFFICIENT_AVAILABILITY",
                            "insufficient available stock for sku %s in %s"
                            % (sku_id, available_bucket),
                        )
        else:
            priority = self._store_dc_priority.get(store_id)
            if priority:
                candidates = list(priority)
            elif store_region is not None:
                # A regionally assigned store without explicit DC affinity may
                # be served by any DC (subject to the regional restriction).
                candidates = [dc["dc_id"] for dc in self._dcs.values()]
            else:
                raise ApiError(
                    "NO_DC_AFFINITY",
                    "store %s has no DC affinity configured" % (store_id,),
                )
            if store_region is not None and not allow_cross_region:
                candidates = [
                    candidate
                    for candidate in candidates
                    if self._dc_region(candidate) == store_region
                ]
                if not candidates:
                    raise ApiError(
                        "NO_ELIGIBLE_DC_IN_REGION",
                        "no eligible DC in region %s for store %s"
                        % (store_region, store_id),
                    )
            dc_id = None
            if allow_split:
                best_score = -1
                for candidate in candidates:
                    if self._any_frozen(candidate, aggregated):
                        continue
                    score = self._immediate_total(candidate, aggregated)
                    if score > best_score:
                        best_score = score
                        dc_id = candidate
            else:
                for candidate in candidates:
                    if self._any_frozen(candidate, aggregated):
                        continue
                    if self._can_fulfill_all(candidate, aggregated):
                        dc_id = candidate
                        break
            if dc_id is None:
                raise ApiError(
                    "NO_ELIGIBLE_DC",
                    "no eligible DC for store %s" % (store_id,),
                )

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)

        # -------------------------------------------------------------- #
        # All-or-nothing path (allow_split is False)
        # -------------------------------------------------------------- #
        if not allow_split:
            for index, (sku_id, quantity_each) in enumerate(
                aggregated.items(), start=1
            ):
                movement_id = self._unique_movement_id("PO:%s:L%d" % (po_id, index))
                self._apply_movement(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    sku_id,
                    quantity_each,
                    cause_id=po_id,
                )

            for supplier_id, cost in supplier_costs.items():
                self._charge_store_credit(store_id, supplier_id, cost)

            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_RESERVED,
                "total_cost": total_cost,
                "lines": self._lines_payload(aggregated.items()),
            }
            self._pos[po_id] = po
            self._remember_po_prices(
                po_id, line_prices, explicit_unit_price
            )
            self._record_po_line_breakdown(po_id, line_records)
            self._record_po_credit_charges(po_id, supplier_costs)
            self._record_po_pricing(
                po_id, store_currency, original_total_cost, fx_rate_ppm
            )
            if expires_at is not None:
                self._po_expires_at[po_id] = expires_at
            self._emit_event(
                EVENT_PO_RESERVED,
                po_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=self._single_sku_id(aggregated.keys()),
                quantity_each=total_each,
                amount=total_cost,
            )
            return copy.deepcopy(po)

        # -------------------------------------------------------------- #
        # Split / backorder path (allow_split is True)
        # -------------------------------------------------------------- #
        immediate = []
        backorder = []
        available_remaining = {}
        for record in line_records:
            sku_id = record["sku_id"]
            requested_each = record["quantity_each"]
            if sku_id not in available_remaining:
                available_each = self._balance(available_bucket, sku_id)
                if available_each < 0:
                    available_each = 0
                available_remaining[sku_id] = available_each
            available_each = available_remaining[sku_id]
            immediate_each = min(available_each, requested_each)
            mult = self._order_multiple(sku_id)
            if mult > 1:
                immediate_each = (immediate_each // mult) * mult
            shortfall_each = requested_each - immediate_each
            available_remaining[sku_id] = available_each - immediate_each
            if immediate_each > 0:
                immediate.append(
                    {
                        "sku_id": sku_id,
                        "supplier_id": record["supplier_id"],
                        "quantity_each": immediate_each,
                        "unit_price": record["unit_price"],
                    }
                )
            if shortfall_each > 0:
                backorder.append(
                    {
                        "sku_id": sku_id,
                        "supplier_id": record["supplier_id"],
                        "quantity_each": shortfall_each,
                        "unit_price": record["unit_price"],
                    }
                )

        immediate_total = sum(record["quantity_each"] for record in immediate)
        backorder_total = sum(record["quantity_each"] for record in backorder)
        immediate_original_cost = sum(
            record["quantity_each"] * record["unit_price"]
            for record in immediate
        )
        backorder_original_cost = sum(
            record["quantity_each"] * record["unit_price"]
            for record in backorder
        )
        immediate_cost = self._to_base_amount(
            immediate_original_cost, fx_rate_ppm
        )
        backorder_cost = self._to_base_amount(
            backorder_original_cost, fx_rate_ppm
        )
        immediate_original_costs = {}
        for record in immediate:
            supplier_id = record["supplier_id"]
            immediate_original_costs[supplier_id] = (
                immediate_original_costs.get(supplier_id, 0)
                + record["quantity_each"] * record["unit_price"]
            )
        immediate_costs = dict(
            (
                supplier_id,
                self._to_base_amount(amount, fx_rate_ppm),
            )
            for supplier_id, amount in immediate_original_costs.items()
        )

        if not backorder:
            # Full availability: single RESERVED PO.
            for index, record in enumerate(immediate, start=1):
                movement_id = self._unique_movement_id("PO:%s:L%d" % (po_id, index))
                self._apply_movement(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    record["sku_id"],
                    record["quantity_each"],
                    cause_id=po_id,
                )
            for supplier_id, cost in immediate_costs.items():
                self._charge_store_credit(store_id, supplier_id, cost)
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_RESERVED,
                "total_cost": immediate_cost,
                "lines": self._lines_payload(aggregated.items()),
            }
            self._pos[po_id] = po
            self._remember_po_prices(
                po_id, line_prices, explicit_unit_price
            )
            self._record_po_line_breakdown(po_id, immediate)
            self._record_po_credit_charges(po_id, immediate_costs)
            self._record_po_pricing(
                po_id, store_currency, immediate_original_cost, fx_rate_ppm
            )
            if expires_at is not None:
                self._po_expires_at[po_id] = expires_at
            self._emit_event(
                EVENT_PO_RESERVED,
                po_id,
                store_id=store_id,
                dc_id=dc_id,
                sku_id=self._single_sku_id(aggregated.keys()),
                quantity_each=immediate_total,
                amount=immediate_cost,
            )
            return copy.deepcopy(po)

        if not immediate:
            # Zero availability: single BACKORDERED PO.
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_BACKORDERED,
                "total_cost": 0,
                "lines": self._lines_payload(aggregated.items()),
            }
            self._pos[po_id] = po
            self._remember_po_prices(
                po_id, line_prices, explicit_unit_price
            )
            self._record_po_line_breakdown(po_id, backorder)
            self._record_po_pricing(
                po_id, store_currency, 0, fx_rate_ppm
            )
            return copy.deepcopy(po)

        # Partial availability: split into immediate and backorder children.
        child_a_id = "%s-A" % (po_id,)
        child_b_id = "%s-B" % (po_id,)
        if child_a_id in self._pos or child_b_id in self._pos:
            raise ApiError(
                "DUPLICATE_ID", "po already exists: %s" % (po_id,)
            )

        for index, record in enumerate(immediate, start=1):
            movement_id = self._unique_movement_id(
                "PO:%s:L%d" % (child_a_id, index)
            )
            self._apply_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                record["sku_id"],
                record["quantity_each"],
                cause_id=child_a_id,
            )
        for supplier_id, cost in immediate_costs.items():
            self._charge_store_credit(store_id, supplier_id, cost)

        root = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_SPLIT,
            "total_cost": immediate_cost,
            "lines": self._lines_payload_from_records(line_records),
            "children": [child_a_id, child_b_id],
        }
        child_a = {
            "po_id": child_a_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": immediate_cost,
            "lines": self._lines_payload_from_records(immediate),
        }
        child_b = {
            "po_id": child_b_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_BACKORDERED,
            "total_cost": backorder_cost,
            "lines": self._lines_payload_from_records(backorder),
        }
        self._pos[po_id] = root
        self._pos[child_a_id] = child_a
        self._pos[child_b_id] = child_b
        self._remember_po_prices(po_id, line_prices, explicit_unit_price)
        self._remember_po_prices(
            child_a_id, line_prices, explicit_unit_price
        )
        self._remember_po_prices(
            child_b_id, line_prices, explicit_unit_price
        )
        self._po_parent[child_a_id] = po_id
        self._po_parent[child_b_id] = po_id
        self._record_po_line_breakdown(po_id, line_records)
        self._record_po_line_breakdown(child_a_id, immediate)
        self._record_po_line_breakdown(child_b_id, backorder)
        self._record_po_credit_charges(child_a_id, immediate_costs)
        self._record_po_pricing(
            po_id, store_currency, immediate_original_cost, fx_rate_ppm
        )
        self._record_po_pricing(
            child_a_id, store_currency, immediate_original_cost, fx_rate_ppm
        )
        self._record_po_pricing(
            child_b_id,
            store_currency,
            backorder_original_cost,
            fx_rate_ppm,
        )
        if expires_at is not None:
            # TTL applies to the RESERVED child only.
            self._po_expires_at[child_a_id] = expires_at
        self._emit_event(
            EVENT_PO_RESERVED,
            child_a_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=self._single_sku_id(
                record["sku_id"] for record in immediate
            ),
            quantity_each=immediate_total,
            amount=immediate_cost,
        )
        return copy.deepcopy(root)

    def _op_get_po(self, req):
        po_id = _req_str(req, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))
        return copy.deepcopy(po)

    # ------------------------------------------------------------------ #
    # Part 1: ledger reconciliation and drift handling
    # ------------------------------------------------------------------ #

    def _op_inject_balance_drift(self, req):
        bucket = _req_str(req, "bucket")
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        delta_each = _req_strict_int(req, "delta_each")
        if delta_each == 0:
            raise ApiError("INVALID_INTEGER", "delta_each must be non-zero")
        new_balance = self._balance(bucket, sku_id) + delta_each
        self._balances[(bucket, sku_id)] = new_balance
        # Keep the bin sub-ledger inside the (drifted) available balance so
        # the conservation invariant still holds for the materialized ledger.
        drift_dc_id = self._dc_available_dc_id(bucket)
        if drift_dc_id is not None:
            self._trim_bins_to_available(drift_dc_id, sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": new_balance,
        }

    def _op_reconcile_sku(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)

        available_materialized = self._balance(available_bucket, sku_id)
        available_replayed = self._replayed_balance(available_bucket, sku_id)
        reserved_materialized = self._balance(reserved_bucket, sku_id)
        reserved_replayed = self._replayed_balance(reserved_bucket, sku_id)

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
            "frozen": self._is_frozen(dc_id, sku_id),
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def _op_rebuild_projection(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        available_replayed = self._replayed_balance(available_bucket, sku_id)
        reserved_replayed = self._replayed_balance(reserved_bucket, sku_id)

        self._balances[(available_bucket, sku_id)] = available_replayed
        self._balances[(reserved_bucket, sku_id)] = reserved_replayed
        self._trim_bins_to_available(dc_id, sku_id)
        self._frozen.discard((dc_id, sku_id))
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_replayed,
            "reserved_each": reserved_replayed,
        }

    # ------------------------------------------------------------------ #
    # Part 2: store-to-DC affinity routing
    # ------------------------------------------------------------------ #

    def _op_set_store_dc_affinity(self, req):
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)
        raw_priority = req.get("dc_priority")
        if not isinstance(raw_priority, list) or not raw_priority:
            raise ApiError(
                "INVALID_REQUEST", "dc_priority must be a non-empty list"
            )
        priority = []
        seen = set()
        for entry in raw_priority:
            if not isinstance(entry, str) or not entry.strip():
                raise ApiError(
                    "INVALID_REQUEST",
                    "dc_priority entries must be non-empty strings",
                )
            candidate = entry.strip()
            self._require_dc(candidate)
            if candidate in seen:
                raise ApiError(
                    "INVALID_REQUEST",
                    "dc_priority must not contain duplicates",
                )
            seen.add(candidate)
            priority.append(candidate)
        self._store_dc_priority[store_id] = priority
        return {"store_id": store_id, "dc_priority": list(priority)}

    # ------------------------------------------------------------------ #
    # Part 4: inbound supplier receiving
    # ------------------------------------------------------------------ #

    def _op_create_supplier_po(self, req):
        spo_id = _req_str(req, "spo_id")
        if spo_id in self._supplier_pos:
            raise ApiError("DUPLICATE_ID", "supplier po already exists: %s" % (spo_id,))
        supplier_id = _req_str(req, "supplier_id")
        if supplier_id not in self._suppliers:
            raise ApiError(
                "SUPPLIER_NOT_FOUND", "unknown supplier_id: %s" % (supplier_id,)
            )
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        if self._is_discontinued(sku_id):
            raise ApiError(
                "INVALID_STATE", "sku %s is discontinued" % (sku_id,)
            )
        units_per_case, cases_per_pallet, _ = self._resolve_supplier_pack(
            sku, supplier_id
        )
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        ordered_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )

        moq_each = self._supplier_moq.get((sku_id, supplier_id), 1)
        if ordered_each < moq_each:
            raise ApiError(
                "MOQ_VIOLATION",
                "ordered quantity %d for sku %s is below MOQ %d for supplier %s"
                % (ordered_each, sku_id, moq_each, supplier_id),
            )
        if ordered_each % units_per_case != 0:
            raise ApiError(
                "CASE_MULTIPLE_VIOLATION",
                "ordered quantity %d for sku %s is not a multiple of %d units per case"
                % (ordered_each, sku_id, units_per_case),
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
        return copy.deepcopy(spo)

    def _op_acknowledge_supplier_po(self, req):
        spo_id = _req_str(req, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError("SPO_NOT_FOUND", "unknown spo_id: %s" % (spo_id,))
        if spo["status"] != SPO_STATUS_CREATED:
            raise ApiError(
                "INVALID_STATE",
                "supplier po %s is %s" % (spo_id, spo["status"]),
            )
        spo["status"] = SPO_STATUS_ACKNOWLEDGED
        return copy.deepcopy(spo)

    def _op_receive_supplier_goods(self, req):
        grn_id = _req_str(req, "grn_id")
        if grn_id in self._grn_ids:
            raise ApiError("DUPLICATE_ID", "grn already exists: %s" % (grn_id,))
        spo_id = _req_str(req, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError("SPO_NOT_FOUND", "unknown spo_id: %s" % (spo_id,))
        if spo["status"] not in (
            SPO_STATUS_ACKNOWLEDGED,
            SPO_STATUS_PARTIALLY_RECEIVED,
        ):
            raise ApiError(
                "INVALID_STATE",
                "supplier po %s is %s" % (spo_id, spo["status"]),
            )
        sku = self._require_sku(spo["sku_id"])
        units_per_case, cases_per_pallet, _ = self._resolve_supplier_pack(
            sku, spo["supplier_id"]
        )
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        quantity_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )

        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise ApiError(
                "OVER_RECEIPT",
                "receipt of %d exceeds ordered %d" % (quantity_each, spo["ordered_each"]),
            )

        dc_id = spo["dc_id"]
        movement_id = self._unique_movement_id("GRN:%s" % (grn_id,))
        self._apply_movement(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available(dc_id),
            spo["sku_id"],
            quantity_each,
            cause_id=spo_id,
        )
        self._grn_ids.add(grn_id)

        spo["received_each"] += quantity_each
        if spo["received_each"] == spo["ordered_each"]:
            spo["status"] = SPO_STATUS_RECEIVED
        else:
            spo["status"] = SPO_STATUS_PARTIALLY_RECEIVED

        self._emit_event(
            EVENT_SPO_RECEIVED,
            spo_id,
            dc_id=dc_id,
            sku_id=spo["sku_id"],
            quantity_each=quantity_each,
            amount=0,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": spo["sku_id"],
            "received_each": quantity_each,
            "total_received_each": spo["received_each"],
            "status": spo["status"],
        }

    # ------------------------------------------------------------------ #
    # Part 4b: dock-to-staging cross-docking
    # ------------------------------------------------------------------ #

    def _po_unit_price_for(self, po):
        """Return the unit price recorded for a store PO."""
        po_id = po.get("po_id")
        if po_id in self._po_unit_price:
            return self._po_unit_price[po_id]
        prices = self._po_line_prices.get(po_id)
        if prices:
            uniform = self._uniform_price(prices)
            if uniform is not None:
                return uniform
        total_each = 0
        for line in po.get("lines", []):
            total_each += line["quantity_each"]
        total_cost = po.get("total_cost", 0)
        if total_each > 0 and total_cost % total_each == 0:
            return total_cost // total_each
        return 0

    def _op_receive_cross_dock(self, req):
        grn_id = _req_str(req, "grn_id")
        if grn_id in self._grn_ids:
            raise ApiError("DUPLICATE_ID", "grn already exists: %s" % (grn_id,))

        spo_id = _req_str(req, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise ApiError("SPO_NOT_FOUND", "unknown spo_id: %s" % (spo_id,))
        if spo["status"] not in (
            SPO_STATUS_ACKNOWLEDGED,
            SPO_STATUS_PARTIALLY_RECEIVED,
        ):
            raise ApiError(
                "INVALID_STATE",
                "supplier po %s is %s" % (spo_id, spo["status"]),
            )

        target_po_id = _req_str(req, "target_po_id")
        target_po = self._pos.get(target_po_id)
        if target_po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (target_po_id,))
        if target_po["status"] != PO_STATUS_BACKORDERED:
            raise ApiError(
                "INVALID_STATE",
                "po %s is %s" % (target_po_id, target_po["status"]),
            )

        dc_id = spo["dc_id"]
        sku_id = spo["sku_id"]
        if target_po["dc_id"] != dc_id:
            raise ApiError(
                "PO_MISMATCH",
                "po %s is served by dc %s, not %s"
                % (target_po_id, target_po["dc_id"], dc_id),
            )
        matching_indexes = [
            index
            for index, line in enumerate(target_po["lines"])
            if line["sku_id"] == sku_id
        ]
        if len(matching_indexes) != 1:
            raise ApiError(
                "LINE_MISMATCH",
                "po %s does not have exactly one line for sku %s"
                % (target_po_id, sku_id),
            )
        line_index = matching_indexes[0]
        if self._is_frozen(dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN", "frozen stock location for dc %s" % (dc_id,)
            )

        sku = self._require_sku(sku_id)
        units_per_case, cases_per_pallet, _ = self._resolve_supplier_pack(
            sku, spo["supplier_id"]
        )
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        quantity_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )

        if spo["received_each"] + quantity_each > spo["ordered_each"]:
            raise ApiError(
                "OVER_RECEIPT",
                "receipt of %d exceeds ordered %d"
                % (quantity_each, spo["ordered_each"]),
            )

        line_each = target_po["lines"][line_index]["quantity_each"]
        if quantity_each > line_each:
            raise ApiError(
                "OVER_FULFILL",
                "cross-dock of %d exceeds backordered %d on po %s"
                % (quantity_each, line_each, target_po_id),
            )

        unit_price = self._po_unit_price_for(target_po)
        line_price = self._po_line_price_for(target_po_id, sku_id, None)
        if line_price is not None:
            unit_price = line_price
        fx_rate_ppm = self._po_rate_ppm(target_po_id)
        store_id = target_po["store_id"]
        store = self._stores.get(store_id)
        if store is None:
            raise ApiError(
                "STORE_NOT_FOUND", "unknown store_id: %s" % (store_id,)
            )
        original_total_cost = quantity_each * unit_price
        total_cost = self._to_base_amount(original_total_cost, fx_rate_ppm)
        credit_supplier_id = self._po_line_supplier(target_po_id, sku_id)
        self._check_credit(store, {credit_supplier_id: total_cost})

        # Determine the staging outcome before mutating anything.
        if quantity_each == line_each:
            staged_po_id = target_po_id
            remaining_backorder = 0
            partial_n = None
        else:
            remaining_backorder = line_each - quantity_each
            partial_n = self._cross_dock_partial_counts.get(target_po_id, 0) + 1
            staged_po_id = "%s-CD-%d" % (target_po_id, partial_n)
            if staged_po_id in self._pos:
                raise ApiError(
                    "DUPLICATE_ID", "po already exists: %s" % (staged_po_id,)
                )

        # ---- All validations passed: apply mutations atomically. -------- #
        inbound_dock_bucket = dc_inbound_dock(dc_id)
        staging_bucket = dc_outbound_staging(dc_id)
        first_movement_id = self._unique_movement_id("GRN:%s" % (grn_id,))
        self._apply_movement(
            first_movement_id,
            EXTERNAL_VENDOR,
            inbound_dock_bucket,
            sku_id,
            quantity_each,
            cause_id=spo_id,
        )
        second_movement_id = self._unique_movement_id("GRN:%s:STAGE" % (grn_id,))
        self._apply_movement(
            second_movement_id,
            inbound_dock_bucket,
            staging_bucket,
            sku_id,
            quantity_each,
            cause_id=spo_id,
        )
        self._grn_ids.add(grn_id)

        spo["received_each"] += quantity_each
        if spo["received_each"] == spo["ordered_each"]:
            spo["status"] = SPO_STATUS_RECEIVED
        else:
            spo["status"] = SPO_STATUS_PARTIALLY_RECEIVED

        self._charge_store_credit(store_id, credit_supplier_id, total_cost)

        if partial_n is None:
            # Full cross-dock: the target PO itself becomes the staged PO.
            target_po["status"] = PO_STATUS_STAGED
            target_po["staged_po_id"] = staged_po_id
            target_po["remaining_backorder_each"] = 0
            charges = self._po_credit_charges.setdefault(target_po_id, {})
            charges[credit_supplier_id] = (
                charges.get(credit_supplier_id, 0) + total_cost
            )
        else:
            target_po["lines"][line_index]["quantity_each"] = remaining_backorder
            remaining_original_cost = (
                remaining_backorder * unit_price if remaining_backorder > 0 else 0
            )
            target_po["total_cost"] = self._to_base_amount(
                remaining_original_cost, fx_rate_ppm
            )
            target_po["staged_po_id"] = staged_po_id
            target_po["remaining_backorder_each"] = remaining_backorder
            self._cross_dock_partial_counts[target_po_id] = partial_n
            target_pricing = self._po_pricing.get(target_po_id)
            child_currency = (
                target_pricing["currency"]
                if target_pricing is not None
                else self._store_currency(store_id)
            )
            self._record_po_pricing(
                target_po_id,
                child_currency,
                remaining_original_cost,
                fx_rate_ppm,
            )
            child = {
                "po_id": staged_po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": PO_STATUS_STAGED,
                "total_cost": total_cost,
                "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
            }
            self._pos[staged_po_id] = child
            self._po_unit_price[staged_po_id] = unit_price
            self._po_line_prices[staged_po_id] = {
                (sku_id, credit_supplier_id): unit_price
            }
            self._record_po_pricing(
                staged_po_id, child_currency, original_total_cost, fx_rate_ppm
            )
            self._record_po_line_breakdown(
                staged_po_id,
                [
                    {
                        "sku_id": sku_id,
                        "supplier_id": credit_supplier_id,
                        "quantity_each": quantity_each,
                    }
                ],
            )
            self._record_po_credit_charges(
                staged_po_id, {credit_supplier_id: total_cost}
            )

        self._emit_event(
            EVENT_PO_STAGED,
            staged_po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_cost,
        )
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "target_po_id": target_po_id,
            "staged_po_id": staged_po_id,
            "staged_each": quantity_each,
            "remaining_backorder_each": remaining_backorder,
            "spo_status": spo["status"],
        }

    # ------------------------------------------------------------------ #
    # Part 5: WMS dispatch ingestion and idempotency
    # ------------------------------------------------------------------ #

    @staticmethod
    def _idempotent_replay(
        by_event,
        by_idem,
        event_id,
        idempotency_key,
        po_id,
        shipment_id,
        label,
    ):
        """Resolve an idempotent replay, or reject a conflicting reuse.

        A replay is accepted only when `event_id` and `idempotency_key` both
        resolve to the very same earlier event and the payload (`po_id`,
        `shipment_id`) matches it exactly. Reusing a seen identifier with a
        different payload, or mixing identifiers from different events, is
        rejected as an IDEMPOTENCY_CONFLICT with zero state change.
        """
        record = by_event.get(event_id)
        keyed = by_idem.get(idempotency_key)
        if record is None and keyed is None:
            return None
        if (
            record is not None
            and record is keyed
            and record["po_id"] == po_id
            and record["shipment_id"] == shipment_id
        ):
            return copy.deepcopy(record["response"])
        raise ApiError(
            "IDEMPOTENCY_CONFLICT",
            "%s %s conflicts with an earlier event" % (label, event_id),
        )

    def _op_ingest_wms_dispatch(self, req):
        event_id = _req_str(req, "event_id")
        idempotency_key = _req_str(req, "idempotency_key")
        po_id = _req_str(req, "po_id")
        shipment_id = _req_str(req, "shipment_id")

        replayed = self._idempotent_replay(
            self._dispatch_by_event,
            self._dispatch_by_idem,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
            "wms dispatch",
        )
        if replayed is not None:
            return replayed

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))

        status = po["status"]
        if status == PO_STATUS_RESERVED:
            reserved_bucket = dc_reserved(po["dc_id"])
            total_dispatched_each = 0
            for index, line in enumerate(po["lines"], start=1):
                quantity_each = line["quantity_each"]
                movement_id = self._unique_movement_id(
                    "DISPATCH:%s:L%d" % (event_id, index)
                )
                self._apply_movement(
                    movement_id,
                    reserved_bucket,
                    IN_TRANSIT,
                    line["sku_id"],
                    quantity_each,
                    cause_id=po_id,
                )
                total_dispatched_each += quantity_each

            po["status"] = PO_STATUS_DISPATCHED
            self._po_shipment_ids[po_id] = shipment_id
            self._lot_reserved_to_in_transit(po)

            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "dc_id": po["dc_id"],
                "status": PO_STATUS_DISPATCHED,
                "total_dispatched_each": total_dispatched_each,
            }
        elif status == PO_STATUS_STAGED:
            staging_bucket = dc_outbound_staging(po["dc_id"])
            total_dispatched_each = 0
            for index, line in enumerate(po["lines"], start=1):
                quantity_each = line["quantity_each"]
                movement_id = self._unique_movement_id(
                    "DISPATCH:%s:L%d" % (event_id, index)
                )
                self._apply_movement(
                    movement_id,
                    staging_bucket,
                    IN_TRANSIT,
                    line["sku_id"],
                    quantity_each,
                    cause_id=po_id,
                )
                total_dispatched_each += quantity_each

            po["status"] = PO_STATUS_DISPATCHED
            self._po_shipment_ids[po_id] = shipment_id

            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "dc_id": po["dc_id"],
                "status": PO_STATUS_DISPATCHED,
                "total_dispatched_each": total_dispatched_each,
            }
        elif status == PO_STATUS_RECEIPT_PENDING_DISPATCH:
            pending = self._pending_receipts.get(po_id)
            if pending is None:
                raise ApiError(
                    "INVALID_STATE",
                    "po %s has no pending receipt: %s" % (po_id, status),
                )
            if pending["shipment_id"] != shipment_id:
                raise ApiError(
                    "SHIPMENT_MISMATCH",
                    "shipment %s does not match pending receipt shipment %s for po %s"
                    % (shipment_id, pending["shipment_id"], po_id),
                )

            reserved_bucket = dc_reserved(po["dc_id"])
            target_bucket = store_on_hand(po["store_id"])
            receipt_event_id = pending["event_id"]
            total_dispatched_each = 0
            # Dispatch leg: DC reserved -> IN_TRANSIT.
            for index, line in enumerate(po["lines"], start=1):
                quantity_each = line["quantity_each"]
                dispatch_movement_id = self._unique_movement_id(
                    "DISPATCH:%s:L%d" % (event_id, index)
                )
                self._apply_movement(
                    dispatch_movement_id,
                    reserved_bucket,
                    IN_TRANSIT,
                    line["sku_id"],
                    quantity_each,
                    cause_id=po_id,
                )
                total_dispatched_each += quantity_each
            # Receipt leg: IN_TRANSIT -> store on-hand (the deferred receipt).
            for index, line in enumerate(po["lines"], start=1):
                receipt_movement_id = self._unique_movement_id(
                    "RECEIPT:%s:L%d" % (receipt_event_id, index)
                )
                self._apply_movement(
                    receipt_movement_id,
                    IN_TRANSIT,
                    target_bucket,
                    line["sku_id"],
                    line["quantity_each"],
                    cause_id=po_id,
                )

            po["status"] = PO_STATUS_DELIVERED
            self._po_shipment_ids[po_id] = shipment_id
            self._lot_reserved_to_in_transit(po)
            self._lot_in_transit_to_store(po, pending["store_id"])

            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "dc_id": po["dc_id"],
                "status": PO_STATUS_DELIVERED,
                "total_dispatched_each": total_dispatched_each,
            }
        else:
            raise ApiError(
                "INVALID_STATE", "po %s is %s" % (po_id, status)
            )

        record = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "response": copy.deepcopy(data),
        }
        self._dispatch_by_event[event_id] = record
        self._dispatch_by_idem[idempotency_key] = record
        self._emit_event(
            EVENT_PO_DISPATCHED,
            po_id,
            store_id=po["store_id"],
            dc_id=po["dc_id"],
            sku_id=self._po_single_sku_id(po),
            quantity_each=total_dispatched_each,
            amount=po.get("total_cost", 0),
        )
        return data

    # ------------------------------------------------------------------ #
    # Part 5b: store receipt ingestion (order-independent)
    # ------------------------------------------------------------------ #

    def _op_ingest_store_receipt(self, req):
        event_id = _req_str(req, "event_id")
        idempotency_key = _req_str(req, "idempotency_key")
        po_id = _req_str(req, "po_id")
        shipment_id = _req_str(req, "shipment_id")

        replayed = self._idempotent_replay(
            self._receipt_by_event,
            self._receipt_by_idem,
            event_id,
            idempotency_key,
            po_id,
            shipment_id,
            "store receipt",
        )
        if replayed is not None:
            return replayed

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))

        status = po["status"]
        store_id = po["store_id"]
        total_received_each = sum(
            line["quantity_each"] for line in po["lines"]
        )

        if status == PO_STATUS_DISPATCHED:
            dispatched_shipment = self._po_shipment_ids.get(po_id)
            if dispatched_shipment != shipment_id:
                raise ApiError(
                    "SHIPMENT_MISMATCH",
                    "shipment %s does not match dispatched shipment %s for po %s"
                    % (shipment_id, dispatched_shipment, po_id),
                )
            target_bucket = store_on_hand(store_id)
            for index, line in enumerate(po["lines"], start=1):
                movement_id = self._unique_movement_id(
                    "RECEIPT:%s:L%d" % (event_id, index)
                )
                self._apply_movement(
                    movement_id,
                    IN_TRANSIT,
                    target_bucket,
                    line["sku_id"],
                    line["quantity_each"],
                    cause_id=po_id,
                )
            po["status"] = PO_STATUS_DELIVERED
            self._lot_in_transit_to_store(po, store_id)
            self._emit_event(
                EVENT_GOODS_RECEIVED,
                po_id,
                store_id=store_id,
                dc_id=po["dc_id"],
                sku_id=self._po_single_sku_id(po),
                quantity_each=total_received_each,
                amount=po.get("total_cost", 0),
            )
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": PO_STATUS_DELIVERED,
                "total_received_each": total_received_each,
                "anomaly": None,
            }
        elif status == PO_STATUS_RESERVED:
            # Out-of-order: the receipt arrived before the dispatch. Do not
            # move any stock yet -- IN_TRANSIT must never go negative.
            self._pending_receipts[po_id] = {
                "shipment_id": shipment_id,
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "store_id": store_id,
                "total_received_each": total_received_each,
            }
            po["status"] = PO_STATUS_RECEIPT_PENDING_DISPATCH
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": PO_STATUS_RECEIPT_PENDING_DISPATCH,
                "total_received_each": total_received_each,
                "anomaly": "OUT_OF_ORDER_RECEIPT",
            }
        else:
            raise ApiError(
                "INVALID_STATE", "po %s is %s" % (po_id, status)
            )

        record = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "response": copy.deepcopy(data),
        }
        self._receipt_by_event[event_id] = record
        self._receipt_by_idem[idempotency_key] = record
        return data

    # ------------------------------------------------------------------ #
    # Part 5c: store receipt discrepancies and reverse logistics (RMA)
    # ------------------------------------------------------------------ #

    def _op_record_store_discrepancy_receipt(self, req):
        receipt_id = _req_str(req, "receipt_id")
        if receipt_id in self._discrepancy_receipt_ids:
            raise ApiError(
                "DUPLICATE_ID", "receipt already exists: %s" % (receipt_id,)
            )
        po_id = _req_str(req, "po_id")
        sku_id = _req_str(req, "sku_id")
        good_each = _req_non_negative_int(req, "good_each")
        damaged_each = _req_non_negative_int(req, "damaged_each")

        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))
        if po["status"] != PO_STATUS_DISPATCHED:
            raise ApiError(
                "INVALID_STATE", "po %s is %s" % (po_id, po["status"])
            )

        shipped_each = 0
        matched = False
        for line in po["lines"]:
            if line["sku_id"] == sku_id:
                shipped_each += line["quantity_each"]
                matched = True
        if not matched:
            raise ApiError(
                "SKU_NOT_IN_PO",
                "po %s has no line for sku %s" % (po_id, sku_id),
            )

        if good_each + damaged_each > shipped_each:
            raise ApiError(
                "OVER_RECEIPT",
                "receipt of %d exceeds shipped %d"
                % (good_each + damaged_each, shipped_each),
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each
        store_id = po["store_id"]

        if good_each > 0:
            self._apply_movement(
                self._unique_movement_id("DISCREPANCY:%s:GOOD" % (receipt_id,)),
                IN_TRANSIT,
                store_on_hand(store_id),
                sku_id,
                good_each,
                cause_id=po_id,
            )
        if loss_each > 0:
            self._apply_movement(
                self._unique_movement_id("DISCREPANCY:%s:LOSS" % (receipt_id,)),
                IN_TRANSIT,
                LOSS_UNSELLABLE,
                sku_id,
                loss_each,
                cause_id=po_id,
            )

        if loss_each > 0:
            status = PO_STATUS_DELIVERED_WITH_DISCREPANCY
        else:
            status = PO_STATUS_DELIVERED
        po["status"] = status
        self._lot_consume_discrepancy(
            po, store_id, sku_id, good_each, loss_each
        )
        self._discrepancy_receipt_ids.add(receipt_id)

        unit_price = self._po_unit_price_for(po)
        line_price = self._po_line_price_for(po_id, sku_id, None)
        if line_price is not None:
            unit_price = line_price
        self._emit_event(
            EVENT_DISCREPANCY_RECORDED,
            po_id,
            store_id=store_id,
            dc_id=po["dc_id"],
            sku_id=sku_id,
            quantity_each=loss_each,
            amount=self._to_base_amount(
                loss_each * unit_price, self._po_rate_ppm(po_id)
            ),
        )

        return {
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

    def _op_create_rma(self, req):
        rma_id = _req_str(req, "rma_id")
        if rma_id in self._rmas:
            raise ApiError("DUPLICATE_ID", "rma already exists: %s" % (rma_id,))
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        unit_credit = _req_non_negative_int(req, "unit_credit")
        reason = _req_str(req, "reason")

        quantity_each = _to_each(sku, quantity, unit)
        source_bucket = store_on_hand(store_id)
        if self._balance(source_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s" % (source_bucket, sku_id),
            )

        self._apply_movement(
            self._unique_movement_id("RMA:%s:CREATE" % (rma_id,)),
            source_bucket,
            dc_quarantine(dc_id),
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )

        total_credit = quantity_each * unit_credit
        rma = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": total_credit,
            "reason": reason,
            "status": RMA_STATUS_IN_QUARANTINE,
        }
        self._rmas[rma_id] = rma
        self._emit_event(
            EVENT_RMA_CREATED,
            rma_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=total_credit,
        )
        return copy.deepcopy(rma)

    def _op_dispose_rma(self, req):
        rma_id = _req_str(req, "rma_id")
        disposition = req.get("disposition")
        if not isinstance(disposition, str) or disposition not in DISPOSITIONS:
            raise ApiError(
                "INVALID_DISPOSITION",
                "disposition must be one of RESTOCK, RETURN_TO_VENDOR",
            )
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise ApiError("RMA_NOT_FOUND", "unknown rma_id: %s" % (rma_id,))
        if rma["status"] != RMA_STATUS_IN_QUARANTINE:
            raise ApiError(
                "INVALID_STATE", "rma %s is %s" % (rma_id, rma["status"])
            )

        sku_id = rma["sku_id"]
        dc_id = rma["dc_id"]
        quantity_each = rma["quantity_each"]
        quarantine_bucket = dc_quarantine(dc_id)
        sku = self._require_sku(sku_id)

        if disposition == DISPOSITION_RESTOCK:
            if self._is_frozen(dc_id, sku_id):
                raise ApiError(
                    "LOCATION_FROZEN",
                    "frozen stock location for dc %s" % (dc_id,),
                )
            target_bucket = dc_available(dc_id)
            new_status = RMA_STATUS_RESTOCKED
        else:
            target_bucket = vendor_credit(sku["supplier_id"])
            new_status = RMA_STATUS_RETURNED_TO_VENDOR

        if self._balance(quarantine_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (quarantine_bucket, sku_id),
            )

        self._apply_movement(
            self._unique_movement_id("RMA:%s:DISPOSE" % (rma_id,)),
            quarantine_bucket,
            target_bucket,
            sku_id,
            quantity_each,
            cause_id=rma_id,
        )
        rma["status"] = new_status

        store_id = rma["store_id"]
        self._refund_store_credit(
            store_id, sku["supplier_id"], rma["total_credit"]
        )
        store_credit_used = self._store_credit_used_total(store_id)

        self._emit_event(
            EVENT_RMA_DISPOSED,
            rma_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            amount=rma["total_credit"],
        )

        data = copy.deepcopy(rma)
        data["store_credit_used"] = store_credit_used
        return data

    # ------------------------------------------------------------------ #
    # Part 6: inter-DC stock transfers
    # ------------------------------------------------------------------ #

    def _require_transfer(self, transfer_id):
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise ApiError("TRANSFER_NOT_FOUND", "unknown transfer_id: %s" % (transfer_id,))
        return transfer

    def _op_initiate_dc_transfer(self, req):
        transfer_id = _req_str(req, "transfer_id")
        if transfer_id in self._transfers:
            raise ApiError(
                "DUPLICATE_ID", "transfer already exists: %s" % (transfer_id,)
            )
        from_dc_id = _req_str(req, "from_dc_id")
        from_dc = self._require_dc(from_dc_id)
        to_dc_id = _req_str(req, "to_dc_id")
        to_dc = self._require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise ApiError(
                "INVALID_REQUEST",
                "from_dc_id and to_dc_id must be distinct",
            )
        if from_dc["region"] != to_dc["region"]:
            raise ApiError(
                "TRANSFER_REGION_MISMATCH",
                "dc %s (%s) and dc %s (%s) are in different regions"
                % (from_dc_id, from_dc["region"], to_dc_id, to_dc["region"]),
            )
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        quantity_each = _to_each(sku, quantity, unit)

        if self._is_frozen(from_dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN",
                "frozen stock location for dc %s" % (from_dc_id,),
            )
        if self._is_frozen(to_dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN",
                "frozen stock location for dc %s" % (to_dc_id,),
            )

        source_bucket = dc_available(from_dc_id)
        if self._balance(source_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s" % (source_bucket, sku_id),
            )

        movement_id = self._unique_movement_id("TRANSFER:%s:INIT" % (transfer_id,))
        self._apply_movement(
            movement_id,
            source_bucket,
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
        return copy.deepcopy(transfer)

    def _op_complete_dc_transfer(self, req):
        transfer_id = _req_str(req, "transfer_id")
        transfer = self._require_transfer(transfer_id)
        if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
            raise ApiError(
                "INVALID_STATE",
                "transfer %s is %s" % (transfer_id, transfer["status"]),
            )
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if self._is_frozen(to_dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN",
                "frozen stock location for dc %s" % (to_dc_id,),
            )
        quantity_each = transfer["quantity_each"]
        if self._balance(IN_TRANSIT_INTER_DC, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (IN_TRANSIT_INTER_DC, sku_id),
            )

        movement_id = self._unique_movement_id(
            "TRANSFER:%s:COMPLETE" % (transfer_id,)
        )
        self._apply_movement(
            movement_id,
            IN_TRANSIT_INTER_DC,
            dc_available(to_dc_id),
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )
        transfer["status"] = TRANSFER_STATUS_COMPLETED
        return copy.deepcopy(transfer)

    def _op_get_transfer(self, req):
        transfer_id = _req_str(req, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            # Inter-region transfers share the transfer_id space for lookups.
            transfer = self._region_transfers.get(transfer_id)
        if transfer is None:
            raise ApiError(
                "TRANSFER_NOT_FOUND", "unknown transfer_id: %s" % (transfer_id,)
            )
        return copy.deepcopy(transfer)

    # ------------------------------------------------------------------ #
    # Part 7: priority fair-share allocation
    # ------------------------------------------------------------------ #

    @staticmethod
    def _distribute_fair_share(entries, pool, weights=None):
        """Allocate `pool` Each across `entries` by weighted fair share.

        `weights` are aligned with `entries`; when omitted the tier weights
        (FLAGSHIP=3, STANDARD=2, OUTLET=1) apply. Returns a list of allocated
        EACH quantities aligned with `entries`.
        """
        count = len(entries)
        allocated = [0] * count
        remaining = [entry["requested_each"] for entry in entries]
        if weights is None:
            weights = [TIER_WEIGHTS[entry["tier"]] for entry in entries]
        else:
            weights = list(weights)

        # Iterative whole-Each proportional distribution.
        while pool > 0:
            active = [i for i in range(count) if remaining[i] > 0]
            if not active:
                break
            active_weight_sum = sum(weights[i] for i in active)
            grants = {}
            for i in active:
                share = (pool * weights[i]) // active_weight_sum
                if share > remaining[i]:
                    share = remaining[i]
                grants[i] = share
            total_granted = sum(grants.values())
            if total_granted <= 0:
                break
            for i in active:
                grant = grants[i]
                if grant > 0:
                    allocated[i] += grant
                    remaining[i] -= grant
                    pool -= grant

        # Leftover single Each units, highest tier first then store_id.
        order = sorted(
            range(count), key=lambda i: (-weights[i], entries[i]["store_id"])
        )
        while pool > 0:
            progressed = False
            for i in order:
                if pool <= 0:
                    break
                if remaining[i] > 0:
                    allocated[i] += 1
                    remaining[i] -= 1
                    pool -= 1
                    progressed = True
            if not progressed:
                break

        return allocated

    def _op_allocate_fair_share(self, req):
        allocation_id = _req_str(req, "allocation_id")
        if allocation_id in self._allocations:
            raise ApiError(
                "DUPLICATE_ID", "allocation already exists: %s" % (allocation_id,)
            )
        fair_share_policy = self._req_fair_share_policy(req)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        allow_cross_region = _optional_allow_cross_region(req)
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        if self._is_frozen(dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN", "frozen stock location for dc %s" % (dc_id,)
            )

        ttl_days = self._optional_ttl_days(req)
        expires_at = self._expiry_from_ttl(ttl_days)

        raw_requests = req.get("requests")
        if not isinstance(raw_requests, list) or not raw_requests:
            raise ApiError(
                "INVALID_REQUESTS", "requests must be a non-empty list"
            )

        entries = []
        seen_stores = set()
        for index, raw in enumerate(raw_requests):
            if not isinstance(raw, dict):
                raise ApiError(
                    "INVALID_REQUESTS",
                    "requests[%d] must be an object" % (index,),
                )
            store_id = _req_str(raw, "store_id")
            store = self._require_store(store_id)
            if store_id in seen_stores:
                raise ApiError(
                    "INVALID_REQUESTS", "duplicate store_id: %s" % (store_id,)
                )
            seen_stores.add(store_id)
            quantity = _req_positive_int(raw, "quantity")
            unit = _req_unit(raw)
            requested_each = _to_each(sku, quantity, unit)
            mult = self._order_multiple(sku_id)
            if requested_each % mult != 0:
                raise ApiError(
                    "ORDER_MULTIPLE_VIOLATION",
                    "requested quantity %d for sku %s is not a multiple of %d"
                    % (requested_each, sku_id, mult),
                )
            entries.append(
                {
                    "store_id": store_id,
                    "tier": store["tier"],
                    "requested_each": requested_each,
                }
            )

        # Regional restriction: reject the whole allocation (no partial
        # allocations) when any requested store belongs to another region.
        if not allow_cross_region:
            dc_region = self._dc_region(dc_id)
            for entry in entries:
                store_region = self._store_region(entry["store_id"])
                if store_region is None:
                    continue
                if store_region == dc_region:
                    continue
                raise ApiError(
                    "REGION_MISMATCH",
                    "store %s is in region %s but dc %s is in region %s"
                    % (entry["store_id"], store_region, dc_id, dc_region),
                )

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        available_each = self._balance(available_bucket, sku_id)
        if available_each < 0:
            available_each = 0

        # Weighting of each requesting store. `TIER_WEIGHTED` uses the store
        # tier; `PROPORTIONAL_TO_CONSUMPTION` uses the store's trailing-7-day
        # consumption of this SKU (floored at 1 so every store stays eligible).
        if fair_share_policy == FAIR_SHARE_POLICY_PROPORTIONAL:
            as_of_date = self._resolve_as_of_date(req)
            weights = []
            for entry in entries:
                consumed_each = self._trailing_consumption_each(
                    entry["store_id"], sku_id, as_of_date
                )
                if consumed_each < 1:
                    consumed_each = 1
                weights.append(consumed_each)
        else:
            weights = [TIER_WEIGHTS[entry["tier"]] for entry in entries]

        mult = self._order_multiple(sku_id)
        total_requested = sum(entry["requested_each"] for entry in entries)
        if total_requested <= available_each:
            allocated = [entry["requested_each"] for entry in entries]
        else:
            pool_units = available_each // mult
            unit_entries = [
                {
                    "store_id": entry["store_id"],
                    "tier": entry["tier"],
                    "requested_each": entry["requested_each"] // mult,
                }
                for entry in entries
            ]
            allocated_units = self._distribute_fair_share(
                unit_entries, pool_units, weights=weights
            )
            allocated = [units * mult for units in allocated_units]

        for index, entry in enumerate(entries):
            quantity_each = allocated[index]
            if quantity_each <= 0:
                continue
            movement_id = self._unique_movement_id(
                "ALLOC:%s:%s" % (allocation_id, entry["store_id"])
            )
            self._apply_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                quantity_each,
                cause_id=allocation_id,
            )

        data = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": sum(allocated),
            "allocations": [
                {
                    "store_id": entry["store_id"],
                    "tier": entry["tier"],
                    "requested_each": entry["requested_each"],
                    "allocated_each": allocated[index],
                }
                for index, entry in enumerate(entries)
            ],
        }
        record = copy.deepcopy(data)
        record["status"] = ALLOC_STATUS_ACTIVE
        record["expires_at"] = expires_at
        self._allocations[allocation_id] = record
        return data

    # ------------------------------------------------------------------ #
    # Part 8: batch & FEFO lot management
    # ------------------------------------------------------------------ #

    def _op_receive_lot(self, req):
        lot_id = _req_str(req, "lot_id")
        if lot_id in self._lots:
            raise ApiError("DUPLICATE_ID", "lot already exists: %s" % (lot_id,))
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        supplier_id = _optional_supplier_id(req)
        units_per_case, cases_per_pallet, _ = self._resolve_supplier_pack(
            sku, supplier_id
        )
        if self._is_frozen(dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN", "frozen stock location for dc %s" % (dc_id,)
            )
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        expiry_date = _req_date(req, "expiry_date")

        quantity_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )
        movement_id = self._unique_movement_id("LOT:%s:RECEIVE" % (lot_id,))
        self._apply_movement(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available(dc_id),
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
            # Per-store on-hand breakdown (store_id -> quantity_each).
            "stores": {},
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

    def _op_reserve_fefo_po(self, req):
        po_id = _req_str(req, "po_id")
        if po_id in self._pos:
            raise ApiError("DUPLICATE_ID", "po already exists: %s" % (po_id,))
        store_id = _req_str(req, "store_id")
        store = self._require_store(store_id)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        allow_cross_region = _optional_allow_cross_region(req)
        store_region = self._store_region(store_id)
        if store_region is not None and not allow_cross_region:
            if self._dc_region(dc_id) != store_region:
                raise ApiError(
                    "REGION_MISMATCH",
                    "dc %s is not in the region %s of store %s"
                    % (dc_id, store_region, store_id),
                )
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        if self._is_discontinued(sku_id):
            raise ApiError(
                "INVALID_STATE", "sku %s is discontinued" % (sku_id,)
            )
        if self._is_frozen(dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN", "frozen stock location for dc %s" % (dc_id,)
            )
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        explicit_unit_price = self._optional_unit_price(req)
        as_of_date = self._resolve_as_of_date(req)
        ttl_days = self._optional_ttl_days(req)
        expires_at = self._expiry_from_ttl(ttl_days)

        supplier_override = _optional_supplier_id(req)
        (
            units_per_case,
            cases_per_pallet,
            supplier_id,
        ) = self._resolve_supplier_pack(sku, supplier_override)
        store_currency = self._store_currency(store_id)
        fx_rate_ppm = self._require_fx_rate(
            store_currency, BASE_CURRENCY, self._order_date()
        )
        unit_price = self._line_unit_price(
            sku_id, supplier_id, store_currency, explicit_unit_price
        )
        quantity_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )
        mult = self._order_multiple(sku_id)
        if quantity_each % mult != 0:
            raise ApiError(
                "ORDER_MULTIPLE_VIOLATION",
                "quantity %d for sku %s is not a multiple of %d"
                % (quantity_each, sku_id, mult),
            )
        original_total_cost = quantity_each * unit_price
        total_cost = self._to_base_amount(original_total_cost, fx_rate_ppm)

        self._check_credit(store, {supplier_id: total_cost})

        # Plan the FEFO allocation first so a rejection mutates nothing.
        eligible = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot.get("status") == LOT_STATUS_ACTIVE
            and lot["available_each"] > 0
            and lot["expiry_date"] > as_of_date
        ]
        eligible.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))

        allocations = []
        remaining = quantity_each
        for lot in eligible:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            allocations.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "quantity_each": take,
                }
            )
            remaining -= take

        if remaining > 0:
            raise ApiError(
                "INSUFFICIENT_AVAILABILITY",
                "insufficient eligible lot stock for sku %s in dc %s"
                % (sku_id, dc_id),
            )

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        for alloc in allocations:
            lot = self._lots[alloc["lot_id"]]
            lot["available_each"] -= alloc["quantity_each"]
            lot["reserved_each"] += alloc["quantity_each"]
            movement_id = self._unique_movement_id(
                "PO:%s:LOT:%s" % (po_id, alloc["lot_id"])
            )
            self._apply_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                alloc["quantity_each"],
                cause_id=po_id,
            )

        self._charge_store_credit(store_id, supplier_id, total_cost)

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._pos[po_id] = po
        self._remember_po_prices(
            po_id, {(sku_id, supplier_id): unit_price}, explicit_unit_price
        )
        self._record_po_line_breakdown(
            po_id,
            [
                {
                    "sku_id": sku_id,
                    "supplier_id": supplier_id,
                    "quantity_each": quantity_each,
                }
            ],
        )
        self._record_po_credit_charges(po_id, {supplier_id: total_cost})
        self._record_po_pricing(
            po_id, store_currency, original_total_cost, fx_rate_ppm
        )
        self._fefo_po_ids.add(po_id)
        self._po_lot_allocations[po_id] = [
            {"lot_id": alloc["lot_id"], "quantity_each": alloc["quantity_each"]}
            for alloc in allocations
        ]
        if expires_at is not None:
            self._po_expires_at[po_id] = expires_at

        self._emit_event(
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

    def _op_quarantine_expired_lots(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        as_of_date = self._resolve_as_of_date(req)

        expired_lots = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot["available_each"] > 0
            and lot.get("status") != LOT_STATUS_RECALLED
            and lot["expiry_date"] <= as_of_date
        ]
        expired_lots.sort(key=lambda lot: lot["lot_id"])

        available_bucket = dc_available(dc_id)
        quarantined_total = 0
        result_lots = []
        for lot in expired_lots:
            quarantined_each = lot["available_each"]
            movement_id = self._unique_movement_id(
                "QUARANTINE:%s:%s" % (dc_id, lot["lot_id"])
            )
            self._apply_movement(
                movement_id,
                available_bucket,
                LOSS_EXPIRED,
                sku_id,
                quarantined_each,
                cause_id=lot["lot_id"],
            )
            lot["available_each"] = 0
            lot["expired_each"] += quarantined_each
            quarantined_total += quarantined_each
            result_lots.append(
                {"lot_id": lot["lot_id"], "quarantined_each": quarantined_each}
            )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_total,
            "lots": result_lots,
        }

    # ------------------------------------------------------------------ #
    # Part 8b: end-to-end lot identity, lot trace and lot recall
    # ------------------------------------------------------------------ #

    @staticmethod
    def _lot_store_breakdown(lot):
        """Sorted per-store on-hand breakdown of a lot (positive stores only)."""
        breakdown = []
        for store_id in sorted(lot.get("stores", {})):
            quantity_each = lot["stores"][store_id]
            if quantity_each > 0:
                breakdown.append(
                    {"store_id": store_id, "quantity_each": quantity_each}
                )
        return breakdown

    @staticmethod
    def _lot_add_store(lot, store_id, quantity_each):
        """Credit `quantity_each` of a lot to a store's on-hand balance."""
        if quantity_each <= 0:
            return
        stores = lot.setdefault("stores", {})
        stores[store_id] = stores.get(store_id, 0) + quantity_each
        lot["store_on_hand_each"] = (
            lot.get("store_on_hand_each", 0) + quantity_each
        )

    def _require_lot(self, req):
        """Resolve the `lot_id` of a request to an existing lot (or NOT_FOUND)."""
        raw = req.get("lot_id") if "lot_id" in req else None
        if raw is None:
            raise ApiError("LOT_NOT_FOUND", "lot_id is required")
        if not isinstance(raw, str) or not raw.strip():
            raise ApiError(
                "INVALID_REQUEST", "lot_id must be a non-empty string"
            )
        lot_id = raw.strip()
        lot = self._lots.get(lot_id)
        if lot is None:
            raise ApiError("LOT_NOT_FOUND", "unknown lot_id: %s" % (lot_id,))
        return lot

    def _lot_po_allocations(self, po_id):
        return self._po_lot_allocations.get(po_id) or []

    @staticmethod
    def _merge_lot_allocations(allocations):
        """Collapse duplicate lot allocations, keeping first-seen order."""
        merged = {}
        order = []
        for allocation in allocations:
            lot_id = allocation["lot_id"]
            if lot_id not in merged:
                merged[lot_id] = 0
                order.append(lot_id)
            merged[lot_id] += allocation["quantity_each"]
        return [
            {"lot_id": lot_id, "quantity_each": merged[lot_id]}
            for lot_id in order
            if merged[lot_id] > 0
        ]

    def _lot_reserved_to_in_transit(self, po):
        """Move a PO's FEFO lot reservations out of reserved into transit."""
        for allocation in self._lot_po_allocations(po["po_id"]):
            lot = self._lots.get(allocation["lot_id"])
            if lot is None:
                continue
            quantity_each = allocation["quantity_each"]
            if quantity_each > lot["reserved_each"]:
                quantity_each = lot["reserved_each"]
            if quantity_each <= 0:
                continue
            lot["reserved_each"] -= quantity_each
            lot["in_transit_each"] += quantity_each

    def _lot_in_transit_to_store(self, po, store_id):
        """Deliver a PO's FEFO lot transit stock to a store's on-hand balance."""
        for allocation in self._lot_po_allocations(po["po_id"]):
            lot = self._lots.get(allocation["lot_id"])
            if lot is None:
                continue
            quantity_each = allocation["quantity_each"]
            if quantity_each > lot["in_transit_each"]:
                quantity_each = lot["in_transit_each"]
            if quantity_each <= 0:
                continue
            lot["in_transit_each"] -= quantity_each
            self._lot_add_store(lot, store_id, quantity_each)

    def _lot_consume_discrepancy(self, po, store_id, sku_id, good_each, loss_each):
        """Consume a PO's in-transit FEFO lot stock on a discrepancy receipt."""
        candidates = []
        for allocation in self._lot_po_allocations(po["po_id"]):
            lot = self._lots.get(allocation["lot_id"])
            if lot is None or lot["sku_id"] != sku_id:
                continue
            candidates.append((lot, allocation))
        candidates.sort(key=lambda item: (item[0]["expiry_date"], item[0]["lot_id"]))

        good_remaining = good_each
        loss_remaining = loss_each
        for lot, allocation in candidates:
            if good_remaining <= 0 and loss_remaining <= 0:
                break
            available = allocation["quantity_each"]
            if available > lot["in_transit_each"]:
                available = lot["in_transit_each"]
            if available <= 0:
                continue
            take_good = min(available, good_remaining)
            good_remaining -= take_good
            available -= take_good
            take_loss = min(available, loss_remaining)
            loss_remaining -= take_loss
            lot["in_transit_each"] -= take_good + take_loss
            self._lot_add_store(lot, store_id, take_good)

    def _plan_lot_repick(self, dc_id, sku_id, quantity_each):
        """Plan a FEFO re-pick of `quantity_each` from other eligible lots.

        Returns the list of allocations, or None when the eligible ACTIVE lots
        of the location cannot cover the whole quantity.
        """
        as_of_date = self._clock
        candidates = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot.get("status") == LOT_STATUS_ACTIVE
            and lot["available_each"] > 0
            and (as_of_date is None or lot["expiry_date"] > as_of_date)
        ]
        candidates.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))

        plan = []
        remaining = quantity_each
        for lot in candidates:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            plan.append({"lot_id": lot["lot_id"], "quantity_each": take})
            remaining -= take
        if remaining > 0:
            return None
        return plan

    def _op_get_lot_trace(self, req):
        # Read-only, but any supplied actor must still be well-formed.
        _parse_actor(req)
        lot = self._require_lot(req)
        return {
            "lot_id": lot["lot_id"],
            "dc_id": lot["dc_id"],
            "sku_id": lot["sku_id"],
            "expiry_date": lot["expiry_date"],
            "status": lot.get("status", LOT_STATUS_ACTIVE),
            "available_each": lot["available_each"],
            "reserved_each": lot["reserved_each"],
            "in_transit_each": lot.get("in_transit_each", 0),
            "store_on_hand_each": lot.get("store_on_hand_each", 0),
            "quarantined_each": lot.get("quarantined_each", 0),
            "expired_each": lot["expired_each"],
            "store_breakdown": self._lot_store_breakdown(lot),
        }

    def _op_recall_lot(self, req):
        lot = self._require_lot(req)
        lot_id = lot["lot_id"]
        if lot.get("status") == LOT_STATUS_RECALLED:
            raise ApiError(
                "INVALID_STATE", "lot %s is already recalled" % (lot_id,)
            )
        reason = _req_str(req, "reason")

        dc_id = lot["dc_id"]
        sku_id = lot["sku_id"]
        lot["status"] = LOT_STATUS_RECALLED

        # ---- 1. DC available -> DC quarantine ---------------------------- #
        quarantined_available_each = 0
        if lot["available_each"] > 0:
            quantity_each = lot["available_each"]
            self._apply_movement(
                self._unique_movement_id("RECALL:%s:AVAILABLE" % (lot_id,)),
                dc_available(dc_id),
                dc_quarantine(dc_id),
                sku_id,
                quantity_each,
                cause_id=lot_id,
            )
            lot["available_each"] = 0
            lot["quarantined_each"] = (
                lot.get("quarantined_each", 0) + quantity_each
            )
            quarantined_available_each = quantity_each

        # ---- 2. Undispatched RESERVED FEFO POs holding this lot ---------- #
        quarantined_reserved_each = 0
        repicked_pos = []
        backordered_pos = []
        recalled_po_ids = sorted(
            po_id
            for po_id, allocations in self._po_lot_allocations.items()
            if any(
                allocation["lot_id"] == lot_id
                and allocation["quantity_each"] > 0
                for allocation in allocations
            )
            and self._pos.get(po_id) is not None
            and self._pos[po_id].get("status") == PO_STATUS_RESERVED
        )
        for po_id in recalled_po_ids:
            po = self._pos[po_id]
            po_dc_id = po["dc_id"]
            held_each = 0
            remaining_allocations = []
            for allocation in self._lot_po_allocations(po_id):
                if allocation["lot_id"] == lot_id:
                    held_each += allocation["quantity_each"]
                elif allocation["quantity_each"] > 0:
                    remaining_allocations.append(allocation)
            if held_each <= 0:
                continue

            # Move the recalled units out of DC reserved into quarantine.
            self._apply_movement(
                self._unique_movement_id(
                    "RECALL:%s:PO:%s" % (lot_id, po_id)
                ),
                dc_reserved(po_dc_id),
                dc_quarantine(po_dc_id),
                sku_id,
                held_each,
                cause_id=po_id,
            )
            moved_each = held_each
            if moved_each > lot["reserved_each"]:
                moved_each = lot["reserved_each"]
            if moved_each > 0:
                lot["reserved_each"] -= moved_each
                lot["quarantined_each"] = (
                    lot.get("quarantined_each", 0) + moved_each
                )
                quarantined_reserved_each += moved_each

            # Try to re-pick the recalled quantity from other eligible lots.
            plan = self._plan_lot_repick(dc_id, sku_id, held_each)
            if plan is None:
                # Insufficient: release every remaining non-recalled lot
                # allocation, refund the supplier credit and backorder.
                for allocation in remaining_allocations:
                    other = self._lots.get(allocation["lot_id"])
                    if other is None:
                        continue
                    quantity_each = allocation["quantity_each"]
                    if quantity_each > other["reserved_each"]:
                        quantity_each = other["reserved_each"]
                    if quantity_each <= 0:
                        continue
                    other["reserved_each"] -= quantity_each
                    other["available_each"] += quantity_each
                    self._apply_movement(
                        self._unique_movement_id(
                            "RECALL:%s:PO:%s:RELEASE:%s"
                            % (lot_id, po_id, other["lot_id"])
                        ),
                        dc_reserved(po_dc_id),
                        dc_available(po_dc_id),
                        sku_id,
                        quantity_each,
                        cause_id=po_id,
                    )
                self._refund_po_credit(po)
                po["status"] = PO_STATUS_BACKORDERED
                po["total_cost"] = 0
                self._po_lot_allocations.pop(po_id, None)
                self._po_expires_at.pop(po_id, None)
                backordered_pos.append(po_id)
            else:
                new_allocations = list(remaining_allocations)
                for item in plan:
                    other = self._lots[item["lot_id"]]
                    quantity_each = item["quantity_each"]
                    other["available_each"] -= quantity_each
                    other["reserved_each"] += quantity_each
                    self._apply_movement(
                        self._unique_movement_id(
                            "RECALL:%s:PO:%s:REPICK:%s"
                            % (lot_id, po_id, other["lot_id"])
                        ),
                        dc_available(po_dc_id),
                        dc_reserved(po_dc_id),
                        sku_id,
                        quantity_each,
                        cause_id=po_id,
                    )
                    new_allocations.append(
                        {
                            "lot_id": other["lot_id"],
                            "quantity_each": quantity_each,
                        }
                    )
                new_allocations = self._merge_lot_allocations(new_allocations)
                self._po_lot_allocations[po_id] = new_allocations
                repicked_pos.append(po_id)

        # ---- 3. Store on-hand -> DC quarantine + recall RMAs ------------- #
        quarantined_store_each = 0
        recall_rmas = []
        stores = lot.get("stores", {})
        for store_id in sorted(stores):
            quantity_each = stores[store_id]
            if quantity_each <= 0:
                continue
            self._apply_movement(
                self._unique_movement_id(
                    "RECALL:%s:STORE:%s" % (lot_id, store_id)
                ),
                store_on_hand(store_id),
                dc_quarantine(dc_id),
                sku_id,
                quantity_each,
                cause_id=lot_id,
            )
            stores[store_id] = 0
            lot["store_on_hand_each"] = (
                lot.get("store_on_hand_each", 0) - quantity_each
            )
            lot["quarantined_each"] = (
                lot.get("quarantined_each", 0) + quantity_each
            )
            quarantined_store_each += quantity_each
            rma_id = "%s-%s-%s" % (RECALL_RMA_PREFIX, lot_id, store_id)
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

        # ---- 4. Flag in-transit stock (it stays IN_TRANSIT) -------------- #
        in_transit_flagged_each = lot.get("in_transit_each", 0)
        lot["in_transit_flagged_each"] = in_transit_flagged_each

        # ---- 5. Outbox --------------------------------------------------- #
        total_quarantined_now = (
            quarantined_available_each
            + quarantined_reserved_each
            + quarantined_store_each
        )
        self._emit_event(
            EVENT_LOT_RECALLED,
            lot_id,
            store_id=None,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=total_quarantined_now,
            amount=0,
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

    # ------------------------------------------------------------------ #
    # Part 9: cross-echelon available-to-promise query (read-only)
    # ------------------------------------------------------------------ #

    def _atp_snapshot(self, dc_id, sku_id, as_of_date):
        """Compute the ATP components shared by get_atp / get_cross_dock_atp."""
        available_each = self._balance(dc_available(dc_id), sku_id)
        reserved_each = self._balance(dc_reserved(dc_id), sku_id)

        lots_payload = []
        expired_remaining = 0
        for lot in self._lots.values():
            if lot["dc_id"] != dc_id or lot["sku_id"] != sku_id:
                continue
            if lot.get("status") == LOT_STATUS_RECALLED:
                continue
            if lot["available_each"] <= 0:
                continue
            if as_of_date is not None and lot["expiry_date"] <= as_of_date:
                expired_remaining += lot["available_each"]
                continue
            lots_payload.append(
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "available_each": lot["available_each"],
                }
            )
        lots_payload.sort(key=lambda lot: (lot["expiry_date"], lot["lot_id"]))
        if as_of_date is not None:
            available_each -= expired_remaining

        inbound_po_each = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in INBOUND_SPO_STATUSES:
                continue
            inbound_po_each += spo["ordered_each"] - spo["received_each"]

        in_transit_in_each = 0
        for transfer in self._transfers.values():
            if transfer["to_dc_id"] != dc_id or transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            in_transit_in_each += transfer["quantity_each"]

        backordered_each = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id:
                continue
            if po["status"] != PO_STATUS_BACKORDERED:
                continue
            for line in po.get("lines", []):
                if line["sku_id"] == sku_id:
                    backordered_each += line["quantity_each"]

        net_atp_each = (
            available_each + inbound_po_each + in_transit_in_each - backordered_each
        )
        return {
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": net_atp_each,
            "lots": lots_payload,
        }

    def _op_get_atp(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        as_of_date = None
        if "as_of_date" in req and req.get("as_of_date") is not None:
            as_of_date = _parse_iso_date(req.get("as_of_date"), "as_of_date")
        elif self._clock is not None:
            # Default to the business clock date when one is available.
            as_of_date = self._clock

        snapshot = self._atp_snapshot(dc_id, sku_id, as_of_date)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": snapshot["available_each"],
            "reserved_each": snapshot["reserved_each"],
            "inbound_po_each": snapshot["inbound_po_each"],
            "in_transit_in_each": snapshot["in_transit_in_each"],
            "backordered_each": snapshot["backordered_each"],
            "net_atp_each": snapshot["net_atp_each"],
            "lots": snapshot["lots"],
        }

    # ------------------------------------------------------------------ #
    # Part 9b: cross-dock available-to-promise query (read-only)
    # ------------------------------------------------------------------ #

    def _op_get_cross_dock_atp(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        as_of_date = self._resolve_as_of_date(req)

        snapshot = self._atp_snapshot(dc_id, sku_id, as_of_date)
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "available_each": snapshot["available_each"],
            "staged_each": self._balance(dc_outbound_staging(dc_id), sku_id),
            "inbound_dock_each": self._balance(dc_inbound_dock(dc_id), sku_id),
            "net_atp_each": snapshot["net_atp_each"],
        }

    # ------------------------------------------------------------------ #
    # Part 10: PO cancellation, amendment and allocation release
    # ------------------------------------------------------------------ #

    def _release_po_stock_lines(self, po, from_bucket, movement_prefix):
        """Move each PO line out of `from_bucket` and back to DC available."""
        dc_id = po["dc_id"]
        released_each = 0
        for index, line in enumerate(po.get("lines", []), start=1):
            quantity_each = line.get("quantity_each", 0)
            if quantity_each <= 0:
                continue
            movement_id = self._unique_movement_id(
                "%s:L%d" % (movement_prefix, index)
            )
            self._apply_movement(
                movement_id,
                from_bucket,
                dc_available(dc_id),
                line["sku_id"],
                quantity_each,
                cause_id=po.get("po_id"),
            )
            released_each += quantity_each
        return released_each

    def _restore_po_lot_allocations(self, po_id):
        """Return the FEFO lot reservations held by a PO to lot availability."""
        allocations = self._po_lot_allocations.pop(po_id, None)
        if not allocations:
            return
        for allocation in allocations:
            lot = self._lots.get(allocation["lot_id"])
            if lot is None:
                continue
            quantity_each = allocation["quantity_each"]
            if quantity_each > lot["reserved_each"]:
                quantity_each = lot["reserved_each"]
            lot["reserved_each"] -= quantity_each
            lot["available_each"] += quantity_each

    def _refund_po_credit(self, po):
        """Refund the exact (store, supplier) buckets charged for a PO."""
        po_id = po.get("po_id")
        charges = self._po_credit_charges_for(po)
        self._po_credit_charges.pop(po_id, None)
        store_id = po["store_id"]
        refunded = 0
        for supplier_id, amount in charges.items():
            if supplier_id is None:
                continue
            refunded += self._refund_store_credit(store_id, supplier_id, amount)
        return refunded

    def _release_po(self, po, new_status, movement_prefix):
        """Release a leaf PO reservation, moving it into `new_status`."""
        status = po["status"]
        released_each = 0
        refunded_credit = 0
        if status == PO_STATUS_RESERVED:
            released_each = self._release_po_stock_lines(
                po, dc_reserved(po["dc_id"]), movement_prefix
            )
            self._restore_po_lot_allocations(po["po_id"])
            refunded_credit = self._refund_po_credit(po)
        elif status == PO_STATUS_STAGED:
            released_each = self._release_po_stock_lines(
                po, dc_outbound_staging(po["dc_id"]), movement_prefix
            )
            self._restore_po_lot_allocations(po["po_id"])
            refunded_credit = self._refund_po_credit(po)
        elif status == PO_STATUS_BACKORDERED:
            # Backordered POs hold no stock and no credit.
            pass
        else:
            raise ApiError(
                "INVALID_STATE",
                "po %s is %s and cannot be released" % (po["po_id"], status),
            )
        po["status"] = new_status
        self._po_expires_at.pop(po["po_id"], None)
        return released_each, refunded_credit

    def _split_children(self, root):
        children = []
        for child_id in root.get("children", []):
            child = self._pos.get(child_id)
            if child is not None:
                children.append(child)
        return children

    def _refresh_split_root(self, child_po_id):
        """Re-derive the status of a SPLIT / PARTIALLY_CANCELLED root.

        The root becomes EXPIRED when every child is EXPIRED, CANCELLED when
        every child is CANCELLED, and PARTIALLY_CANCELLED otherwise.
        """
        root_id = self._po_parent.get(child_po_id)
        if root_id is None:
            return
        root = self._pos.get(root_id)
        if root is None:
            return
        if root["status"] not in (
            PO_STATUS_SPLIT,
            PO_STATUS_PARTIALLY_CANCELLED,
        ):
            return
        statuses = [child["status"] for child in self._split_children(root)]
        if not statuses:
            return
        if all(status == PO_STATUS_EXPIRED for status in statuses):
            root["status"] = PO_STATUS_EXPIRED
            self._po_expires_at.pop(root_id, None)
        elif all(status == PO_STATUS_CANCELLED for status in statuses):
            root["status"] = PO_STATUS_CANCELLED
            self._po_expires_at.pop(root_id, None)
        else:
            root["status"] = PO_STATUS_PARTIALLY_CANCELLED

    def _op_cancel_po(self, req):
        po_id = _req_str(req, "po_id")
        reason = _req_str(req, "reason")
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))
        status = po["status"]
        if status not in PO_CANCELLABLE_STATUSES:
            raise ApiError(
                "INVALID_STATE",
                "po %s is %s and cannot be cancelled" % (po_id, status),
            )

        if status in (PO_STATUS_SPLIT, PO_STATUS_PARTIALLY_CANCELLED):
            # Cascade: validate every non-cancelled child before mutating.
            pending = []
            for child in self._split_children(po):
                child_status = child["status"]
                if child_status == PO_STATUS_CANCELLED:
                    continue
                if child_status not in PO_CANCELLABLE_STATUSES or child_status in (
                    PO_STATUS_SPLIT,
                    PO_STATUS_PARTIALLY_CANCELLED,
                ):
                    raise ApiError(
                        "INVALID_STATE",
                        "child po %s is %s and cannot be cancelled"
                        % (child["po_id"], child_status),
                    )
                pending.append(child)
            released_total = 0
            refunded_total = 0
            for child in pending:
                released, refunded = self._release_po(
                    child,
                    PO_STATUS_CANCELLED,
                    "CANCEL:%s" % (child["po_id"],),
                )
                released_total += released
                refunded_total += refunded
                self._emit_event(
                    EVENT_PO_CANCELLED,
                    child["po_id"],
                    store_id=child["store_id"],
                    dc_id=child["dc_id"],
                    sku_id=self._po_single_sku_id(child),
                    quantity_each=released,
                    amount=refunded,
                )
            po["status"] = PO_STATUS_CANCELLED
            self._po_expires_at.pop(po_id, None)
            self._po_cancel_reason[po_id] = reason
            return {
                "po_id": po_id,
                "status": PO_STATUS_CANCELLED,
                "released_each": released_total,
                "refunded_credit": refunded_total,
            }

        released, refunded = self._release_po(
            po, PO_STATUS_CANCELLED, "CANCEL:%s" % (po_id,)
        )
        self._po_cancel_reason[po_id] = reason
        self._emit_event(
            EVENT_PO_CANCELLED,
            po_id,
            store_id=po["store_id"],
            dc_id=po["dc_id"],
            sku_id=self._po_single_sku_id(po),
            quantity_each=released,
            amount=refunded,
        )
        self._refresh_split_root(po_id)
        return {
            "po_id": po_id,
            "status": PO_STATUS_CANCELLED,
            "released_each": released,
            "refunded_credit": refunded,
        }

    def _op_amend_po(self, req):
        po_id = _req_str(req, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise ApiError("PO_NOT_FOUND", "unknown po_id: %s" % (po_id,))
        status = po["status"]
        if status != PO_STATUS_RESERVED:
            raise ApiError(
                "INVALID_STATE",
                "po %s is %s and cannot be amended" % (po_id, status),
            )
        if po_id in self._fefo_po_ids:
            raise ApiError(
                "INVALID_STATE",
                "po %s is lot-allocated (FEFO) and cannot be amended" % (po_id,),
            )

        # Existing PO lines, attributed to the supplier bucket they charged.
        existing_pairs = {}
        pair_order = []
        existing_by_sku = {}
        sku_order = []
        for entry in self._po_line_breakdown_for(po):
            sku_id = entry["sku_id"]
            supplier_id = entry["supplier_id"]
            pair = (sku_id, supplier_id)
            if pair not in existing_pairs:
                existing_pairs[pair] = 0
                pair_order.append(pair)
            existing_pairs[pair] += entry["quantity_each"]
            if sku_id not in existing_by_sku:
                existing_by_sku[sku_id] = 0
                sku_order.append(sku_id)
            existing_by_sku[sku_id] += entry["quantity_each"]

        amended_records = self._parse_po_lines(req.get("lines"))
        amended_pairs = {}
        amended_sku = {}
        for record in amended_records:
            sku_id = record["sku_id"]
            supplier_id = record["supplier_id"]
            pair = (sku_id, supplier_id)
            if pair not in existing_pairs and not record["explicit_supplier"]:
                # Fall back to the supplier the PO line was placed with when
                # the sku is sourced from a single supplier on this PO.
                candidates = [
                    existing_pair
                    for existing_pair in existing_pairs
                    if existing_pair[0] == sku_id
                ]
                if len(candidates) == 1:
                    pair = candidates[0]
                    supplier_id = pair[1]
            amended_pairs[pair] = (
                amended_pairs.get(pair, 0) + record["quantity_each"]
            )
            amended_sku[sku_id] = (
                amended_sku.get(sku_id, 0) + record["quantity_each"]
            )

        for sku_id in amended_sku:
            if sku_id not in existing_by_sku:
                raise ApiError(
                    "LINE_MISMATCH",
                    "sku %s is not on po %s" % (sku_id, po_id),
                )
        for pair in amended_pairs:
            if pair not in existing_pairs:
                raise ApiError(
                    "LINE_MISMATCH",
                    "sku %s supplier %s is not on po %s"
                    % (pair[0], pair[1], po_id),
                )
        for sku_id, new_quantity in amended_sku.items():
            if new_quantity > existing_by_sku[sku_id]:
                raise ApiError(
                    "INVALID_LINES",
                    "quantity for sku %s cannot be increased" % (sku_id,),
                )

        new_quantities = dict(
            (pair, amended_pairs.get(pair, 0)) for pair in pair_order
        )
        new_sku_quantities = dict(
            (sku_id, amended_sku.get(sku_id, 0)) for sku_id in sku_order
        )
        total_new = sum(new_quantities.values())
        total_existing = sum(existing_pairs.values())
        if total_new <= 0:
            raise ApiError(
                "INVALID_LINES",
                "the amended po must retain at least one unit",
            )
        if total_new >= total_existing:
            raise ApiError(
                "INVALID_LINES",
                "the amendment must produce a net quantity reduction",
            )
        for sku_id in sku_order:
            new_quantity = new_sku_quantities[sku_id]
            if new_quantity <= 0:
                continue
            mult = self._order_multiple(sku_id)
            if new_quantity % mult != 0:
                raise ApiError(
                    "ORDER_MULTIPLE_VIOLATION",
                    "quantity %d for sku %s is not a multiple of %d"
                    % (new_quantity, sku_id, mult),
                )

        # ---- All validations passed: apply atomically. ------------------ #
        unit_price = self._po_unit_price.get(po_id)
        if unit_price is None:
            unit_price = self._po_unit_price_for(po)
        # Refunds are FX-locked: the reduced base cost is re-derived with the
        # rate that was locked onto the PO at order time.
        fx_rate_ppm = self._po_rate_ppm(po_id)
        reserved_bucket = dc_reserved(po["dc_id"])
        available_bucket = dc_available(po["dc_id"])

        released_total = 0
        new_breakdown = []
        for sku_id, supplier_id in pair_order:
            new_quantity = new_quantities[(sku_id, supplier_id)]
            delta = existing_pairs[(sku_id, supplier_id)] - new_quantity
            if delta > 0:
                movement_id = self._unique_movement_id(
                    "AMEND:%s:%s" % (po_id, sku_id)
                )
                self._apply_movement(
                    movement_id,
                    reserved_bucket,
                    available_bucket,
                    sku_id,
                    delta,
                    cause_id=po_id,
                )
                released_total += delta
            if new_quantity > 0:
                new_breakdown.append(
                    {
                        "sku_id": sku_id,
                        "supplier_id": supplier_id,
                        "quantity_each": new_quantity,
                    }
                )

        # Refund each (store, supplier) bucket by exactly the reduction that
        # was charged against it (the reduced base cost is re-derived with the
        # FX rate locked onto the PO).
        old_charges = self._po_credit_charges_for(po)
        new_original_costs = {}
        for entry in new_breakdown:
            sku_id = entry["sku_id"]
            supplier_id = entry["supplier_id"]
            line_price = self._po_line_price_for(po_id, sku_id, supplier_id)
            if line_price is None:
                line_price = unit_price
            new_original_costs[supplier_id] = (
                new_original_costs.get(supplier_id, 0)
                + entry["quantity_each"] * line_price
            )
        new_original_total = sum(new_original_costs.values())
        new_charges = dict(
            (
                supplier_id,
                self._to_base_amount(amount, fx_rate_ppm),
            )
            for supplier_id, amount in new_original_costs.items()
        )
        refunded_total = 0
        for supplier_id in set(old_charges) | set(new_charges):
            if supplier_id is None:
                continue
            delta_amount = old_charges.get(supplier_id, 0) - new_charges.get(
                supplier_id, 0
            )
            if delta_amount > 0:
                refunded_total += self._refund_store_credit(
                    po["store_id"], supplier_id, delta_amount
                )
        self._record_po_credit_charges(po_id, new_charges)

        new_lines = self._lines_payload_from_records(new_breakdown)
        po["lines"] = copy.deepcopy(new_lines)
        new_pricing = self._po_pricing.get(po_id)
        currency = None
        if new_pricing is not None:
            currency = new_pricing["currency"]
        else:
            currency = self._store_currency(po.get("store_id"))
        record = self._record_po_pricing(
            po_id, currency, new_original_total, fx_rate_ppm
        )
        po["total_cost"] = record["base_total_cost"]
        self._po_line_breakdown[po_id] = new_breakdown

        self._emit_event(
            EVENT_PO_AMENDED,
            po_id,
            store_id=po["store_id"],
            dc_id=po["dc_id"],
            sku_id=self._po_single_sku_id(po),
            quantity_each=released_total,
            amount=refunded_total,
        )
        return {
            "po_id": po_id,
            "status": PO_STATUS_RESERVED,
            "released_each": released_total,
            "refunded_credit": refunded_total,
            "total_cost": po["total_cost"],
            "lines": copy.deepcopy(new_lines),
        }

    def _release_allocation_stock(self, record, movement_prefix):
        dc_id = record["dc_id"]
        sku_id = record["sku_id"]
        released_each = 0
        for entry in record.get("allocations", []):
            quantity_each = entry.get("allocated_each", 0)
            if quantity_each <= 0:
                continue
            movement_id = self._unique_movement_id(
                "%s:%s" % (movement_prefix, entry["store_id"])
            )
            self._apply_movement(
                movement_id,
                dc_reserved(dc_id),
                dc_available(dc_id),
                sku_id,
                quantity_each,
                cause_id=record.get("allocation_id"),
            )
            released_each += quantity_each
        return released_each

    def _op_release_allocation(self, req):
        allocation_id = _req_str(req, "allocation_id")
        record = self._allocations.get(allocation_id)
        if record is None:
            raise ApiError(
                "ALLOCATION_NOT_FOUND",
                "unknown allocation_id: %s" % (allocation_id,),
            )
        status = record.get("status", ALLOC_STATUS_ACTIVE)
        if status != ALLOC_STATUS_ACTIVE:
            raise ApiError(
                "INVALID_STATE",
                "allocation %s is %s" % (allocation_id, status),
            )
        released_each = self._release_allocation_stock(
            record, "RELALLOC:%s" % (allocation_id,)
        )
        record["status"] = ALLOC_STATUS_RELEASED
        return {
            "allocation_id": allocation_id,
            "dc_id": record["dc_id"],
            "sku_id": record["sku_id"],
            "released_each": released_each,
            "status": ALLOC_STATUS_RELEASED,
        }

    # ------------------------------------------------------------------ #
    # Part 11: deterministic business clock and reservation expiry
    # ------------------------------------------------------------------ #

    def _op_set_clock(self, req):
        now = _req_date(req, "now")
        if self._clock is not None and now < self._clock:
            raise ApiError(
                "INVALID_DATE",
                "the business clock cannot move backwards from %s to %s"
                % (self._clock, now),
            )
        self._clock = now
        return {"now": now}

    def _op_get_clock(self, req):
        return {"now": self._clock}

    def _op_advance_clock(self, req):
        to = _req_date(req, "to")
        if self._clock is None:
            raise ApiError(
                "CLOCK_NOT_SET", "the business clock has not been set"
            )
        if to < self._clock:
            raise ApiError(
                "INVALID_DATE",
                "the business clock cannot move backwards from %s to %s"
                % (self._clock, to),
            )

        # Collect every due expiry, ordered deterministically by
        # (expires_at, id).
        events = []
        for po_id, expires_at in self._po_expires_at.items():
            po = self._pos.get(po_id)
            if po is None or po["status"] != PO_STATUS_RESERVED:
                continue
            if expires_at <= to:
                events.append((expires_at, po_id, "po"))
        for allocation_id, record in self._allocations.items():
            if record.get("status", ALLOC_STATUS_ACTIVE) != ALLOC_STATUS_ACTIVE:
                continue
            expires_at = record.get("expires_at")
            if expires_at is None:
                continue
            if expires_at <= to:
                events.append((expires_at, allocation_id, "allocation"))
        events.sort(key=lambda event: (event[0], event[1]))

        self._clock = to

        expired_ids = []
        released_total = 0
        refunded_total = 0
        for expires_at, identifier, kind in events:
            if kind == "po":
                po = self._pos.get(identifier)
                if po is None or po["status"] != PO_STATUS_RESERVED:
                    continue
                released, refunded = self._release_po(
                    po, PO_STATUS_EXPIRED, "EXPIRE:%s" % (identifier,)
                )
                self._refresh_split_root(identifier)
                self._emit_event(
                    EVENT_PO_EXPIRED,
                    identifier,
                    store_id=po["store_id"],
                    dc_id=po["dc_id"],
                    sku_id=self._po_single_sku_id(po),
                    quantity_each=released,
                    amount=refunded,
                )
            else:
                record = self._allocations.get(identifier)
                if record is None:
                    continue
                if record.get("status") != ALLOC_STATUS_ACTIVE:
                    continue
                released = self._release_allocation_stock(
                    record, "EXPIREALLOC:%s" % (identifier,)
                )
                refunded = 0
                record["status"] = ALLOC_STATUS_EXPIRED
            expired_ids.append(identifier)
            released_total += released
            refunded_total += refunded

        return {
            "now": to,
            "expired_ids": expired_ids,
            "released_each": released_total,
            "refunded_credit": refunded_total,
        }

    # ------------------------------------------------------------------ #
    # Part 12: vendor-managed inventory (VMI)
    # ------------------------------------------------------------------ #

    def _trailing_consumption_each(self, store_id, sku_id, as_of_date):
        """Sum reported consumption over [as_of_date - 6d, as_of_date]."""
        end = _iso_date_to_date(as_of_date)
        start = end - datetime.timedelta(days=VMI_CONSUMPTION_WINDOW_DAYS - 1)
        total = 0
        for (key_store_id, key_sku_id, day), quantity_each in (
            self._store_consumption.items()
        ):
            if key_store_id != store_id or key_sku_id != sku_id:
                continue
            day_date = _iso_date_to_date(day)
            if start <= day_date <= end:
                total += quantity_each
        return total

    def _op_set_vmi_config(self, req):
        supplier_id = _req_str(req, "supplier_id")
        store_id = _req_str(req, "store_id")
        sku_id = _req_str(req, "sku_id")
        dc_id = _req_str(req, "dc_id")
        cover_days = _req_positive_int(req, "cover_days")
        unit_price = _req_non_negative_int(req, "unit_price")

        sku = self._require_sku(sku_id)
        # The supplier must be the sku's default supplier or a registered
        # vendor pack supplier for that sku.
        self._resolve_supplier_pack(sku, supplier_id)
        self._require_store(store_id)
        self._require_dc(dc_id)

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

    def _op_report_store_consumption(self, req):
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        consumed_each = _req_positive_int(req, "consumed_each")
        day = _req_date(req, "day")

        key = (store_id, sku_id, day)
        total = self._store_consumption.get(key, 0) + consumed_each
        self._store_consumption[key] = total
        return {
            "store_id": store_id,
            "sku_id": sku_id,
            "day": day,
            "total_consumed_day_each": total,
        }

    def _op_vmi_replenish(self, req):
        po_id = _req_str(req, "po_id")
        supplier_id = _req_str(req, "supplier_id")
        store_id = _req_str(req, "store_id")
        sku_id = _req_str(req, "sku_id")

        if po_id in self._pos:
            raise ApiError("DUPLICATE_ID", "po already exists: %s" % (po_id,))

        config = self._vmi_configs.get((supplier_id, store_id, sku_id))
        if config is None:
            raise ApiError(
                "VMI_CONFIG_NOT_FOUND",
                "no vmi config for supplier %s store %s sku %s"
                % (supplier_id, store_id, sku_id),
            )

        store = self._require_store(store_id)
        sku = self._require_sku(sku_id)
        dc_id = config["dc_id"]
        self._require_dc(dc_id)

        units_per_case, cases_per_pallet, _ = self._resolve_supplier_pack(
            sku, supplier_id
        )
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        as_of_date = self._resolve_as_of_date(req)
        ttl_days = self._optional_ttl_days(req)
        expires_at = self._expiry_from_ttl(ttl_days)

        quantity_each = _to_each_with_pack(
            quantity, unit, units_per_case, cases_per_pallet
        )

        trailing_7d_each = self._trailing_consumption_each(
            store_id, sku_id, as_of_date
        )
        max_replenish_each = (
            trailing_7d_each * config["cover_days"]
        ) // VMI_CONSUMPTION_WINDOW_DAYS
        if quantity_each > max_replenish_each:
            raise ApiError(
                "VMI_CAP_EXCEEDED",
                "replenishment of %d exceeds the VMI cap of %d each"
                % (quantity_each, max_replenish_each),
            )

        mult = self._order_multiple(sku_id)
        if quantity_each % mult != 0:
            raise ApiError(
                "ORDER_MULTIPLE_VIOLATION",
                "quantity %d for sku %s is not a multiple of %d"
                % (quantity_each, sku_id, mult),
            )

        if self._is_frozen(dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN", "frozen stock location for dc %s" % (dc_id,)
            )

        available_bucket = dc_available(dc_id)
        if self._balance(available_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_AVAILABILITY",
                "insufficient available stock for sku %s in %s"
                % (sku_id, available_bucket),
            )

        store_currency = self._store_currency(store_id)
        fx_rate_ppm = self._require_fx_rate(
            store_currency, BASE_CURRENCY, self._order_date()
        )
        vmi_unit_price = config["unit_price"]
        original_total_cost = quantity_each * vmi_unit_price
        total_cost = self._to_base_amount(original_total_cost, fx_rate_ppm)
        self._check_credit(store, {supplier_id: total_cost})

        # ---- All validations passed: apply mutations atomically. -------- #
        movement_id = self._unique_movement_id("VMI:%s:L1" % (po_id,))
        self._apply_movement(
            movement_id,
            available_bucket,
            dc_reserved(dc_id),
            sku_id,
            quantity_each,
            cause_id=po_id,
        )
        self._charge_store_credit(store_id, supplier_id, total_cost)

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": PO_STATUS_RESERVED,
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._pos[po_id] = po
        self._po_unit_price[po_id] = vmi_unit_price
        self._po_line_prices[po_id] = {
            (sku_id, supplier_id): vmi_unit_price
        }
        self._record_po_line_breakdown(
            po_id,
            [
                {
                    "sku_id": sku_id,
                    "supplier_id": supplier_id,
                    "quantity_each": quantity_each,
                }
            ],
        )
        self._record_po_credit_charges(po_id, {supplier_id: total_cost})
        self._record_po_pricing(
            po_id, store_currency, original_total_cost, fx_rate_ppm
        )
        if expires_at is not None:
            self._po_expires_at[po_id] = expires_at

        self._emit_event(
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
            "supplier_id": supplier_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_cost": total_cost,
            "max_replenish_each": max_replenish_each,
            "status": PO_STATUS_RESERVED,
        }

    # ------------------------------------------------------------------ #
    # Part 13: per-supplier store credit policy
    # ------------------------------------------------------------------ #

    def _op_set_supplier_credit(self, req):
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)
        supplier_id = _req_str(req, "supplier_id")
        self._require_supplier(supplier_id)
        credit_limit = _req_non_negative_int(req, "credit_limit")

        self._supplier_credit_limits[(store_id, supplier_id)] = credit_limit
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def _op_get_supplier_credit(self, req):
        store_id = _req_str(req, "store_id")
        store = self._require_store(store_id)
        supplier_id = _req_str(req, "supplier_id")
        self._require_supplier(supplier_id)

        credit_limit = self._credit_limit_for(store, supplier_id)
        credit_used = self._credit_used_for(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }

    # ------------------------------------------------------------------ #
    # Part 13b: physical cycle counts during activity
    # ------------------------------------------------------------------ #

    def _reduce_lots_fefo(self, dc_id, sku_id, quantity_each):
        """Shrink the nearest-expiry lots of a location by `quantity_each`."""
        lots = [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id
            and lot["sku_id"] == sku_id
            and lot.get("status") != LOT_STATUS_RECALLED
            and lot["available_each"] > 0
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

    def _short_po_lot_allocations(self, po_id, shorted_each):
        """Release `shorted_each` of a lot-allocated PO's FEFO reservations.

        Units lost during a cycle count are gone for good, so the lot
        reservations are reduced (never moved back to lot availability).
        The reductions are taken from the newest (latest-expiry) lots first.
        """
        allocations = self._po_lot_allocations.get(po_id)
        if not allocations:
            return 0
        remaining = shorted_each
        released = 0
        for allocation in reversed(allocations):
            if remaining <= 0:
                break
            take = allocation["quantity_each"]
            if take > remaining:
                take = remaining
            if take <= 0:
                continue
            lot = self._lots.get(allocation["lot_id"])
            if lot is not None:
                if lot["reserved_each"] < take:
                    take = lot["reserved_each"]
                if take <= 0:
                    continue
                lot["reserved_each"] -= take
            allocation["quantity_each"] -= take
            remaining -= take
            released += take
        return released

    def _short_picked_po_candidates(self, dc_id, sku_id):
        """Active RESERVED POs of a location containing a sku, newest first."""
        candidates = []
        for po in self._pos.values():
            if po.get("status") != PO_STATUS_RESERVED:
                continue
            if po.get("dc_id") != dc_id:
                continue
            for line in po.get("lines", []):
                if line.get("sku_id") != sku_id:
                    continue
                if line.get("quantity_each", 0) <= 0:
                    continue
                candidates.append(po)
                break
        candidates.reverse()
        return candidates

    def _short_pick_po_line(self, po, sku_id, amount):
        """Shorten a PO line for `sku_id` by up to `amount` EACH.

        Returns the short-pick record, or None when nothing could be taken.
        """
        po_id = po["po_id"]
        remaining = amount
        shorted_each = 0
        for line in po.get("lines", []):
            if remaining <= 0:
                break
            if line.get("sku_id") != sku_id:
                continue
            line_each = line.get("quantity_each", 0)
            if line_each <= 0:
                continue
            take = line_each
            if take > remaining:
                take = remaining
            line["quantity_each"] = line_each - take
            remaining -= take
            shorted_each += take
        if shorted_each <= 0:
            return None

        unit_price = self._po_unit_price_for(po)
        line_price = self._po_line_price_for(
            po_id, sku_id, self._po_line_supplier(po_id, sku_id)
        )
        if line_price is None:
            line_price = unit_price
        fx_rate_ppm = self._po_rate_ppm(po_id)
        original_refund = shorted_each * line_price
        refund_target = self._to_base_amount(original_refund, fx_rate_ppm)
        store_id = po["store_id"]
        supplier_id = self._po_line_supplier(po_id, sku_id)

        refunded_credit = 0
        if supplier_id is not None and refund_target > 0:
            refunded_credit = self._refund_store_credit(
                store_id, supplier_id, refund_target
            )
            charges = self._po_credit_charges.get(po_id)
            if charges is not None:
                charges[supplier_id] = max(
                    0, charges.get(supplier_id, 0) - refund_target
                )

        breakdown = self._po_line_breakdown.get(po_id)
        if breakdown is not None:
            remaining = shorted_each
            for entry in breakdown:
                if remaining <= 0:
                    break
                if entry["sku_id"] != sku_id:
                    continue
                take = entry["quantity_each"]
                if take > remaining:
                    take = remaining
                entry["quantity_each"] -= take
                remaining -= take

        self._short_po_lot_allocations(po_id, shorted_each)
        po["total_cost"] = po.get("total_cost", 0) - refund_target
        pricing = self._po_pricing.get(po_id)
        if pricing is not None:
            new_original = pricing["original_total_cost"] - original_refund
            if new_original < 0:
                new_original = 0
            record = self._record_po_pricing(
                po_id, pricing["currency"], new_original, fx_rate_ppm
            )
            record["base_total_cost"] = po["total_cost"]
        po["status"] = PO_STATUS_SHORT_PICKED
        self._po_expires_at.pop(po_id, None)

        return {
            "po_id": po_id,
            "shorted_each": shorted_each,
            "refunded_credit": refunded_credit,
        }

    def _op_submit_cycle_count(self, req):
        count_id = _req_str(req, "count_id")
        if count_id in self._cycle_counts:
            raise ApiError(
                "DUPLICATE_ID", "cycle count already exists: %s" % (count_id,)
            )
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        counted_each = _req_non_negative_int(req, "counted_each")

        available_bucket = dc_available(dc_id)
        reserved_bucket = dc_reserved(dc_id)
        available_each = self._balance(available_bucket, sku_id)
        reserved_each = self._balance(reserved_bucket, sku_id)
        expected_each = max(0, available_each) + max(0, reserved_each)
        variance_each = counted_each - expected_each

        short_picked_pos = []
        if variance_each > 0:
            self._apply_movement(
                self._unique_movement_id("CYCLE:%s:GAIN" % (count_id,)),
                EXTERNAL_ADJUSTMENT,
                available_bucket,
                sku_id,
                variance_each,
                cause_id=count_id,
            )
        elif variance_each < 0:
            loss = -variance_each
            take_avail = min(max(0, available_each), loss)
            if take_avail > 0:
                self._apply_movement(
                    self._unique_movement_id(
                        "CYCLE:%s:LOSS:AVAILABLE" % (count_id,)
                    ),
                    available_bucket,
                    EXTERNAL_ADJUSTMENT,
                    sku_id,
                    take_avail,
                    cause_id=count_id,
                )
                self._reduce_lots_fefo(dc_id, sku_id, take_avail)
            remaining_loss = loss - take_avail
            if remaining_loss > 0:
                self._apply_movement(
                    self._unique_movement_id(
                        "CYCLE:%s:LOSS:RESERVED" % (count_id,)
                    ),
                    reserved_bucket,
                    EXTERNAL_ADJUSTMENT,
                    sku_id,
                    remaining_loss,
                    cause_id=count_id,
                )
                for po in self._short_picked_po_candidates(dc_id, sku_id):
                    if remaining_loss <= 0:
                        break
                    entry = self._short_pick_po_line(po, sku_id, remaining_loss)
                    if entry is None:
                        continue
                    short_picked_pos.append(entry)
                    remaining_loss -= entry["shorted_each"]

        if variance_each != 0:
            self._emit_event(
                EVENT_CYCLE_COUNT_ADJUSTED,
                count_id,
                store_id=None,
                dc_id=dc_id,
                sku_id=sku_id,
                quantity_each=abs(variance_each),
                amount=0,
            )

        result = {
            "count_id": count_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expected_each": expected_each,
            "counted_each": counted_each,
            "variance_each": variance_each,
            "short_picked_pos": short_picked_pos,
        }
        self._cycle_counts[count_id] = copy.deepcopy(result)
        return result

    # ------------------------------------------------------------------ #
    # Part 14: append-only event outbox and settlement summary
    # ------------------------------------------------------------------ #

    def _op_get_outbox(self, req):
        after_seq = _optional_strict_int(req, "after_seq", 0, 0)
        limit = _optional_strict_int(
            req, "limit", OUTBOX_DEFAULT_LIMIT, 1
        )
        events = []
        for event in self._outbox:
            if event["seq"] <= after_seq:
                continue
            events.append(copy.deepcopy(event))
            if len(events) >= limit:
                break
        return {
            "events": events,
            "last_seq": self._last_seq,
            "acked_seq": self._outbox_acked_seq,
        }

    def _op_ack_outbox(self, req):
        seq = _req_strict_int(req, "seq")
        last_seq = self._last_seq
        if seq < self._outbox_acked_seq or seq > last_seq:
            raise ApiError(
                "SEQ_OUT_OF_RANGE",
                "seq %d must be between %d and %d"
                % (seq, self._outbox_acked_seq, last_seq),
            )
        self._outbox_acked_seq = seq
        return {"acked_seq": self._outbox_acked_seq}

    def _op_get_settlement(self, req):
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)

        dispatched_cost = 0
        rma_credits = 0
        discrepancy_credits = 0
        for event in self._outbox:
            if event["store_id"] != store_id:
                continue
            event_type = event["event_type"]
            if event_type == EVENT_PO_DISPATCHED:
                dispatched_cost += event["amount"]
            elif event_type == EVENT_RMA_DISPOSED:
                rma_credits += event["amount"]
            elif event_type == EVENT_DISCREPANCY_RECORDED:
                discrepancy_credits += event["amount"]

        return {
            "store_id": store_id,
            "dispatched_cost": dispatched_cost,
            "rma_credits": rma_credits,
            "discrepancy_credits": discrepancy_credits,
            "net_payable": dispatched_cost - rma_credits - discrepancy_credits,
        }

    # ------------------------------------------------------------------ #
    # Part 15: as-of audit query and movement lineage (read-only)
    # ------------------------------------------------------------------ #

    def _require_movement(self, movement_id):
        record = self._movement_by_id.get(movement_id)
        if record is None:
            raise ApiError(
                "MOVEMENT_NOT_FOUND", "unknown movement_id: %s" % (movement_id,)
            )
        return record

    def _op_get_movement_meta(self, req):
        movement_id = _req_str(req, "movement_id")
        record = self._require_movement(movement_id)
        cause_ref = record["cause_ref"]
        return {
            "movement_id": record["movement_id"],
            "from_bucket": record["from_bucket"],
            "to_bucket": record["to_bucket"],
            "sku_id": record["sku_id"],
            "quantity_each": record["quantity_each"],
            "occurred_at": record["occurred_at"],
            "cause_ref": {"op": cause_ref["op"], "id": cause_ref["id"]},
        }

    def _op_get_balance_as_of(self, req):
        bucket = _req_str(req, "bucket")
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        as_of_date = _req_date(req, "as_of_date")

        total = 0
        for movement in self._movements_by_bucket_sku.get((bucket, sku_id), ()):
            occurred_at = movement["occurred_at"]
            # Undated movements never contribute to a point-in-time balance.
            if occurred_at is None or occurred_at > as_of_date:
                continue
            if movement["to_bucket"] == bucket:
                total += movement["quantity_each"]
            if movement["from_bucket"] == bucket:
                total -= movement["quantity_each"]

        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quantity_each": total,
        }

    def _op_trace_movement(self, req):
        movement_id = _req_str(req, "movement_id")
        record = self._require_movement(movement_id)
        entity_id = record["cause_ref"]["id"]

        chain = []
        for movement in self._movements_by_cause.get(entity_id, ()):
            chain.append(
                {
                    "movement_id": movement["movement_id"],
                    "op": movement["cause_ref"]["op"],
                    "from_bucket": movement["from_bucket"],
                    "to_bucket": movement["to_bucket"],
                    "quantity_each": movement["quantity_each"],
                    "occurred_at": movement["occurred_at"],
                }
            )
            if movement["movement_id"] == movement_id:
                break

        return {
            "movement_id": movement_id,
            "entity_id": entity_id,
            "chain": chain,
        }

    # ------------------------------------------------------------------ #
    # Part 18: regional partitioning and inter-region transfers
    # ------------------------------------------------------------------ #

    def _op_set_store_region(self, req):
        store_id = _req_str(req, "store_id")
        self._require_store(store_id)
        region = _req_str(req, "region")
        self._store_regions[store_id] = region
        return {"store_id": store_id, "region": region}

    def _op_initiate_region_transfer(self, req):
        transfer_id = _req_str(req, "transfer_id")
        if transfer_id in self._region_transfers:
            raise ApiError(
                "DUPLICATE_ID",
                "region transfer already exists: %s" % (transfer_id,),
            )
        from_dc_id = _req_str(req, "from_dc_id")
        from_dc = self._require_dc(from_dc_id)
        to_dc_id = _req_str(req, "to_dc_id")
        to_dc = self._require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise ApiError(
                "INVALID_REQUEST",
                "from_dc_id and to_dc_id must be distinct",
            )
        from_region = from_dc["region"]
        to_region = to_dc["region"]
        if from_region == to_region:
            raise ApiError(
                "SAME_REGION",
                "dc %s and dc %s are both in region %s"
                % (from_dc_id, to_dc_id, from_region),
            )
        sku_id = _req_str(req, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _req_positive_int(req, "quantity")
        unit = _req_unit(req)
        quantity_each = _to_each(sku, quantity, unit)

        if self._is_frozen(from_dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN",
                "frozen stock location for dc %s" % (from_dc_id,),
            )
        if self._is_frozen(to_dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN",
                "frozen stock location for dc %s" % (to_dc_id,),
            )

        source_bucket = dc_available(from_dc_id)
        if self._balance(source_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (source_bucket, sku_id),
            )

        transit_bucket = region_in_transit(from_dc_id, to_dc_id)
        movement_id = self._unique_movement_id(
            "REGION_TRANSFER:%s:INIT" % (transfer_id,)
        )
        self._apply_movement(
            movement_id,
            source_bucket,
            transit_bucket,
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "from_region": from_region,
            "to_region": to_region,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": TRANSFER_STATUS_IN_TRANSIT,
        }
        self._region_transfers[transfer_id] = transfer
        return copy.deepcopy(transfer)

    def _op_complete_region_transfer(self, req):
        transfer_id = _req_str(req, "transfer_id")
        transfer = self._region_transfers.get(transfer_id)
        if transfer is None:
            raise ApiError(
                "TRANSFER_NOT_FOUND", "unknown transfer_id: %s" % (transfer_id,)
            )
        if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
            raise ApiError(
                "INVALID_STATE",
                "transfer %s is %s" % (transfer_id, transfer["status"]),
            )
        from_dc_id = transfer["from_dc_id"]
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if self._is_frozen(to_dc_id, sku_id):
            raise ApiError(
                "LOCATION_FROZEN",
                "frozen stock location for dc %s" % (to_dc_id,),
            )
        quantity_each = transfer["quantity_each"]
        transit_bucket = region_in_transit(from_dc_id, to_dc_id)
        if self._balance(transit_bucket, sku_id) < quantity_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient stock in %s for sku %s"
                % (transit_bucket, sku_id),
            )

        movement_id = self._unique_movement_id(
            "REGION_TRANSFER:%s:COMPLETE" % (transfer_id,)
        )
        self._apply_movement(
            movement_id,
            transit_bucket,
            dc_available(to_dc_id),
            sku_id,
            quantity_each,
            cause_id=transfer_id,
        )
        transfer["status"] = TRANSFER_STATUS_COMPLETED
        return copy.deepcopy(transfer)

    def _op_get_region_summary(self, req):
        region = _req_str(req, "region")
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        dc_available_each = 0
        dc_reserved_each = 0
        for dc in self._dcs.values():
            if dc.get("region") != region:
                continue
            dc_id = dc["dc_id"]
            dc_available_each += self._balance(dc_available(dc_id), sku_id)
            dc_reserved_each += self._balance(dc_reserved(dc_id), sku_id)

        in_transit_outbound_each = 0
        in_transit_inbound_each = 0
        for transfer in self._region_transfers.values():
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            if transfer["sku_id"] != sku_id:
                continue
            if self._dc_region(transfer["from_dc_id"]) == region:
                in_transit_outbound_each += transfer["quantity_each"]
            if self._dc_region(transfer["to_dc_id"]) == region:
                in_transit_inbound_each += transfer["quantity_each"]

        return {
            "region": region,
            "sku_id": sku_id,
            "dc_available_each": dc_available_each,
            "dc_reserved_each": dc_reserved_each,
            "in_transit_outbound_each": in_transit_outbound_each,
            "in_transit_inbound_each": in_transit_inbound_each,
        }

    # ------------------------------------------------------------------ #
    # Part 19: pluggable allocation policies and unified `place_order`
    # ------------------------------------------------------------------ #

    @staticmethod
    def _req_allocation_policy(req, key="policy"):
        """Require a valid allocation policy value (strict string)."""
        if key not in req:
            raise ApiError("INVALID_REQUEST", "%s is required" % (key,))
        value = req.get(key)
        if not isinstance(value, str) or value not in ALLOCATION_POLICIES:
            raise ApiError(
                "INVALID_REQUEST",
                "%s must be one of ALL_OR_NOTHING, SPLIT_ALLOWED, FEFO_STRICT"
                % (key,),
            )
        return value

    @staticmethod
    def _req_fair_share_policy(req):
        """Resolve the optional fair-share weighting policy of a request."""
        if "policy" not in req or req.get("policy") is None:
            return DEFAULT_FAIR_SHARE_POLICY
        value = req.get("policy")
        if not isinstance(value, str) or value not in FAIR_SHARE_POLICIES:
            raise ApiError(
                "INVALID_REQUEST",
                "policy must be one of TIER_WEIGHTED, "
                "PROPORTIONAL_TO_CONSUMPTION",
            )
        return value

    def _parse_policy_scope(self, req):
        """Resolve an allocation-policy scope ("GLOBAL" or "DC:<dc_id>").

        Returns the normalized scope string; the referenced DC must exist.
        """
        raw_scope = _req_str(req, "scope")
        if raw_scope == POLICY_SCOPE_GLOBAL:
            return POLICY_SCOPE_GLOBAL
        if raw_scope.startswith("DC:"):
            dc_id = raw_scope[3:].strip()
            if not dc_id:
                raise ApiError(
                    "INVALID_REQUEST",
                    "scope must be GLOBAL or DC:<dc_id>",
                )
            self._require_dc(dc_id)
            return "DC:%s" % (dc_id,)
        raise ApiError(
            "INVALID_REQUEST", "scope must be GLOBAL or DC:<dc_id>"
        )

    def _effective_allocation_policy(self, scope):
        """Resolve a scope to its effective policy (DC overrides GLOBAL)."""
        global_policy = self._allocation_policies.get(
            POLICY_SCOPE_GLOBAL, DEFAULT_ALLOCATION_POLICY
        )
        if scope == POLICY_SCOPE_GLOBAL:
            return global_policy
        return self._allocation_policies.get(scope, global_policy)

    def _resolve_place_order_policy(self, req):
        """Resolve the allocation policy an `place_order` request applies.

        An explicit `policy` always wins; otherwise the policy of the DC scope
        applies, falling back to the global policy.
        """
        if "policy" in req and req.get("policy") is not None:
            return self._req_allocation_policy(req, "policy")
        dc_id = req.get("dc_id")
        if isinstance(dc_id, str) and dc_id.strip():
            scope = "DC:%s" % (dc_id.strip(),)
            if scope in self._allocation_policies:
                return self._allocation_policies[scope]
        return self._allocation_policies.get(
            POLICY_SCOPE_GLOBAL, DEFAULT_ALLOCATION_POLICY
        )

    def _op_set_allocation_policy(self, req):
        scope = self._parse_policy_scope(req)
        policy = self._req_allocation_policy(req, "policy")
        self._allocation_policies[scope] = policy
        return {"scope": scope, "policy": policy}

    def _op_get_allocation_policy(self, req):
        # Read-only, but any supplied actor must still be well-formed.
        _parse_actor(req)
        scope = self._parse_policy_scope(req)
        return {
            "scope": scope,
            "policy": self._effective_allocation_policy(scope),
        }

    def _place_order_fefo_request(self, req):
        """Translate a `place_order` request into a `reserve_fefo_po` one.

        FEFO reservation is single-line: either the direct `sku_id` /
        `quantity` / `unit` fields or a single-element `lines` list.
        """
        sub = dict(req)
        sub["op"] = "reserve_fefo_po"
        sub.pop("policy", None)
        sub.pop("allow_split", None)
        if "sku_id" in req:
            sub.pop("lines", None)
            return sub
        lines = req.get("lines")
        if (
            not isinstance(lines, list)
            or len(lines) != 1
            or not isinstance(lines[0], dict)
        ):
            raise ApiError(
                "INVALID_REQUEST",
                "FEFO_STRICT requires a single-line order",
            )
        line = lines[0]
        sub.pop("lines", None)
        sub["sku_id"] = line.get("sku_id")
        sub["quantity"] = line.get("quantity")
        sub["unit"] = line.get("unit")
        if "supplier_id" not in sub and "supplier_id" in line:
            sub["supplier_id"] = line.get("supplier_id")
        return sub

    def _op_place_order(self, req):
        policy = self._resolve_place_order_policy(req)
        if policy == POLICY_FEFO_STRICT:
            sub = self._place_order_fefo_request(req)
        else:
            sub = dict(req)
            sub["op"] = "submit_po"
            sub["allow_split"] = policy == POLICY_SPLIT_ALLOWED
            sub.pop("policy", None)

        # Dispatch through the normal `handle` pipeline so the delegated
        # operation keeps its exact semantics, stamping and error codes.
        response = self.handle(sub)
        if not response.get("ok"):
            error = response.get("error") or {}
            raise ApiError(
                error.get("code", ERROR_VALIDATION),
                error.get("message", "place_order rejected"),
            )
        data = response["data"]
        data["policy_applied"] = policy
        return data

    # ------------------------------------------------------------------ #
    # Part 20: deterministic seeded batch execution
    # ------------------------------------------------------------------ #

    def _op_submit_batch(self, req):
        batch_id = _req_str(req, "batch_id")
        if batch_id in self._batch_ids:
            raise ApiError(
                "CONFLICT", "batch already submitted: %s" % (batch_id,)
            )

        raw_requests = req.get("requests")
        if not isinstance(raw_requests, list) or not raw_requests:
            raise ApiError(
                "INVALID_REQUEST", "requests must be a non-empty list"
            )
        for index, item in enumerate(raw_requests):
            if not isinstance(item, dict):
                raise ApiError(
                    "INVALID_REQUEST",
                    "requests[%d] must be an object" % (index,),
                )
            if item.get("op") == "submit_batch":
                raise ApiError(
                    "INVALID_REQUEST",
                    "nested submit_batch is not allowed (requests[%d])"
                    % (index,),
                )

        seed = req.get("seed")
        if type(seed) is not int:
            raise ApiError("INVALID_INTEGER", "seed must be an integer")

        # Deterministic Fisher-Yates permutation driven by a 31-bit LCG.
        order = list(range(len(raw_requests)))
        state = seed & 0x7FFFFFFF
        for i in range(len(order) - 1, 0, -1):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            j = state % (i + 1)
            order[i], order[j] = order[j], order[i]

        # All validation passed: the batch id is consumed and the inner
        # requests run sequentially in the permuted order.
        self._batch_ids.add(batch_id)

        results = []
        succeeded = 0
        failed = 0
        for index in order:
            response = self.handle(raw_requests[index])
            ok = bool(response.get("ok"))
            if ok:
                succeeded += 1
            else:
                failed += 1
            results.append(
                {"index": index, "ok": ok, "response": response}
            )

        return {
            "batch_id": batch_id,
            "seed": seed,
            "total": len(raw_requests),
            "succeeded": succeeded,
            "failed": failed,
            "execution_order": order,
            "results": results,
        }

    # ------------------------------------------------------------------ #
    # Part 21: SKU lifecycle (discontinuation) and substitution
    # ------------------------------------------------------------------ #

    def _op_discontinue_sku(self, req):
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        if self._is_discontinued(sku_id):
            raise ApiError(
                "INVALID_STATE", "sku %s is already discontinued" % (sku_id,)
            )

        replacement_sku_id = None
        raw_replacement = req.get("replacement_sku_id")
        if raw_replacement is not None:
            if not isinstance(raw_replacement, str) or not raw_replacement.strip():
                raise ApiError(
                    "INVALID_REQUEST",
                    "replacement_sku_id must be a non-empty string",
                )
            replacement_sku_id = raw_replacement.strip()
            if replacement_sku_id == sku_id:
                raise ApiError(
                    "INVALID_STATE",
                    "sku %s cannot replace itself" % (sku_id,),
                )
            self._require_sku(replacement_sku_id)
            if self._is_discontinued(replacement_sku_id):
                raise ApiError(
                    "INVALID_STATE",
                    "replacement sku %s is discontinued"
                    % (replacement_sku_id,),
                )

        self._sku_discontinued[sku_id] = replacement_sku_id
        return {
            "sku_id": sku_id,
            "status": SKU_STATUS_DISCONTINUED,
            "replacement_sku_id": replacement_sku_id,
        }

    def _op_set_substitution(self, req):
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        raw_substitutes = req.get("substitutes")
        if not isinstance(raw_substitutes, list) or not raw_substitutes:
            raise ApiError(
                "INVALID_REQUEST", "substitutes must be a non-empty list"
            )

        parsed = []
        seen = set()
        for index, entry in enumerate(raw_substitutes):
            if not isinstance(entry, dict):
                raise ApiError(
                    "INVALID_REQUEST",
                    "substitutes[%d] must be an object" % (index,),
                )
            sub_sku_id = _req_str(entry, "sku_id")
            if sub_sku_id == sku_id:
                raise ApiError(
                    "INVALID_REQUEST",
                    "sku %s cannot substitute itself" % (sku_id,),
                )
            if sub_sku_id in seen:
                raise ApiError(
                    "INVALID_REQUEST",
                    "duplicate substitute sku: %s" % (sub_sku_id,),
                )
            self._require_sku(sub_sku_id)
            if self._is_discontinued(sub_sku_id):
                raise ApiError(
                    "INVALID_STATE",
                    "substitute sku %s is discontinued" % (sub_sku_id,),
                )
            ratio = entry.get("ratio")
            if type(ratio) is not int:
                raise ApiError("INVALID_INTEGER", "ratio must be an integer")
            if ratio <= 0:
                raise ApiError(
                    "INVALID_INTEGER", "ratio must be greater than 0"
                )
            seen.add(sub_sku_id)
            parsed.append({"sku_id": sub_sku_id, "ratio": ratio})

        self._substitutions[sku_id] = parsed
        return {
            "sku_id": sku_id,
            "substitutes": [dict(item) for item in parsed],
        }

    def _op_get_substitutable_atp(self, req):
        # Read-only, but any supplied actor must still be well-formed.
        _parse_actor(req)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        available_bucket = dc_available(dc_id)

        direct_available_each = 0
        if not self._is_discontinued(sku_id) and not self._is_frozen(
            dc_id, sku_id
        ):
            direct_available_each = self._balance(available_bucket, sku_id)
            if direct_available_each < 0:
                direct_available_each = 0

        substitute_available_equiv_each = 0
        for substitution in self._substitutions.get(sku_id, []):
            sub_sku_id = substitution["sku_id"]
            if self._is_discontinued(sub_sku_id):
                continue
            if self._is_frozen(dc_id, sub_sku_id):
                continue
            available_sub = self._balance(available_bucket, sub_sku_id)
            if available_sub < 0:
                available_sub = 0
            substitute_available_equiv_each += available_sub // substitution["ratio"]

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "direct_available_each": direct_available_each,
            "substitute_available_equiv_each": substitute_available_equiv_each,
            "total_available_equiv_each": (
                direct_available_each + substitute_available_equiv_each
            ),
        }

    # ------------------------------------------------------------------ #
    # Part 23: bins & zones sub-ledger
    # ------------------------------------------------------------------ #

    @staticmethod
    def _dc_available_dc_id(bucket):
        """Return the dc_id of a ``DC:<dc_id>:AVAILABLE`` bucket, or None."""
        if not isinstance(bucket, str):
            return None
        prefix = "DC:"
        suffix = ":AVAILABLE"
        if not bucket.startswith(prefix) or not bucket.endswith(suffix):
            return None
        dc_id = bucket[len(prefix) : -len(suffix)]
        if not dc_id:
            return None
        return dc_id

    @staticmethod
    def _optional_lot_id(req, key="lot_id"):
        """Resolve the optional `lot_id` of a request; None when omitted."""
        if key not in req:
            return None
        value = req.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise ApiError(
                "INVALID_REQUEST", "%s must be a non-empty string" % (key,)
            )
        stripped = value.strip()
        if not stripped:
            raise ApiError(
                "INVALID_REQUEST", "%s must be a non-empty string" % (key,)
            )
        return stripped

    def _bin_record(self, dc_id, bin_id):
        """Return a registered bin record, or None when it does not exist."""
        return self._bins.get((dc_id, bin_id))

    def _bin_quantity(self, dc_id, bin_id, sku_id):
        """Quantity of `sku_id` currently held by a named bin."""
        stock = self._bin_stock.get((dc_id, bin_id))
        if not stock:
            return 0
        return stock.get(sku_id, 0)

    def _bin_total_each(self, dc_id, bin_id):
        """Total quantity held by a named bin across every sku."""
        stock = self._bin_stock.get((dc_id, bin_id))
        if not stock:
            return 0
        total = 0
        for quantity_each in stock.values():
            total += quantity_each
        return total

    def _dc_assigned_each(self, dc_id, sku_id):
        """Sum of every named bin's balance of `sku_id` in `dc_id`."""
        total = 0
        for bin_id in self._dc_bins.get(dc_id, {}):
            stock = self._bin_stock.get((dc_id, bin_id))
            if stock:
                total += stock.get(sku_id, 0)
        return total

    def _deduct_bins(self, dc_id, sku_id, quantity_each):
        """Consume `quantity_each` of `sku_id` from named bins of `dc_id`.

        Named bins are consumed in ascending `bin_id` order; any remainder is
        taken from UNASSIGNED stock (which needs no bookkeeping here).
        Returns the quantity actually taken out of named bins.
        """
        if quantity_each <= 0:
            return 0
        bins = self._dc_bins.get(dc_id)
        if not bins:
            return 0
        remaining = quantity_each
        taken_total = 0
        for bin_id in sorted(bins):
            if remaining <= 0:
                break
            stock = self._bin_stock.get((dc_id, bin_id))
            if not stock:
                continue
            held = stock.get(sku_id, 0)
            if held <= 0:
                continue
            take = held if held < remaining else remaining
            leftover = held - take
            if leftover > 0:
                stock[sku_id] = leftover
            else:
                del stock[sku_id]
                if not stock:
                    self._bin_stock.pop((dc_id, bin_id), None)
            remaining -= take
            taken_total += take
        return taken_total

    def _trim_bins_to_available(self, dc_id, sku_id):
        """Clamp named bins so assigned stock never exceeds AVAILABLE."""
        available = self._balance(dc_available(dc_id), sku_id)
        if available < 0:
            available = 0
        assigned = self._dc_assigned_each(dc_id, sku_id)
        excess = assigned - available
        if excess > 0:
            self._deduct_bins(dc_id, sku_id, excess)

    def _op_register_bin(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        bin_id = _req_str(req, "bin_id")
        zone = _req_str(req, "zone")
        capacity_each = _req_positive_int(req, "capacity_each")
        if (dc_id, bin_id) in self._bins:
            raise ApiError(
                "CONFLICT",
                "bin already exists: dc %s bin %s" % (dc_id, bin_id),
            )
        record = {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "zone": zone,
            "capacity_each": capacity_each,
        }
        self._bins[(dc_id, bin_id)] = record
        self._dc_bins.setdefault(dc_id, {})[bin_id] = record
        return dict(record)

    def _op_put_away(self, req):
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        bin_id = _req_str(req, "bin_id")
        bin_record = self._bin_record(dc_id, bin_id)
        if bin_record is None:
            raise ApiError(
                "NOT_FOUND",
                "unknown bin_id %s in dc %s" % (bin_id, dc_id),
            )
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        lot_id = self._optional_lot_id(req)
        if lot_id is not None:
            lot = self._lots.get(lot_id)
            if lot is None:
                raise ApiError(
                    "LOT_NOT_FOUND", "unknown lot_id: %s" % (lot_id,)
                )
            if lot["dc_id"] != dc_id or lot["sku_id"] != sku_id:
                raise ApiError(
                    "LOT_NOT_FOUND",
                    "lot %s does not belong to dc %s sku %s"
                    % (lot_id, dc_id, sku_id),
                )
        quantity_each = _req_positive_int(req, "quantity_each")

        capacity_each = bin_record["capacity_each"]
        bin_total_before = self._bin_total_each(dc_id, bin_id)
        if bin_total_before + quantity_each > capacity_each:
            raise ApiError(
                "VALIDATION",
                "put-away of %d exceeds the remaining capacity %d of bin %s"
                % (
                    quantity_each,
                    capacity_each - bin_total_before,
                    bin_id,
                ),
            )

        total_available_each = self._balance(dc_available(dc_id), sku_id)
        assigned_each = self._dc_assigned_each(dc_id, sku_id)
        unassigned_each = total_available_each - assigned_each
        if quantity_each > unassigned_each:
            raise ApiError(
                "INSUFFICIENT_STOCK",
                "insufficient unassigned available stock for sku %s in dc %s: "
                "%d requested, %d unassigned"
                % (sku_id, dc_id, quantity_each, unassigned_each),
            )

        # All validations passed: apply the sub-ledger allocation atomically.
        stock = self._bin_stock.setdefault((dc_id, bin_id), {})
        stock[sku_id] = stock.get(sku_id, 0) + quantity_each

        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "bin_total_each": self._bin_total_each(dc_id, bin_id),
            "unassigned_each": total_available_each
            - (assigned_each + quantity_each),
        }

    def _op_get_bin_balance(self, req):
        # Read-only, but any supplied actor must still be well-formed.
        _parse_actor(req)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        bin_id = _req_str(req, "bin_id")
        bin_record = self._bin_record(dc_id, bin_id)
        if bin_record is None:
            raise ApiError(
                "NOT_FOUND",
                "unknown bin_id %s in dc %s" % (bin_id, dc_id),
            )
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)
        capacity_each = bin_record["capacity_each"]
        return {
            "dc_id": dc_id,
            "bin_id": bin_id,
            "sku_id": sku_id,
            "quantity_each": self._bin_quantity(dc_id, bin_id, sku_id),
            "capacity_each": capacity_each,
            "available_capacity_each": (
                capacity_each - self._bin_total_each(dc_id, bin_id)
            ),
        }

    def _op_get_dc_bins_summary(self, req):
        # Read-only, but any supplied actor must still be well-formed.
        _parse_actor(req)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)
        sku_id = _req_str(req, "sku_id")
        self._require_sku(sku_id)

        total_available_each = self._balance(dc_available(dc_id), sku_id)
        bins = self._dc_bins.get(dc_id, {})
        rows = []
        assigned_each = 0
        for bin_id in sorted(bins):
            quantity_each = self._bin_quantity(dc_id, bin_id, sku_id)
            if quantity_each <= 0:
                continue
            assigned_each += quantity_each
            rows.append(
                {
                    "bin_id": bin_id,
                    "zone": bins[bin_id]["zone"],
                    "quantity_each": quantity_each,
                }
            )
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_available_each": total_available_each,
            "assigned_each": assigned_each,
            "unassigned_each": total_available_each - assigned_each,
            "bins": rows,
        }

    # ------------------------------------------------------------------ #
    # Part 25: automated replenishment planning
    # ------------------------------------------------------------------ #

    def _op_set_replenishment_policy(self, req):
        dc_id = _req_str(req, "dc_id")
        sku_id = _req_str(req, "sku_id")
        self._require_dc(dc_id)
        self._require_sku(sku_id)
        min_each = _req_non_negative_int(req, "min_each")
        max_each = _req_non_negative_int(req, "max_each")
        safety_stock_each = _req_non_negative_int(req, "safety_stock_each")
        if min_each > max_each:
            raise ApiError(
                "VALIDATION",
                "min_each (%d) must not exceed max_each (%d)"
                % (min_each, max_each),
            )
        policy = {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "min_each": min_each,
            "max_each": max_each,
            "safety_stock_each": safety_stock_each,
        }
        # Overwrites any existing policy for the (dc, sku) pair.
        self._replenishment_policies[(dc_id, sku_id)] = policy
        return dict(policy)

    def _op_set_supplier_lead_time(self, req):
        supplier_id = _req_str(req, "supplier_id")
        sku_id = _req_str(req, "sku_id")
        self._require_supplier(supplier_id)
        self._require_sku(sku_id)
        lead_time_days = _req_positive_int(req, "lead_time_days")
        self._supplier_lead_times[(supplier_id, sku_id)] = lead_time_days
        return {
            "supplier_id": supplier_id,
            "sku_id": sku_id,
            "lead_time_days": lead_time_days,
        }

    # ---- Replenishment position components --------------------------- #

    def _replenishment_open_spo_remaining(self, dc_id, sku_id):
        """Remaining (ordered - received) of open supplier POs for a pair."""
        total = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in INBOUND_SPO_STATUSES:
                continue
            total += spo["ordered_each"] - spo["received_each"]
        return total

    def _replenishment_inbound_transfer(self, dc_id, sku_id):
        """In-transit inter-DC and region transfer quantity inbound to a DC."""
        total = 0
        for transfers in (self._transfers, self._region_transfers):
            for transfer in transfers.values():
                if transfer["to_dc_id"] != dc_id:
                    continue
                if transfer["sku_id"] != sku_id:
                    continue
                if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                    continue
                total += transfer["quantity_each"]
        return total

    def _replenishment_backordered(self, dc_id, sku_id):
        """Backordered store PO quantity for a (dc, sku) pair."""
        total = 0
        for po in self._pos.values():
            if po["dc_id"] != dc_id:
                continue
            if po["status"] != PO_STATUS_BACKORDERED:
                continue
            for line in po.get("lines", []):
                if line["sku_id"] == sku_id:
                    total += line["quantity_each"]
        return total

    def _replenishment_supplier_rank(self, sku_id, supplier_id):
        """Deterministic supplier ranking key for a sku."""
        lead_time = self._supplier_lead_times.get((supplier_id, sku_id))
        if lead_time is None:
            lead_time = 999999
        price = self._price_lists.get((sku_id, supplier_id, BASE_CURRENCY))
        if price is None:
            price = 999999999
        return (lead_time, price, supplier_id)

    def _replenishment_eligible_suppliers(self, sku):
        """Primary supplier plus every supplier holding a vendor pack."""
        sku_id = sku["sku_id"]
        eligible = [sku["supplier_id"]]
        for (pack_sku_id, pack_supplier_id) in self._vendor_packs:
            if pack_sku_id != sku_id:
                continue
            if pack_supplier_id not in eligible:
                eligible.append(pack_supplier_id)
        return eligible

    def _op_run_replenishment(self, req):
        as_of_date = self._resolve_as_of_date(req)
        dc_id = _req_str(req, "dc_id")
        self._require_dc(dc_id)

        created_spos = []
        skipped_count = 0

        sku_ids = sorted(
            sku_id
            for (policy_dc_id, sku_id) in self._replenishment_policies
            if policy_dc_id == dc_id
        )
        for sku_id in sku_ids:
            policy = self._replenishment_policies[(dc_id, sku_id)]
            # Discontinued and frozen skus are silently out of scope.
            if self._is_discontinued(sku_id):
                continue
            if self._is_frozen(dc_id, sku_id):
                continue

            # Idempotency: the deterministic SPO id of a (dc, sku, date) run
            # is fixed, so a replay of the same run skips the sku entirely.
            spo_id = "REPL-%s-%s-%s" % (dc_id, sku_id, as_of_date)
            if spo_id in self._supplier_pos:
                skipped_count += 1
                continue

            available = self._balance(dc_available(dc_id), sku_id)
            staged = self._balance(dc_outbound_staging(dc_id), sku_id)
            position_each = (
                available
                + self._replenishment_open_spo_remaining(dc_id, sku_id)
                + self._replenishment_inbound_transfer(dc_id, sku_id)
                + staged
                - self._replenishment_backordered(dc_id, sku_id)
            )

            if position_each >= policy["min_each"] + policy["safety_stock_each"]:
                continue

            needed = (
                policy["max_each"] + policy["safety_stock_each"]
            ) - position_each

            sku = self._require_sku(sku_id)
            eligible = self._replenishment_eligible_suppliers(sku)
            supplier_id = min(
                eligible,
                key=lambda sid: self._replenishment_supplier_rank(
                    sku_id, sid
                ),
            )
            units_per_case, _cases_per_pallet, _resolved = (
                self._resolve_supplier_pack(sku, supplier_id)
            )
            moq = self._supplier_moq.get((sku_id, supplier_id), 1)
            cases = (needed + units_per_case - 1) // units_per_case
            order_each = max(moq, cases * units_per_case)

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

    # ------------------------------------------------------------------ #
    # Part 24: query & read-model API
    # ------------------------------------------------------------------ #

    @staticmethod
    def _optional_str_field(req, key):
        """Resolve an optional string filter field; None when omitted."""
        if key not in req:
            return None
        value = req.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise ApiError("INVALID_REQUEST", "%s must be a string" % (key,))
        return value.strip()

    @staticmethod
    def _optional_seq_cursor(req, key="cursor"):
        """Resolve an optional sequence cursor.

        The cursor is the string form of the last returned 1-based sequence
        index; a non-numeric (or negative) cursor is rejected. Returns None
        when the cursor is omitted or None.
        """
        if key not in req:
            return None
        raw = req.get(key)
        if raw is None:
            return None
        if not isinstance(raw, str):
            raise ApiError(
                "INVALID_REQUEST",
                "%s must be a string sequence index" % (key,),
            )
        text = raw.strip()
        if UINT_PATTERN.match(text) is None:
            raise ApiError(
                "INVALID_REQUEST",
                "%s must be a non-negative sequence index" % (key,),
            )
        return int(text)

    # ---- query_pos ---------------------------------------------------- #

    def _op_query_pos(self, req):
        _parse_actor(req)
        store_id = self._optional_str_field(req, "store_id")
        dc_id = self._optional_str_field(req, "dc_id")
        status = self._optional_str_field(req, "status")

        sort_by = req.get("sort_by", QUERY_POS_DEFAULT_SORT_BY)
        if sort_by is None:
            sort_by = QUERY_POS_DEFAULT_SORT_BY
        if not isinstance(sort_by, str) or sort_by not in QUERY_POS_SORT_BY:
            raise ApiError(
                "INVALID_REQUEST",
                "sort_by must be one of po_id, total_cost",
            )

        limit = _optional_strict_int(req, "limit", QUERY_DEFAULT_LIMIT, 1)

        cursor_key = None
        if "cursor" in req and req.get("cursor") is not None:
            raw_cursor = req.get("cursor")
            if not isinstance(raw_cursor, str):
                raise ApiError("INVALID_REQUEST", "cursor must be a string")
            cursor = raw_cursor.strip()
            if not cursor:
                raise ApiError(
                    "INVALID_REQUEST", "cursor must be a non-empty string"
                )
            if sort_by == "po_id":
                cursor_key = cursor
            else:
                cost_part, sep, po_part = cursor.partition(":")
                if (
                    sep != ":"
                    or not po_part
                    or UINT_PATTERN.match(cost_part) is None
                ):
                    raise ApiError(
                        "INVALID_REQUEST",
                        "cursor must be '<total_cost>:<po_id>'",
                    )
                cursor_key = (int(cost_part), po_part)

        matched = []
        for po in self._pos.values():
            if store_id is not None and po.get("store_id") != store_id:
                continue
            if dc_id is not None and po.get("dc_id") != dc_id:
                continue
            if status is not None and po.get("status") != status:
                continue
            matched.append(po)
        total_matched = len(matched)

        if sort_by == "po_id":
            matched.sort(key=lambda po: po["po_id"])
            if cursor_key is not None:
                matched = [po for po in matched if po["po_id"] > cursor_key]
        else:
            matched.sort(key=lambda po: (po.get("total_cost", 0), po["po_id"]))
            if cursor_key is not None:
                matched = [
                    po
                    for po in matched
                    if (po.get("total_cost", 0), po["po_id"]) > cursor_key
                ]

        page = matched[:limit]
        next_cursor = None
        if len(matched) > limit and page:
            last = page[-1]
            if sort_by == "po_id":
                next_cursor = last["po_id"]
            else:
                next_cursor = "%d:%s" % (
                    last.get("total_cost", 0),
                    last["po_id"],
                )
        return {
            "items": [copy.deepcopy(po) for po in page],
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    # ---- query_movements ---------------------------------------------- #

    @staticmethod
    def _movement_query_view(seq, movement):
        """The exact 8-key public schema of a `query_movements` item."""
        return {
            "seq": seq,
            "movement_id": movement["movement_id"],
            "from_bucket": movement["from_bucket"],
            "to_bucket": movement["to_bucket"],
            "sku_id": movement["sku_id"],
            "quantity_each": movement["quantity_each"],
            "occurred_at": movement["occurred_at"],
            "op": movement["cause_ref"]["op"],
        }

    def _op_query_movements(self, req):
        _parse_actor(req)
        sku_id = self._optional_str_field(req, "sku_id")
        bucket = self._optional_str_field(req, "bucket")
        cause_op = self._optional_str_field(req, "cause_op")
        from_date = None
        if "from_date" in req and req.get("from_date") is not None:
            from_date = _parse_iso_date(req.get("from_date"), "from_date")
        to_date = None
        if "to_date" in req and req.get("to_date") is not None:
            to_date = _parse_iso_date(req.get("to_date"), "to_date")
        limit = _optional_strict_int(req, "limit", QUERY_DEFAULT_LIMIT, 1)
        after_seq = self._optional_seq_cursor(req, "cursor")

        dated = from_date is not None or to_date is not None
        matched = []
        for index, movement in enumerate(self._movements):
            if sku_id is not None and movement["sku_id"] != sku_id:
                continue
            if bucket is not None and (
                movement["from_bucket"] != bucket
                and movement["to_bucket"] != bucket
            ):
                continue
            if cause_op is not None and (
                movement["cause_ref"]["op"] != cause_op
            ):
                continue
            if dated:
                occurred_at = movement["occurred_at"]
                # Undated movements never match a date filter.
                if occurred_at is None:
                    continue
                if from_date is not None and occurred_at < from_date:
                    continue
                if to_date is not None and occurred_at > to_date:
                    continue
            matched.append((index + 1, movement))

        total_matched = len(matched)
        if after_seq is not None:
            remaining = [pair for pair in matched if pair[0] > after_seq]
        else:
            remaining = matched

        page = remaining[:limit]
        next_cursor = None
        if len(remaining) > limit and page:
            next_cursor = str(page[-1][0])
        return {
            "items": [
                self._movement_query_view(seq, movement)
                for seq, movement in page
            ],
            "next_cursor": next_cursor,
            "total_matched": total_matched,
        }

    # ---- inventory_summary -------------------------------------------- #

    @staticmethod
    def _dc_bucket_kind(bucket):
        """Return ``(dc_id, kind)`` for a ``DC:<dc_id>:<KIND>`` bucket."""
        if not isinstance(bucket, str) or not bucket.startswith("DC:"):
            return None
        prefix, sep, kind = bucket.rpartition(":")
        if sep != ":" or not prefix.startswith("DC:"):
            return None
        dc_id = prefix[3:]
        if not dc_id:
            return None
        return dc_id, kind

    def _summary_rollup(self, sku_id):
        """Aggregate every materialized balance once for `inventory_summary`."""
        dc_available = {}
        dc_reserved = {}
        dc_staged = {}
        dc_quarantine = {}
        sku_dc_available = {}
        sku_dc_reserved = {}
        sku_in_transit = {}
        sku_store_on_hand = {}

        for (bucket, key_sku), quantity_each in self._balances.items():
            if sku_id is not None and key_sku != sku_id:
                continue
            if quantity_each == 0:
                continue
            parsed = self._dc_bucket_kind(bucket)
            if parsed is not None:
                dc_id, kind = parsed
                if kind == "AVAILABLE":
                    dc_available[dc_id] = (
                        dc_available.get(dc_id, 0) + quantity_each
                    )
                    sku_dc_available[key_sku] = (
                        sku_dc_available.get(key_sku, 0) + quantity_each
                    )
                elif kind == "RESERVED":
                    dc_reserved[dc_id] = (
                        dc_reserved.get(dc_id, 0) + quantity_each
                    )
                    sku_dc_reserved[key_sku] = (
                        sku_dc_reserved.get(key_sku, 0) + quantity_each
                    )
                elif kind == "OUTBOUND_STAGING":
                    dc_staged[dc_id] = (
                        dc_staged.get(dc_id, 0) + quantity_each
                    )
                elif kind == "QUARANTINE":
                    dc_quarantine[dc_id] = (
                        dc_quarantine.get(dc_id, 0) + quantity_each
                    )
                continue
            if bucket == IN_TRANSIT:
                sku_in_transit[key_sku] = (
                    sku_in_transit.get(key_sku, 0) + quantity_each
                )
                continue
            if (
                isinstance(bucket, str)
                and bucket.startswith("STORE:")
                and bucket.endswith(":ON_HAND")
            ):
                sku_store_on_hand[key_sku] = (
                    sku_store_on_hand.get(key_sku, 0) + quantity_each
                )

        return {
            "dc_available": dc_available,
            "dc_reserved": dc_reserved,
            "dc_staged": dc_staged,
            "dc_quarantine": dc_quarantine,
            "sku_dc_available": sku_dc_available,
            "sku_dc_reserved": sku_dc_reserved,
            "sku_in_transit": sku_in_transit,
            "sku_store_on_hand": sku_store_on_hand,
        }

    def _summary_dc_groups(self, rollup):
        groups = []
        for dc_id in sorted(self._dcs):
            groups.append(
                {
                    "dc_id": dc_id,
                    "available_each": rollup["dc_available"].get(dc_id, 0),
                    "reserved_each": rollup["dc_reserved"].get(dc_id, 0),
                    "staged_each": rollup["dc_staged"].get(dc_id, 0),
                    "quarantine_each": rollup["dc_quarantine"].get(dc_id, 0),
                }
            )
        return groups

    def _summary_region_groups(self, rollup, sku_id):
        region_available = {}
        region_reserved = {}
        for dc_id, dc in self._dcs.items():
            region = dc.get("region")
            if region is None:
                continue
            region_available[region] = region_available.get(
                region, 0
            ) + rollup["dc_available"].get(dc_id, 0)
            region_reserved[region] = region_reserved.get(
                region, 0
            ) + rollup["dc_reserved"].get(dc_id, 0)

        region_inbound = {}
        region_outbound = {}
        for transfer in self._region_transfers.values():
            if transfer["status"] != TRANSFER_STATUS_IN_TRANSIT:
                continue
            if sku_id is not None and transfer["sku_id"] != sku_id:
                continue
            quantity_each = transfer["quantity_each"]
            from_region = self._dc_region(transfer["from_dc_id"])
            to_region = self._dc_region(transfer["to_dc_id"])
            if from_region is not None:
                region_available.setdefault(from_region, 0)
                region_reserved.setdefault(from_region, 0)
                region_outbound[from_region] = (
                    region_outbound.get(from_region, 0) + quantity_each
                )
            if to_region is not None:
                region_available.setdefault(to_region, 0)
                region_reserved.setdefault(to_region, 0)
                region_inbound[to_region] = (
                    region_inbound.get(to_region, 0) + quantity_each
                )

        groups = []
        for region in sorted(region_available):
            groups.append(
                {
                    "region": region,
                    "available_each": region_available[region],
                    "reserved_each": region_reserved.get(region, 0),
                    "in_transit_inbound_each": region_inbound.get(region, 0),
                    "in_transit_outbound_each": region_outbound.get(region, 0),
                }
            )
        return groups

    def _summary_sku_groups(self, rollup, sku_id):
        sku_ids = [sku_id] if sku_id is not None else sorted(self._skus)
        groups = []
        for key_sku in sku_ids:
            groups.append(
                {
                    "sku_id": key_sku,
                    "dc_available_each": rollup["sku_dc_available"].get(
                        key_sku, 0
                    ),
                    "dc_reserved_each": rollup["sku_dc_reserved"].get(
                        key_sku, 0
                    ),
                    "in_transit_each": rollup["sku_in_transit"].get(key_sku, 0),
                    "store_on_hand_each": rollup["sku_store_on_hand"].get(
                        key_sku, 0
                    ),
                }
            )
        return groups

    def _summary_lot_groups(self, sku_id):
        groups = []
        for lot_id in sorted(self._lots):
            lot = self._lots[lot_id]
            if sku_id is not None and lot["sku_id"] != sku_id:
                continue
            groups.append(
                {
                    "lot_id": lot["lot_id"],
                    "dc_id": lot["dc_id"],
                    "sku_id": lot["sku_id"],
                    "status": lot.get("status"),
                    "available_each": lot.get("available_each", 0),
                    "reserved_each": lot.get("reserved_each", 0),
                    "in_transit_each": lot.get("in_transit_each", 0),
                    "quarantined_each": lot.get("quarantined_each", 0),
                    "expired_each": lot.get("expired_each", 0),
                }
            )
        return groups

    def _op_inventory_summary(self, req):
        _parse_actor(req)
        group_by = req.get("group_by")
        if not isinstance(group_by, str) or group_by not in SUMMARY_GROUP_BY:
            raise ApiError(
                "INVALID_REQUEST",
                "group_by must be one of dc, region, sku, lot",
            )
        sku_id = None
        if "sku_id" in req and req.get("sku_id") is not None:
            sku_id = _req_str(req, "sku_id")
            self._require_sku(sku_id)

        rollup = self._summary_rollup(sku_id)
        if group_by == "dc":
            groups = self._summary_dc_groups(rollup)
        elif group_by == "region":
            groups = self._summary_region_groups(rollup, sku_id)
        elif group_by == "sku":
            groups = self._summary_sku_groups(rollup, sku_id)
        else:
            groups = self._summary_lot_groups(sku_id)
        return {"group_by": group_by, "groups": groups}

    # ---- get_system_stats --------------------------------------------- #

    def _op_get_system_stats(self, req):
        _parse_actor(req)
        return {
            "stores_count": len(self._stores),
            "dcs_count": len(self._dcs),
            "skus_count": len(self._skus),
            "pos_count": len(self._pos),
            "movements_count": len(self._movements),
            "outbox_count": len(self._outbox),
        }

    # ---- export_ledger_paged ------------------------------------------ #

    def _op_export_ledger_paged(self, req):
        _parse_actor(req)
        limit = _req_positive_int(req, "limit")
        after_seq = self._optional_seq_cursor(req, "cursor")

        total_movements = len(self._movements)
        start = after_seq if after_seq is not None else 0
        if start > total_movements:
            start = total_movements
        end = start + limit
        page = self._movements[start:end]
        next_cursor = None
        if end < total_movements and page:
            next_cursor = str(start + len(page))
        return {
            "movements": [
                self._movement_public_view(movement) for movement in page
            ],
            "next_cursor": next_cursor,
            "total_movements": total_movements,
        }

    # ------------------------------------------------------------------ #
    # Full state checkpoint & restore
    # ------------------------------------------------------------------ #

    # Attributes never captured by a checkpoint: the checkpoint registry
    # itself (so saved checkpoints survive every restore) and the transient
    # per-request context.
    _CHECKPOINT_EXCLUDED_ATTRS = (
        "_checkpoints",
        "_current_op",
        "_current_occurred_at",
    )

    def _snapshot_all_state(self):
        """Return an isolated deep snapshot of every observable attribute."""
        snapshot = {}
        for key, value in self.__dict__.items():
            if key in self._CHECKPOINT_EXCLUDED_ATTRS:
                continue
            snapshot[key] = copy.deepcopy(value)
        return snapshot

    def _op_create_checkpoint(self, req):
        checkpoint_id = _req_str(req, "checkpoint_id")
        if checkpoint_id in self._checkpoints:
            raise ApiError(
                "DUPLICATE_CHECKPOINT",
                "checkpoint_id already exists: %s" % (checkpoint_id,),
            )
        self._checkpoints[checkpoint_id] = self._snapshot_all_state()
        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": len(self._movements),
            "outbox_last_seq": self._last_seq,
        }

    def _op_restore_checkpoint(self, req):
        checkpoint_id = _req_str(req, "checkpoint_id")
        snapshot = self._checkpoints.get(checkpoint_id)
        if snapshot is None:
            raise ApiError(
                "CHECKPOINT_NOT_FOUND",
                "unknown checkpoint_id: %s" % (checkpoint_id,),
            )
        # A fresh deep copy on every restore keeps the saved checkpoint
        # intact, so it can be restored repeatedly with identical results.
        restored = copy.deepcopy(snapshot)
        for key in list(self.__dict__):
            if key in self._CHECKPOINT_EXCLUDED_ATTRS:
                continue
            del self.__dict__[key]
        for key, value in restored.items():
            self.__dict__[key] = value
        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": len(self._movements),
            "outbox_last_seq": self._last_seq,
        }

    # ------------------------------------------------------------------ #
    # Canonical state digest (read-only)
    # ------------------------------------------------------------------ #

    # Bucket prefixes that count as internal stock buckets of the digest.
    _DIGEST_BUCKET_PREFIXES = ("DC:", "IN_TRANSIT", "STORE:")

    def _op_get_state_digest(self, req):
        _parse_actor(req)

        balances = {}
        for (bucket, sku_id), quantity_each in self._balances.items():
            if not isinstance(bucket, str):
                continue
            if not bucket.startswith(self._DIGEST_BUCKET_PREFIXES):
                continue
            if quantity_each == 0:
                continue
            balances["%s|%s" % (bucket, sku_id)] = quantity_each

        credit_used = {}
        for (store_id, supplier_id), amount in self._credit_used.items():
            if amount == 0:
                continue
            credit_used["%s|%s" % (store_id, supplier_id)] = amount

        po_statuses = {}
        for po_id, po in self._pos.items():
            po_statuses[po_id] = po.get("status")

        return {
            "balances": {
                key: balances[key] for key in sorted(balances)
            },
            "credit_used": {
                key: credit_used[key] for key in sorted(credit_used)
            },
            "po_statuses": {
                key: po_statuses[key] for key in sorted(po_statuses)
            },
            "outbox_count": len(self._outbox),
            "movement_count": len(self._movements),
        }
