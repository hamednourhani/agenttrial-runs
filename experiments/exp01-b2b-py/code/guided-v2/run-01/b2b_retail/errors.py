"""Domain-level error type shared by all operations.

Every rejection carries one of the nine canonical error codes:

- ``VALIDATION`` -- malformed request, unknown op, missing/wrong-type field,
  non-strict int, invalid amount/enum/unit/date, order-multiple/MOQ/whole-case
  violation, wrong supplier pack, VMI cap exceeded, dc/sku/shipment mismatch,
  invalid batch.
- ``NOT_FOUND`` -- a referenced entity does not exist.
- ``CONFLICT`` -- a duplicate id for a new record.
- ``INSUFFICIENT_STOCK`` -- insufficient available stock or eligible FEFO lots.
- ``INSUFFICIENT_CREDIT`` -- store-supplier credit limit exceeded.
- ``FROZEN`` -- the ``(dc_id, sku_id)`` pair is frozen pending reconciliation.
- ``FORBIDDEN`` -- the actor permission matrix rejected the request.
- ``INVALID_STATE`` -- the entity exists but cannot perform the requested
  transition in its current status (including region mismatch on transfers).
- ``IDEMPOTENCY_CONFLICT`` -- a replay of ``event_id``/``idempotency_key`` that
  disagrees with the recorded event.
"""

from __future__ import annotations

#: The nine canonical error codes every rejection reports.
CANONICAL_ERROR_CODES: tuple[str, ...] = (
    "VALIDATION",
    "NOT_FOUND",
    "CONFLICT",
    "INSUFFICIENT_STOCK",
    "INSUFFICIENT_CREDIT",
    "FROZEN",
    "FORBIDDEN",
    "INVALID_STATE",
    "IDEMPOTENCY_CONFLICT",
)


class DomainError(Exception):
    """Raised when a request violates a business rule or field contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
