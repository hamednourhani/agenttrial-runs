"""Shared domain constants and bucket naming helpers."""


UNITS = ("EACH", "CASE", "PALLET")
TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
ENTITY_TYPES = ("supplier", "dc", "store", "sku")

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

#: Supplier PO statuses that still represent inbound (not yet received) stock.
OPEN_SUPPLIER_PO_STATUSES = ("CREATED", "ACKNOWLEDGED", "PARTIALLY_RECEIVED")

#: Allowed RMA dispositions after a store return lands in DC quarantine.
RMA_DISPOSITIONS = ("RESTOCK", "RETURN_TO_VENDOR")

TIER_WEIGHTS = {
    "FLAGSHIP": 3,
    "STANDARD": 2,
    "OUTLET": 1,
}


def dc_available_bucket(dc_id):
    return "DC:{}:AVAILABLE".format(dc_id)


def dc_reserved_bucket(dc_id):
    return "DC:{}:RESERVED".format(dc_id)


def dc_quarantine_bucket(dc_id):
    return "DC:{}:QUARANTINE".format(dc_id)


def dc_inbound_dock_bucket(dc_id):
    """Cross-dock inbound dock: stock that never touches ``AVAILABLE``."""
    return "DC:{}:INBOUND_DOCK".format(dc_id)


def dc_outbound_staging_bucket(dc_id):
    """Cross-dock outbound staging: staged store PO stock awaiting dispatch."""
    return "DC:{}:OUTBOUND_STAGING".format(dc_id)


def store_on_hand_bucket(store_id):
    return "STORE:{}:ON_HAND".format(store_id)


def vendor_credit_bucket(supplier_id):
    return "VENDOR_CREDIT:{}".format(supplier_id)
