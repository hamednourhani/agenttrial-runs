"""Shared domain constants and bucket naming rules."""

TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
UNITS = ("EACH", "CASE", "PALLET")

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"

TRANSFER_STATUS_IN_TRANSIT = "IN_TRANSIT"
TRANSFER_STATUS_COMPLETED = "COMPLETED"

TIER_WEIGHTS = {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"

# A split root tracks child POs and carries one of these aggregate statuses.
SPLIT_ROOT_STATUSES = (PO_STATUS_SPLIT, PO_STATUS_PARTIALLY_CANCELLED)
# Leaf PO statuses that may still be cancelled or auto-expired.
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

RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

SUPPLIER_PO_CREATED = "CREATED"
SUPPLIER_PO_ACKNOWLEDGED = "ACKNOWLEDGED"
SUPPLIER_PO_PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
SUPPLIER_PO_RECEIVED = "RECEIVED"


def dc_available_bucket(dc_id):
    """Bucket holding unreserved stock available for reservation."""
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved_bucket(dc_id):
    """Bucket holding stock reserved for submitted store POs."""
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id):
    """Bucket holding RMA stock quarantined at a distribution center."""
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id):
    """Bucket holding inbound supplier stock sitting on the DC dock."""
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id):
    """Bucket holding cross-docked stock staged for outbound dispatch."""
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand_bucket(store_id):
    """Bucket holding received, sellable store stock."""
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id):
    """Bucket tracking units returned to a supplier for credit."""
    return f"VENDOR_CREDIT:{supplier_id}"
