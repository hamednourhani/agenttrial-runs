"""Append-only double-entry stock ledger: bucket naming, movements, balances."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .errors import DomainError
from .models import CauseRef, Movement

EXTERNAL_VENDOR_BUCKET = "EXTERNAL_VENDOR"
EXTERNAL_ADJUSTMENT_BUCKET = "EXTERNAL_ADJUSTMENT"
OUTBOUND_CONSUMED_BUCKET = "OUTBOUND_CONSUMED"
IN_TRANSIT_BUCKET = "IN_TRANSIT"
IN_TRANSIT_INTER_DC_BUCKET = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED_BUCKET = "LOSS:EXPIRED"
LOSS_UNSELLABLE_BUCKET = "LOSS:UNSELLABLE"


def dc_available_bucket(dc_id: str) -> str:
    """Return the available-stock bucket key holding the stock of a DC."""
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved_bucket(dc_id: str) -> str:
    """Return the bucket key holding the stock a DC reserved for purchase orders."""
    return f"DC:{dc_id}:RESERVED"


def region_in_transit_bucket(from_dc_id: str, to_dc_id: str) -> str:
    """Return the bucket key holding stock travelling between two regional DCs."""
    return f"IN_TRANSIT_REGION:{from_dc_id}:{to_dc_id}"


def dc_quarantine_bucket(dc_id: str) -> str:
    """Return the bucket key holding the stock a DC quarantines for RMA review."""
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id: str) -> str:
    """Return the bucket key holding inbound dock stock awaiting cross-docking."""
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id: str) -> str:
    """Return the bucket key holding cross-docked stock staged for outbound dispatch."""
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand_bucket(store_id: str) -> str:
    """Return the bucket key holding the on-hand stock of a store."""
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id: str) -> str:
    """Return the bucket key holding units returned to a vendor as supplier credit."""
    return f"VENDOR_CREDIT:{supplier_id}"


def is_dc_available_bucket(bucket: str) -> bool:
    """Return True for internal DC stock buckets, whose balance may never go negative."""
    return bucket.startswith("DC:") and bucket.endswith(":AVAILABLE")


def dc_available_owner(bucket: str) -> str | None:
    """Return the DC id owning ``bucket`` when it is a DC available bucket."""
    if not is_dc_available_bucket(bucket):
        return None
    return bucket[len("DC:") : -len(":AVAILABLE")]


#: Observes the available stock an operation removes from a DC, as
#: ``(dc_id, sku_id, quantity_each)``.
AvailableDebitHook = Callable[[str, str, int], None]


def is_region_in_transit_bucket(bucket: str) -> bool:
    """Return True for a bucket holding stock between two regional DCs."""
    return bucket.startswith("IN_TRANSIT_REGION:")


#: Bucket-name prefixes of the internal holdings a state digest reports:
#: every DC bucket, every in-transit bucket and every store bucket.
INTERNAL_BUCKET_PREFIXES: tuple[str, ...] = ("DC:", "IN_TRANSIT", "STORE:")


def is_internal_bucket(bucket: str) -> bool:
    """Return True for an internal holding bucket (DC, in-transit or store stock)."""
    return bucket.startswith(INTERNAL_BUCKET_PREFIXES)


def is_non_negative_bucket(bucket: str) -> bool:
    """Return True for every internal bucket whose balance may never go negative.

    Available DC stock and goods travelling ``IN_TRANSIT`` (including between
    two regional DCs) are internal holdings: debiting more than their balance
    is always a bug, so the ledger rejects such a movement instead of recording
    a negative quantity.
    """
    return (
        is_dc_available_bucket(bucket)
        or bucket == IN_TRANSIT_BUCKET
        or is_region_in_transit_bucket(bucket)
    )


@dataclass(frozen=True)
class MovementDraft:
    """A not-yet-recorded movement, always denominated in EACH.

    ``occurred_at`` is the business date the movement is booked at (``None``
    when undated) and ``cause_ref`` the operation and primary entity recording
    it; both are carried over to the appended :class:`~b2b_retail.models.Movement`.
    """

    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int
    occurred_at: str | None
    cause_ref: CauseRef


@dataclass(frozen=True)
class SequencedMovement:
    """One recorded movement together with its 1-based ledger sequence number.

    ``seq`` is the movement's position in the append-only log (1 for the first
    movement ever recorded). It is the ordering and the keyset cursor of
    ``query_movements`` and ``export_ledger_paged``.
    """

    seq: int
    movement: Movement


#: The ``((bucket, sku_id), delta)`` balance effect of one movement on one key.
BalanceEffect = tuple[tuple[str, str], int]


def bucket_effects(
    from_bucket: str, to_bucket: str, sku_id: str, quantity_each: int
) -> tuple[BalanceEffect, ...]:
    """Return the ``((bucket, sku_id), delta)`` balance effects of one transfer.

    A transfer debits its source bucket and credits its destination bucket, so
    it touches the ``(bucket, sku_id)`` key of both; a transfer whose two
    buckets coincide leaves every balance unchanged and has no effect.
    """
    if from_bucket == to_bucket:
        return ()
    return (
        ((from_bucket, sku_id), -quantity_each),
        ((to_bucket, sku_id), quantity_each),
    )


def movement_effects(movement: Movement) -> tuple[BalanceEffect, ...]:
    """Return the ``((bucket, sku_id), delta)`` balance effects of one movement."""
    return bucket_effects(
        movement.from_bucket,
        movement.to_bucket,
        movement.sku_id,
        movement.quantity_each,
    )


def occurred_on_or_before(occurred_at: str | None, as_of_date: str) -> bool:
    """Return True when the business date ``occurred_at`` is on or before ``as_of_date``.

    An undated movement (``occurred_at`` is ``None``) belongs to no point in
    time, so it is never on or before any date.
    """
    return occurred_at is not None and occurred_at <= as_of_date


class StockLedger:
    """Owns the immutable movement log and the materialized per-(bucket, sku) balances.

    The movement log is the source of truth: :meth:`replayed_balance` derives a
    balance from it. The materialized balances are the fast index used by every
    operation; they are normally kept in sync by :meth:`record_all`, but can
    drift (see :meth:`adjust_materialized`) and be restored from the log
    (:meth:`rebuild_materialized`).

    Every read is answered from an index built as the log grows, never by
    scanning unrelated movements: the materialized balances answer
    :meth:`balance` in O(1), the ``(bucket, sku_id)`` delta index answers
    :meth:`balance_as_of` and :meth:`replayed_balance` over only that pair's
    own movements, the movement index answers :meth:`movement` in O(1), and
    :meth:`movements_after` slices at most one page out of the log.

    Every recorded movement that debits a ``DC:<dc>:AVAILABLE`` bucket is
    reported to the optional ``on_available_debit`` observer, so a sub-ledger
    carved out of available stock (see ``bins.BinBook``) stays in lockstep with
    the ledger without any operation having to remember to tell it. The
    observer runs only for a batch that passed validation, so a rejected batch
    leaves the sub-ledger untouched too.
    """

    def __init__(
        self, on_available_debit: AvailableDebitHook | None = None
    ) -> None:
        self._movements: list[Movement] = []
        self._movement_index: dict[str, Movement] = {}
        self._balances: dict[tuple[str, str], int] = {}
        self._bucket_deltas: dict[
            tuple[str, str], list[tuple[str | None, int]]
        ] = {}
        self._on_available_debit = on_available_debit

    # -- writes ---------------------------------------------------------

    def record(
        self,
        *,
        movement_id: str,
        from_bucket: str,
        to_bucket: str,
        sku_id: str,
        quantity_each: int,
        occurred_at: str | None,
        cause_ref: CauseRef,
    ) -> Movement:
        """Append one movement atomically; see :meth:`record_all`."""
        draft = MovementDraft(
            movement_id=movement_id,
            from_bucket=from_bucket,
            to_bucket=to_bucket,
            sku_id=sku_id,
            quantity_each=quantity_each,
            occurred_at=occurred_at,
            cause_ref=cause_ref,
        )
        return self.record_all((draft,))[0]

    def record_all(self, drafts: Sequence[MovementDraft]) -> list[Movement]:
        """Append several movements as one all-or-nothing batch.

        Rejects duplicate movement ids and any debit that would drive an internal
        bucket (DC availability or ``IN_TRANSIT``) below zero; a rejected batch
        leaves the ledger untouched.
        """
        self._validate_batch(drafts)
        return [self._append(draft) for draft in drafts]

    # -- reads ----------------------------------------------------------

    def balance(self, bucket: str, sku_id: str) -> int:
        """Return the materialized EACH balance of ``(bucket, sku_id)``; 0 when untouched."""
        return self._balance(bucket, sku_id)

    def bucket_total(self, bucket: str) -> int:
        """Return the summed EACH balance of ``bucket`` across every SKU it holds."""
        return sum(
            quantity
            for (held_bucket, _), quantity in self._balances.items()
            if held_bucket == bucket
        )

    def internal_balances(self) -> dict[str, int]:
        """Return every non-zero internal bucket balance as ``"<bucket>|<sku_id>"`` → EACH.

        Only the internal holdings (``DC:``, ``IN_TRANSIT`` and ``STORE:``
        buckets) are reported, zero balances are omitted and the keys are
        sorted, so the mapping is deterministic and directly comparable across
        instances, checkpoints and replays.
        """
        entries = sorted(
            (f"{bucket}|{sku_id}", quantity)
            for (bucket, sku_id), quantity in self._balances.items()
            if quantity != 0 and is_internal_bucket(bucket)
        )
        return {key: quantity for key, quantity in entries}

    def replayed_balance(self, bucket: str, sku_id: str) -> int:
        """Return the net EACH balance of ``(bucket, sku_id)`` replayed from the log."""
        return sum(
            delta for _, delta in self._bucket_deltas.get((bucket, sku_id), ())
        )

    def balance_as_of(self, bucket: str, sku_id: str, as_of_date: str) -> int:
        """Return the net EACH of ``(bucket, sku_id)`` as of the business date ``as_of_date``.

        Only movements dated on or before ``as_of_date`` count, so a backdated
        late event is included in the earlier dates it belongs to and an undated
        movement counts in no point-in-time balance. The ``(bucket, sku_id)``
        delta index means only this pair's own movements are inspected.
        """
        return sum(
            delta
            for occurred_at, delta in self._bucket_deltas.get((bucket, sku_id), ())
            if occurred_on_or_before(occurred_at, as_of_date)
        )

    @property
    def movement_count(self) -> int:
        """Return how many movements have been recorded so far."""
        return len(self._movements)

    def export_movements(self) -> list[dict[str, Any]]:
        """Return every movement, in append order, as fresh dicts."""
        return [movement.as_dict() for movement in self._movements]

    def movements_after(self, after_seq: int, limit: int) -> tuple[Movement, ...]:
        """Return at most ``limit`` movements strictly after the 1-based ``after_seq``.

        ``after_seq`` is the 1-based sequence of the last movement already read
        (``0`` for the first page) and therefore also the 0-based index the page
        starts at, so paging slices at most ``limit`` entries out of the log
        instead of copying all of it.
        """
        start = max(0, after_seq)
        return tuple(self._movements[start : start + limit])

    def sequenced_movements(self) -> tuple[SequencedMovement, ...]:
        """Return every movement with its 1-based sequence, in append order."""
        return tuple(
            SequencedMovement(seq=seq, movement=movement)
            for seq, movement in enumerate(self._movements, start=1)
        )

    def movement(self, movement_id: str) -> Movement:
        """Return the recorded movement ``movement_id``; reject an unknown id."""
        found = self._movement_index.get(movement_id)
        if found is None:
            raise DomainError(
                "NOT_FOUND", f"Unknown movement: '{movement_id}'."
            )
        return found

    def cause_chain(self, movement: Movement) -> tuple[Movement, ...]:
        """Return every movement sharing ``movement``'s cause, up to and including it.

        Movements are scanned in append order, so the prefix of the chain that
        existed when ``movement`` was recorded is exactly what is returned.
        """
        entity_id = movement.cause_ref.id
        chain: list[Movement] = []
        for candidate in self._movements:
            if candidate.cause_ref.id == entity_id:
                chain.append(candidate)
            if candidate.movement_id == movement.movement_id:
                break
        return tuple(chain)

    # -- materialized-only writes ---------------------------------------

    def adjust_materialized(self, bucket: str, sku_id: str, delta: int) -> int:
        """Shift a materialized balance only (no movement) and return the new value."""
        self._adjust(bucket, sku_id, delta)
        return self._balance(bucket, sku_id)

    def rebuild_materialized(self, bucket: str, sku_id: str) -> int:
        """Reset a materialized balance to its ledger-replayed total and return it."""
        replayed = self.replayed_balance(bucket, sku_id)
        self._balances[(bucket, sku_id)] = replayed
        return replayed

    # -- internals ------------------------------------------------------

    def _validate_batch(self, drafts: Sequence[MovementDraft]) -> None:
        """Raise before any mutation if one draft of the batch is invalid."""
        pending_ids: set[str] = set()
        pending_deltas: dict[tuple[str, str], int] = {}
        for draft in drafts:
            if (
                draft.movement_id in self._movement_index
                or draft.movement_id in pending_ids
            ):
                raise DomainError(
                    "CONFLICT",
                    f"Movement '{draft.movement_id}' already exists.",
                )
            pending_ids.add(draft.movement_id)
            if is_non_negative_bucket(draft.from_bucket):
                key = (draft.from_bucket, draft.sku_id)
                available = self._balance(draft.from_bucket, draft.sku_id) + (
                    pending_deltas.get(key, 0)
                )
                if available < draft.quantity_each:
                    raise DomainError(
                        "INSUFFICIENT_STOCK",
                        f"Bucket '{draft.from_bucket}' has insufficient stock "
                        f"of sku '{draft.sku_id}'.",
                    )
            for (bucket, sku_id), delta in bucket_effects(
                draft.from_bucket,
                draft.to_bucket,
                draft.sku_id,
                draft.quantity_each,
            ):
                self._stage(pending_deltas, (bucket, sku_id), delta)

    @staticmethod
    def _stage(
        deltas: dict[tuple[str, str], int], key: tuple[str, str], delta: int
    ) -> None:
        deltas[key] = deltas.get(key, 0) + delta

    def _append(self, draft: MovementDraft) -> Movement:
        movement = Movement(
            movement_id=draft.movement_id,
            from_bucket=draft.from_bucket,
            to_bucket=draft.to_bucket,
            sku_id=draft.sku_id,
            quantity_each=draft.quantity_each,
            occurred_at=draft.occurred_at,
            cause_ref=draft.cause_ref,
        )
        self._movements.append(movement)
        self._movement_index[movement.movement_id] = movement
        for (bucket, sku_id), delta in movement_effects(movement):
            self._adjust(bucket, sku_id, delta)
            self._index_delta(bucket, sku_id, movement.occurred_at, delta)
        self._report_available_debit(draft)
        return movement

    def _report_available_debit(self, draft: MovementDraft) -> None:
        """Report a debit of a DC available bucket to the observer, if any."""
        if self._on_available_debit is None:
            return
        dc_id = dc_available_owner(draft.from_bucket)
        if dc_id is None:
            return
        self._on_available_debit(dc_id, draft.sku_id, draft.quantity_each)

    def _balance(self, bucket: str, sku_id: str) -> int:
        return self._balances.get((bucket, sku_id), 0)

    def _adjust(self, bucket: str, sku_id: str, delta: int) -> None:
        key = (bucket, sku_id)
        self._balances[key] = self._balances.get(key, 0) + delta

    def _index_delta(
        self, bucket: str, sku_id: str, occurred_at: str | None, delta: int
    ) -> None:
        """Append one dated delta to the ``(bucket, sku_id)`` point-in-time index."""
        self._bucket_deltas.setdefault((bucket, sku_id), []).append(
            (occurred_at, delta)
        )
