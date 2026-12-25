"""Domain-level errors translated into response envelopes by the facade.

Every rejection a handler can raise carries one of the nine canonical codes
below, so a caller never has to know which business rule (or which module)
produced the failure, only what class of failure it was. This module is the
single source of truth for those codes: no other module spells one out.
"""

from __future__ import annotations

from typing import Sequence

# -- canonical codes -------------------------------------------------------
# Malformed request, unknown op, missing/wrong-type field, non-strict int,
# invalid amount/enum/unit/date, and every other input-level violation.
VALIDATION = "VALIDATION"
# A referenced entity does not exist (including a missing VMI config).
NOT_FOUND = "NOT_FOUND"
# A new record reuses the identifier of an existing one.
CONFLICT = "CONFLICT"
# Not enough available stock, or not enough eligible FEFO lots.
INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
# A `(store, supplier)` credit limit would be exceeded.
INSUFFICIENT_CREDIT = "INSUFFICIENT_CREDIT"
# The `(dc_id, sku_id)` location is frozen after un-reconciled drift.
FROZEN = "FROZEN"
# The actor permission matrix does not admit this actor.
FORBIDDEN = "FORBIDDEN"
# The entity exists but cannot make the requested transition as it stands.
INVALID_STATE = "INVALID_STATE"
# A replayed event reuses an `event_id` or `idempotency_key` inconsistently.
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

CANONICAL_CODES: frozenset[str] = frozenset(
    {
        VALIDATION,
        NOT_FOUND,
        CONFLICT,
        INSUFFICIENT_STOCK,
        INSUFFICIENT_CREDIT,
        FROZEN,
        FORBIDDEN,
        INVALID_STATE,
        IDEMPOTENCY_CONFLICT,
    }
)


class DomainError(Exception):
    """A validation or business-rule failure carrying a canonical short code."""

    def __init__(self, code: str, message: str) -> None:
        # The construction guard keeps `CANONICAL_CODES` closed: a rejection can
        # never leave the system carrying an ad-hoc code.
        if code not in CANONICAL_CODES:
            raise ValueError(f"'{code}' is not a canonical error code.")
        super().__init__(message)
        self.code = code
        self.message = message


def invalid_request(message: str) -> DomainError:
    """Build a VALIDATION error for malformed or out-of-range input."""
    return DomainError(VALIDATION, message)


def unauthorized(actor_type: str, actor_id: str, op: str) -> DomainError:
    """Build a FORBIDDEN error for an actor the op's policy does not admit."""
    return DomainError(
        FORBIDDEN,
        f"Actor {actor_type}:{actor_id} is not permitted to run {op}.",
    )


def not_found(entity_type: str, entity_id: str) -> DomainError:
    """Build a NOT_FOUND error for an unknown entity reference."""
    return DomainError(NOT_FOUND, f"Unknown {entity_type}: {entity_id}")


def duplicate_id(entity_type: str, entity_id: str) -> DomainError:
    """Build a CONFLICT error for a repeated entity identifier."""
    return DomainError(CONFLICT, f"{entity_type} '{entity_id}' is already registered.")


def insufficient_stock(
    bucket: str, sku_id: str, available: int, requested: int
) -> DomainError:
    """Build an INSUFFICIENT_STOCK error for an outbound movement that overdraws stock."""
    return DomainError(
        INSUFFICIENT_STOCK,
        f"Bucket {bucket} holds {available} of {sku_id}; requested {requested}.",
    )


def invalid_state(
    entity_type: str, entity_id: str, status: str, allowed: Sequence[str]
) -> DomainError:
    """Build an INVALID_STATE error for a record whose status forbids the transition."""
    return DomainError(
        INVALID_STATE,
        (
            f"{entity_type} '{entity_id}' is {status}; "
            f"allowed statuses: {', '.join(allowed)}."
        ),
    )


def fefo_allocated(po_id: str) -> DomainError:
    """Build an INVALID_STATE error for an amendment of a FEFO lot-allocated PO."""
    return DomainError(
        INVALID_STATE,
        f"Purchase order '{po_id}' is FEFO lot-allocated and cannot be amended.",
    )


def transfer_region_mismatch(message: str) -> DomainError:
    """Build an INVALID_STATE error for a DC pair whose regions forbid the transfer.

    A plain inter-DC transfer must stay inside one region and an inter-region
    transfer must cross one, so the pair itself cannot take the requested
    transition whatever its records look like.
    """
    return DomainError(INVALID_STATE, message)


def supplier_mismatch(
    sku_id: str, supplier_id: str, expected_supplier_id: str
) -> DomainError:
    """Build a VALIDATION error for a supplier that does not own the SKU."""
    return DomainError(
        VALIDATION,
        (
            f"Supplier {supplier_id} does not supply {sku_id}, "
            f"which belongs to supplier {expected_supplier_id}."
        ),
    )


def shipment_mismatch(
    po_id: str, shipment_id: str, expected_shipment_id: str | None
) -> DomainError:
    """Build a VALIDATION error for a shipment that does not match the PO's."""
    expected = expected_shipment_id or "none"
    return DomainError(
        VALIDATION,
        (
            f"Shipment {shipment_id} does not match the shipment {expected} "
            f"expected for PO {po_id}."
        ),
    )


def over_receipt(
    spo_id: str, ordered_each: int, received_each: int, requested_each: int
) -> DomainError:
    """Build an INVALID_STATE error for a receipt that would exceed the ordered quantity."""
    return DomainError(
        INVALID_STATE,
        (
            f"Supplier PO {spo_id} ordered {ordered_each} EACH and has {received_each} "
            f"received; receiving {requested_each} more would over-receive it."
        ),
    )


def over_receipt_line(
    po_id: str, sku_id: str, line_each: int, requested_each: int
) -> DomainError:
    """Build an INVALID_STATE error for a cross-dock exceeding a PO line's EACH."""
    return DomainError(
        INVALID_STATE,
        (
            f"Purchase order {po_id} has {line_each} EACH backordered for {sku_id}; "
            f"cross-docking {requested_each} more would over-receive it."
        ),
    )


def location_frozen(dc_id: str, sku_id: str) -> DomainError:
    """Build a FROZEN error for a SKU frozen at a DC pending reconcile."""
    return DomainError(
        FROZEN,
        (
            f"SKU {sku_id} is frozen at DC {dc_id} after ledger drift; "
            "run rebuild_projection before trading it again."
        ),
    )


def dc_affinity_required(store_id: str) -> DomainError:
    """Build a VALIDATION error for an omitted dc_id with no affinity list."""
    return DomainError(
        VALIDATION,
        f"Store '{store_id}' has no DC affinity configured; dc_id is required.",
    )


def no_eligible_dc(store_id: str, dc_priority: Sequence[str]) -> DomainError:
    """Build an INSUFFICIENT_STOCK error when no affinity DC can serve a PO in full."""
    return DomainError(
        INSUFFICIENT_STOCK,
        (
            f"No eligible DC for store {store_id}; "
            f"tried: {', '.join(dc_priority)}."
        ),
    )


def insufficient_unassigned_stock(
    dc_id: str, sku_id: str, available_each: int, requested_each: int
) -> DomainError:
    """Build an INSUFFICIENT_STOCK error for a put-away over the unassigned pool."""
    return DomainError(
        INSUFFICIENT_STOCK,
        (
            f"DC {dc_id} holds {available_each} unassigned {sku_id} EACH; "
            f"requested {requested_each}."
        ),
    )


def bin_capacity_exceeded(
    dc_id: str, bin_id: str, capacity_each: int, requested_each: int
) -> DomainError:
    """Build a VALIDATION error for a put-away that would overfill a bin."""
    return DomainError(
        VALIDATION,
        (
            f"Bin {bin_id} at DC {dc_id} holds {capacity_each} EACH in total; "
            f"{requested_each} would exceed it."
        ),
    )


def lot_location_mismatch(lot_id: str, dc_id: str, sku_id: str) -> DomainError:
    """Build a NOT_FOUND error for a lot that does not belong to a location."""
    return DomainError(
        NOT_FOUND,
        f"Lot {lot_id} is not held for {sku_id} at DC {dc_id}.",
    )


def insufficient_credit(
    store_id: str,
    supplier_id: str,
    credit_limit: int,
    credit_used: int,
    requested: int,
) -> DomainError:
    """Build an INSUFFICIENT_CREDIT error for one `(store, supplier)` bucket."""
    return DomainError(
        INSUFFICIENT_CREDIT,
        (
            f"Store {store_id} has credit limit {credit_limit} with supplier "
            f"{supplier_id} at {credit_used} used; requested {requested}."
        ),
    )


def vmi_config_not_found(
    supplier_id: str, store_id: str, sku_id: str
) -> DomainError:
    """Build a NOT_FOUND error for a missing `(supplier, store, sku)` VMI config."""
    return DomainError(
        NOT_FOUND,
        (
            f"No VMI config for supplier {supplier_id}, store {store_id}, "
            f"sku {sku_id}."
        ),
    )


def fx_rate_not_found(
    from_currency: str, to_currency: str, as_of_date: str | None
) -> DomainError:
    """Build a NOT_FOUND error for a currency pair with no effective rate."""
    when = "" if as_of_date is None else f" effective on or before {as_of_date}"
    return DomainError(
        NOT_FOUND,
        f"No FX rate from {from_currency} to {to_currency}{when}.",
    )


def missing_price(
    sku_id: str, supplier_id: str, currency: str
) -> DomainError:
    """Build a NOT_FOUND error for a `(sku, supplier, currency)` with no price."""
    return DomainError(
        NOT_FOUND,
        f"No price for SKU {sku_id} from supplier {supplier_id} in {currency}.",
    )


def vmi_cap_exceeded(
    store_id: str, sku_id: str, requested_each: int, max_replenish_each: int
) -> DomainError:
    """Build a VALIDATION error for a VMI replenishment over its cap."""
    return DomainError(
        VALIDATION,
        (
            f"VMI replenishment of {requested_each} EACH for {sku_id} at store "
            f"{store_id} exceeds the consumption-capped maximum of "
            f"{max_replenish_each} EACH."
        ),
    )


def idempotency_conflict(
    event_id: str, idempotency_key: str, reason: str
) -> DomainError:
    """Build an IDEMPOTENCY_CONFLICT error for a replayed event that disagrees.

    The replay carries an `event_id` or `idempotency_key` that was already
    accepted for a different event or a different payload, so honouring it would
    apply somebody else's effect a second time.
    """
    return DomainError(
        IDEMPOTENCY_CONFLICT,
        (
            f"Event '{event_id}' with idempotency key '{idempotency_key}' "
            f"conflicts with an earlier event: {reason}"
        ),
    )
