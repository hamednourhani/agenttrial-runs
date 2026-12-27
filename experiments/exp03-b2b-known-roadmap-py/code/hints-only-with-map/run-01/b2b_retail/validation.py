"""Shared validation rules, enum vocabularies, and bucket naming helpers."""

import datetime
import re

from .errors import DomainError

# --- Units of measure -------------------------------------------------------
UNIT_EACH = "EACH"
UNIT_CASE = "CASE"
UNIT_PALLET = "PALLET"
VALID_UNITS = (UNIT_EACH, UNIT_CASE, UNIT_PALLET)

# --- Store tiers ------------------------------------------------------------
TIER_FLAGSHIP = "FLAGSHIP"
TIER_STANDARD = "STANDARD"
TIER_OUTLET = "OUTLET"
VALID_TIERS = (TIER_FLAGSHIP, TIER_STANDARD, TIER_OUTLET)

# --- Entity types -----------------------------------------------------------
ENTITY_SUPPLIER = "supplier"
ENTITY_DC = "dc"
ENTITY_STORE = "store"
ENTITY_SKU = "sku"
VALID_ENTITY_TYPES = (ENTITY_SUPPLIER, ENTITY_DC, ENTITY_STORE, ENTITY_SKU)

# --- Ledger buckets ---------------------------------------------------------
EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

# --- Store tier weights (priority fair-share rationing) ---------------------
TIER_WEIGHTS = {
    TIER_FLAGSHIP: 3,
    TIER_STANDARD: 2,
    TIER_OUTLET: 1,
}


def dc_available_bucket(dc_id):
    """Bucket holding unreserved, on-hand stock for a DC."""
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved_bucket(dc_id):
    """Bucket holding stock reserved for store replenishment POs."""
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id):
    """Bucket holding RMA stock quarantined at a DC pending disposition."""
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id):
    """Bucket holding cross-dock inbound stock sitting on the DC dock."""
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id):
    """Bucket holding cross-docked stock staged for outbound dispatch."""
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand_bucket(store_id):
    """Bucket holding delivered, on-hand stock at a store."""
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id):
    """Bucket tracking units returned to a vendor for credit."""
    return f"VENDOR_CREDIT:{supplier_id}"


# --- Strict integral values -------------------------------------------------
def is_strict_int(value):
    """True only for real ``int`` instances (rejects bool/float/str/None)."""
    return type(value) is int


# --- Strict ISO calendar dates ----------------------------------------------
_ISO_DATE_PATTERN = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def is_iso_date(value):
    """True only for real ``YYYY-MM-DD`` calendar dates (10-char ASCII digits)."""
    if not isinstance(value, str) or len(value) != 10:
        return False
    if not _ISO_DATE_PATTERN.match(value):
        return False
    year = int(value[0:4])
    month = int(value[5:7])
    day = int(value[8:10])
    try:
        datetime.date(year, month, day)
    except ValueError:
        return False
    return True


# --- Request field accessors ------------------------------------------------
def require_mapping(request):
    """Ensure the request is a plain dict."""
    if not isinstance(request, dict):
        raise DomainError("MALFORMED_REQUEST", "request must be a dict")
    return request


def _require_key(request, key):
    if key not in request:
        raise DomainError("MALFORMED_REQUEST", f"missing required field: {key}")


def get_nonempty_str(request, key):
    """Return a stripped, non-empty string field or raise."""
    _require_key(request, key)
    value = request[key]
    if not isinstance(value, str):
        raise DomainError("INVALID_ARGUMENT", f"{key} must be a string")
    stripped = value.strip()
    if not stripped:
        raise DomainError("INVALID_ARGUMENT", f"{key} must be a non-empty string")
    return stripped


def get_optional_nonempty_str(request, key):
    """Return a stripped non-empty string, or ``None`` when absent/``None``."""
    if key not in request or request[key] is None:
        return None
    return get_nonempty_str(request, key)


def get_optional_bool(request, key, default=False):
    """Return an optional strict ``bool`` field (never int/float/str/None)."""
    if key not in request:
        return default
    value = request[key]
    if type(value) is not bool:
        raise DomainError(
            "INVALID_ARGUMENT", f"{key} must be a boolean (bool, not int/float/str)"
        )
    return value


def get_strict_int(request, key):
    """Return a field that must be a strict ``int`` (never bool/float/str)."""
    _require_key(request, key)
    value = request[key]
    if not is_strict_int(value):
        raise DomainError(
            "INVALID_ARGUMENT", f"{key} must be an integer (int, not bool/float/str)"
        )
    return value


def get_positive_int(request, key):
    value = get_strict_int(request, key)
    if value <= 0:
        raise DomainError("INVALID_ARGUMENT", f"{key} must be > 0")
    return value


def get_non_negative_int(request, key):
    value = get_strict_int(request, key)
    if value < 0:
        raise DomainError("INVALID_ARGUMENT", f"{key} must be >= 0")
    return value


def get_optional_strict_int(request, key, default=None):
    """Return a strict ``int`` field, or *default* when absent/``None``.

    Only a missing key (or an explicit ``None``) falls back to *default*; any
    present value must still be a real ``int`` (never bool/float/str).
    """
    if key not in request or request[key] is None:
        return default
    return get_strict_int(request, key)


def get_enum_str(request, key, allowed):
    """Return a stripped string that must belong to ``allowed``."""
    value = get_nonempty_str(request, key)
    if value not in allowed:
        raise DomainError("INVALID_ARGUMENT", f"{key} must be one of {sorted(allowed)}")
    return value


def get_unit(request, key="unit"):
    """Return a validated UOM code."""
    value = get_nonempty_str(request, key)
    if value not in VALID_UNITS:
        raise DomainError("INVALID_UNIT", f"{key} must be one of {list(VALID_UNITS)}")
    return value


def get_iso_date(request, key):
    """Return a field that must be a strict ``YYYY-MM-DD`` calendar date."""
    _require_key(request, key)
    value = request[key]
    if not is_iso_date(value):
        raise DomainError(
            "INVALID_ARGUMENT",
            f"{key} must be a valid ISO calendar date in YYYY-MM-DD format",
        )
    return value


def get_optional_iso_date(request, key):
    """Return a strict ISO date, or ``None`` when the key is absent/``None``."""
    if key not in request or request[key] is None:
        return None
    return get_iso_date(request, key)
