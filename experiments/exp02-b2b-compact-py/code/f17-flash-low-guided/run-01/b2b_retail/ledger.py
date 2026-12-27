from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Sequence

from .clock import BusinessClock
from .contract import (
    ERROR_CONFLICT,
    ERROR_INSUFFICIENT_STOCK,
    ERROR_NOT_FOUND,
    DomainError,
)
from .validation import require_positive_int, require_text

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
EXTERNAL_ADJUSTMENT = "EXTERNAL_ADJUSTMENT"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

# Buckets that act as an unlimited source: moving out of them is always allowed.
EXTERNAL_SOURCE_BUCKETS: frozenset[str] = frozenset(
    {EXTERNAL_VENDOR, EXTERNAL_ADJUSTMENT}
)

# `cause_ref.op` for a movement recorded outside any request scope (never in practice).
SYSTEM_CAUSE_OP = "SYSTEM"


def dc_available_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:AVAILABLE"


def in_transit_region_bucket(from_dc_id: str, to_dc_id: str) -> str:
    """Inter-region transfer leg awaiting completion, keyed by its DC pair."""
    return f"IN_TRANSIT_REGION:{from_dc_id}:{to_dc_id}"


def dc_reserved_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id: str) -> str:
    """Cross-docking inbound dock: supplier goods land here before staging."""
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id: str) -> str:
    """Cross-docking outbound staging: cross-docked stock awaiting dispatch."""
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand_bucket(store_id: str) -> str:
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id: str) -> str:
    return f"VENDOR_CREDIT:{supplier_id}"


@dataclass(frozen=True)
class MovementRequest:
    """An append request; `cause_id` is the primary entity id of its operation."""

    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int
    cause_id: str


@dataclass(frozen=True)
class CauseRef:
    """The operation name and primary entity id that caused one movement."""

    op: str
    id: str

    def to_dict(self) -> dict[str, str]:
        return {"op": self.op, "id": self.id}


class MovementScope:
    """Ambient per-request context (`op` + optional `occurred_at`) stamping movements.

    One instance per system; `SystemFacade.handle` enters a scope for every request,
    so any movement recorded while that request runs inherits its operation name and
    business date.
    """

    def __init__(self, *, clock: BusinessClock) -> None:
        self._clock = clock
        self._op: str | None = None
        self._occurred_at: str | None = None

    @contextmanager
    def request(self, *, op: str, occurred_at: str | None) -> Iterator[None]:
        """Run inside `op`, using the request's `occurred_at` when it supplied one."""
        previous = (self._op, self._occurred_at)
        self._op, self._occurred_at = op, occurred_at
        try:
            yield
        finally:
            self._op, self._occurred_at = previous

    def occurred_at(self) -> str | None:
        """The request's explicit date, else the business clock date, else `None`."""
        if self._occurred_at is not None:
            return self._occurred_at
        return self._clock.now

    def cause_ref(self, cause_id: str) -> CauseRef:
        """The `(op, cause_id)` reference stamped onto a movement recorded now."""
        return CauseRef(op=self._op or SYSTEM_CAUSE_OP, id=cause_id)


@dataclass(frozen=True)
class Movement:
    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int
    occurred_at: str | None
    cause_ref: CauseRef

    def to_dict(self) -> dict[str, Any]:
        """The exact `export_ledger` movement schema (no audit metadata)."""
        return {
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
        }

    def meta_dict(self) -> dict[str, Any]:
        """The audit view: the legacy five keys plus `occurred_at` and `cause_ref`."""
        return {
            **self.to_dict(),
            "occurred_at": self.occurred_at,
            "cause_ref": self.cause_ref.to_dict(),
        }

    def occurred_on_or_before(self, as_of_date: str) -> bool:
        """Business-time predicate: undated movements never count as-of a date."""
        return self.occurred_at is not None and self.occurred_at <= as_of_date


class StockLedger:
    """Append-only double-entry stock ledger keyed by (bucket, sku_id)."""

    def __init__(self, *, clock: BusinessClock) -> None:
        self._movements: list[Movement] = []
        self._by_id: dict[str, Movement] = {}
        self._balances: dict[tuple[str, str], int] = {}
        self._scope = MovementScope(clock=clock)

    @property
    def scope(self) -> MovementScope:
        """The movement-stamping scope this ledger's caller enters per request."""
        return self._scope

    def balance(self, bucket: str, sku_id: str) -> int:
        return self._balances.get((bucket, sku_id), 0)

    def movements(self) -> tuple[Movement, ...]:
        return tuple(self._movements)

    def require_movement(self, movement_id: str) -> Movement:
        """Return movement `movement_id` (immutable, append-ordered)."""
        movement = self._by_id.get(movement_id)
        if movement is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Movement '{movement_id}' does not exist."
            )
        return movement

    def replayed_balance(
        self, bucket: str, sku_id: str, *, as_of_date: str | None = None
    ) -> int:
        """Balance of `(bucket, sku_id)` rebuilt from the append-only movements.

        With `as_of_date`, only movements dated on or before it are replayed
        (business time), so backdated late events count on earlier dates.
        """
        total = 0
        for movement in self._movements:
            if movement.sku_id != sku_id:
                continue
            if as_of_date is not None and not movement.occurred_on_or_before(as_of_date):
                continue
            if movement.to_bucket == bucket:
                total += movement.quantity_each
            if movement.from_bucket == bucket:
                total -= movement.quantity_each
        return total

    def adjust_materialized(self, bucket: str, sku_id: str, delta_each: int) -> int:
        """Shift only the materialized projection; appends no movement (drift simulation)."""
        key = (bucket, sku_id)
        updated = self._balances.get(key, 0) + delta_each
        self._balances[key] = updated
        return updated

    def restore_materialized(self, bucket: str, sku_id: str) -> int:
        """Overwrite one materialized balance with its replayed total; returns that total."""
        replayed = self.replayed_balance(bucket, sku_id)
        self._balances[(bucket, sku_id)] = replayed
        return replayed

    def record(self, request: MovementRequest) -> Movement:
        return self.record_many((request,))[0]

    def record_many(self, requests: Sequence[MovementRequest]) -> tuple[Movement, ...]:
        """Validate every request first, then apply them all or none of them."""
        pending: dict[str, Movement] = {}
        deltas: dict[tuple[str, str], int] = {}
        for request in requests:
            if request.movement_id in self._by_id or request.movement_id in pending:
                raise DomainError(
                    ERROR_CONFLICT,
                    f"Movement '{request.movement_id}' already exists.",
                )
            quantity = require_positive_int(request.quantity_each, "quantity_each")
            source_key = (request.from_bucket, request.sku_id)
            if request.from_bucket not in EXTERNAL_SOURCE_BUCKETS:
                available = self._balances.get(source_key, 0) + deltas.get(source_key, 0)
                if available < quantity:
                    raise DomainError(
                        ERROR_INSUFFICIENT_STOCK,
                        f"Bucket '{request.from_bucket}' holds {available} each of "
                        f"'{request.sku_id}', cannot move {quantity}.",
                    )
            deltas[source_key] = deltas.get(source_key, 0) - quantity
            target_key = (request.to_bucket, request.sku_id)
            deltas[target_key] = deltas.get(target_key, 0) + quantity
            pending[request.movement_id] = Movement(
                movement_id=request.movement_id,
                from_bucket=request.from_bucket,
                to_bucket=request.to_bucket,
                sku_id=request.sku_id,
                quantity_each=quantity,
                occurred_at=self._scope.occurred_at(),
                cause_ref=self._scope.cause_ref(
                    require_text(request.cause_id, "cause_id")
                ),
            )
        movements = tuple(pending.values())
        self._movements.extend(movements)
        self._by_id.update(pending)
        for key, delta in deltas.items():
            self._balances[key] = self._balances.get(key, 0) + delta
        return movements
