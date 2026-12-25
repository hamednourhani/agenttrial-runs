"""Append-only double-entry stock ledger: immutable movements and derived balances."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, Sequence

from b2b_retail.errors import duplicate_id, insufficient_stock, not_found

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
EXTERNAL_ADJUSTMENT = "EXTERNAL_ADJUSTMENT"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"

RESERVATION_MOVEMENT_PREFIX = "RESERVATION"
RECEIPT_MOVEMENT_PREFIX = "RECEIPT"
LOT_RECEIPT_MOVEMENT_PREFIX = "LOT-RECEIPT"
LOT_RECALL_MOVEMENT_PREFIX = "LOT-RECALL"
DISPATCH_MOVEMENT_PREFIX = "DISPATCH"
STORE_RECEIPT_MOVEMENT_PREFIX = "STORE-RECEIPT"
TRANSFER_MOVEMENT_PREFIX = "TRANSFER"
EXPIRY_MOVEMENT_PREFIX = "EXPIRY"
RMA_MOVEMENT_PREFIX = "RMA"
CROSS_DOCK_MOVEMENT_PREFIX = "CROSS-DOCK"
CANCELLATION_MOVEMENT_PREFIX = "CANCELLATION"
AMENDMENT_MOVEMENT_PREFIX = "AMENDMENT"
RESERVATION_EXPIRY_MOVEMENT_PREFIX = "RESERVATION-EXPIRY"
ALLOCATION_RELEASE_MOVEMENT_PREFIX = "ALLOCATION-RELEASE"
ADJUSTMENT_MOVEMENT_PREFIX = "ADJUSTMENT"
REGION_TRANSFER_MOVEMENT_PREFIX = "REGION-TRANSFER"


DC_AVAILABLE_PREFIX = "DC:"
DC_AVAILABLE_SUFFIX = ":AVAILABLE"
IN_TRANSIT_BUCKET_PREFIX = IN_TRANSIT
STORE_BUCKET_PREFIX = "STORE:"
STORE_ON_HAND_SUFFIX = ":ON_HAND"

# The buckets that hold stock inside the network: every DC bucket (available,
# reserved, quarantine, dock, staging \u2014 all under the `DC:` namespace), stock in
# transit between sites and a store's on-hand stock. Every other bucket is an
# external counterparty (`EXTERNAL_*`, `VENDOR_CREDIT:*`), a consumed outbound
# (`OUTBOUND_CONSUMED`) or a loss (`LOSS:*`).
INTERNAL_BUCKET_PREFIXES: tuple[str, ...] = (
    DC_AVAILABLE_PREFIX,
    IN_TRANSIT_BUCKET_PREFIX,
    STORE_BUCKET_PREFIX,
)


def is_internal_bucket(bucket: str) -> bool:
    """Report whether a bucket holds stock inside the network.

    This is the one place the internal/external split of bucket names lives, so
    a summary that totals only network stock never re-states the prefixes.
    """
    return bucket.startswith(INTERNAL_BUCKET_PREFIXES)


def dc_available_bucket(dc_id: str) -> str:
    """Name the available-stock bucket owned by a distribution centre."""
    return f"{DC_AVAILABLE_PREFIX}{dc_id}{DC_AVAILABLE_SUFFIX}"


def available_dc_id(bucket: str) -> str | None:
    """Return the DC owning a `DC:<dc_id>:AVAILABLE` bucket, or `None`.

    This is the exact reverse of `dc_available_bucket` and the only place a
    bucket name is read back into its owner, so a deduction from a DC's
    available stock can be attributed to the DC that holds it.
    """
    if not bucket.startswith(DC_AVAILABLE_PREFIX):
        return None
    if not bucket.endswith(DC_AVAILABLE_SUFFIX):
        return None
    dc_id = bucket[len(DC_AVAILABLE_PREFIX) : -len(DC_AVAILABLE_SUFFIX)]
    return dc_id or None


class AvailableStockConsumer(Protocol):
    """A sub-ledger kept in step with every deduction from a DC's available stock.

    The ledger never knows what a consumer does with the quantity; it only
    reports that `quantity_each` of `sku_id` has just left
    `DC:<dc_id>:AVAILABLE`, whichever operation caused it.
    """

    def consume_available(
        self, dc_id: str, sku_id: str, quantity_each: int
    ) -> None:
        """Account for `quantity_each` leaving `dc_id`'s available stock."""
        ...


def dc_reserved_bucket(dc_id: str) -> str:
    """Name the reserved-stock bucket owned by a distribution centre."""
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id: str) -> str:
    """Name the quarantine bucket owned by a distribution centre."""
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id: str) -> str:
    """Name the inbound dock bucket a distribution centre receives cross-docks into."""
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id: str) -> str:
    """Name the outbound staging bucket a distribution centre dispatches from."""
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def region_transit_bucket(from_dc_id: str, to_dc_id: str) -> str:
    """Name the transit bucket holding one inter-region transfer's stock."""
    return f"IN_TRANSIT_REGION:{from_dc_id}:{to_dc_id}"


def store_on_hand_bucket(store_id: str) -> str:
    """Name the on-hand stock bucket owned by a store."""
    return f"{STORE_BUCKET_PREFIX}{store_id}{STORE_ON_HAND_SUFFIX}"


def vendor_credit_bucket(supplier_id: str) -> str:
    """Name the vendor-credit bucket owned by a supplier."""
    return f"VENDOR_CREDIT:{supplier_id}"


def _aggregate_lines(lines: Sequence[tuple[str, int]]) -> dict[str, int]:
    """Total the EACH per SKU across ledger lines, keeping first-seen order."""
    totals: dict[str, int] = {}
    for sku_id, quantity_each in lines:
        totals[sku_id] = totals.get(sku_id, 0) + quantity_each
    return totals


@dataclass(frozen=True)
class MovementCause:
    """The operation and primary entity a movement is attributed to."""

    op: str
    id: str

    def to_dict(self) -> dict[str, str]:
        return {"op": self.op, "id": self.id}


@dataclass(frozen=True)
class MovementMeta:
    """The business timestamp and causal reference recorded on one movement."""

    occurred_at: str | None
    cause: MovementCause


@dataclass(frozen=True)
class MovementStamp:
    """What one request stamps on every movement it causes: its op and date.

    The occurred_at is resolved once, at the request boundary, and the entity
    the movement belongs to is named at the ledger call site, which is the only
    place the primary identifier is known. `for_entity` joins the two halves and
    is the sole constructor of a `MovementMeta`.
    """

    op: str
    occurred_at: str | None

    def for_entity(self, entity_id: str) -> MovementMeta:
        """Attach the primary entity this request's movement is attributed to."""
        return MovementMeta(
            occurred_at=self.occurred_at,
            cause=MovementCause(op=self.op, id=entity_id),
        )


@dataclass(frozen=True)
class Movement:
    """One immutable ledger entry transferring `quantity_each` between two buckets.

    Besides the transfer itself, a movement records its business timestamp
    (`occurred_at`, `None` when neither the request nor the clock supplied one)
    and the operation/entity that caused it (`cause`). Neither is part of
    `to_dict`, so the exported ledger schema stays exactly the five transfer
    fields; `meta_dict`, `lineage_dict` and `query_dict` are the only shapes
    that reveal them.
    """

    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int
    occurred_at: str | None
    cause: MovementCause

    def to_dict(self) -> dict[str, Any]:
        return {
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
        }

    def meta_dict(self) -> dict[str, Any]:
        """Return the transfer fields plus its timestamp and causal reference."""
        return {
            **self.to_dict(),
            "occurred_at": self.occurred_at,
            "cause_ref": self.cause.to_dict(),
        }

    def lineage_dict(self) -> dict[str, Any]:
        """Return the movement as one link of a `trace_movement` chain."""
        return {
            "movement_id": self.movement_id,
            "op": self.cause.op,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "quantity_each": self.quantity_each,
            "occurred_at": self.occurred_at,
        }

    def query_dict(self, seq: int) -> dict[str, Any]:
        """Return the movement as one `query_movements` row under its `seq`.

        The ledger's append order is the only sequence there is, so the caller
        that walks the log supplies the 1-based `seq` the row is reported under.
        """
        return {
            "seq": seq,
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "occurred_at": self.occurred_at,
            "op": self.cause.op,
        }


@dataclass(frozen=True)
class LineageTrace:
    """Every movement of one entity up to and including the traced movement."""

    movement_id: str
    entity_id: str
    chain: tuple[Movement, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "movement_id": self.movement_id,
            "entity_id": self.entity_id,
            "chain": [movement.lineage_dict() for movement in self.chain],
        }


def _expand_metas(
    meta: MovementMeta | Sequence[MovementMeta], count: int
) -> tuple[MovementMeta, ...]:
    """Return one meta per appended movement: one meta applies to every leg.

    A movement group caused by a single entity passes its meta once; a group
    whose legs belong to different entities (an expiry quarantine writes each
    lot off under its own lot id) passes one meta per leg.
    """
    if isinstance(meta, MovementMeta):
        return (meta,) * count
    if len(meta) != count:
        raise ValueError(f"Expected {count} movement metas, received {len(meta)}.")
    return tuple(meta)


@dataclass(frozen=True)
class _DatedDelta:
    """One signed change to a `(bucket, sku_id)` balance, dated when known.

    The ledger keeps one list of these per `(bucket, sku_id)` so an as-of replay
    reads only the movements that ever touched the balance it is asked about.
    """

    occurred_at: str | None
    delta_each: int


def _occurred_by(occurred_at: str | None, as_of_date: str) -> bool:
    """Report whether a business timestamp falls on or before a date.

    A movement with no business timestamp belongs to no date, so an as-of query
    never counts it.
    """
    return occurred_at is not None and occurred_at <= as_of_date


class StockLedger:
    """Owns the movement log and the balances implied by it; one instance per system.

    An optional `available_consumer` sub-ledger is told about every deduction
    from a `DC:<dc_id>:AVAILABLE` bucket, so an allocation that has to follow
    that bucket's outflow (the bin sub-ledger) never needs a hook of its own.
    """

    def __init__(
        self, available_consumer: AvailableStockConsumer | None = None
    ) -> None:
        self._movements: list[Movement] = []
        # Indexes derived from the log; `_append` is their only writer, so they
        # can never disagree with the movements they describe.
        self._positions: dict[str, int] = {}
        self._by_cause: dict[str, list[int]] = {}
        self._bucket_sku_deltas: dict[tuple[str, str], list[_DatedDelta]] = {}
        self._balances: dict[tuple[str, str], int] = {}
        self._minted_seq: int = 0
        self._available_consumer = available_consumer

    # -- queries -----------------------------------------------------------
    def balance(self, bucket: str, sku_id: str) -> int:
        """Return the integral balance of `(bucket, sku_id)`; zero when untouched."""
        return self._balances.get((bucket, sku_id), 0)

    def bucket_total(self, bucket: str, sku_id: str | None = None) -> int:
        """Sum one bucket's balances across every SKU, or just `sku_id` when named.

        A named SKU is answered from the balance projection directly; an
        unfiltered total sums every SKU held in the bucket, so a roll-up never
        has to enumerate the SKUs a bucket happens to hold.
        """
        if sku_id is not None:
            return self.balance(bucket, sku_id)
        return sum(
            quantity
            for (name, _), quantity in self._balances.items()
            if name == bucket
        )

    def non_zero_balances(self) -> tuple[tuple[str, str, int], ...]:
        """Return every non-zero `(bucket, sku_id, quantity_each)` balance.

        Balances that have returned to zero are omitted, so a caller inspecting
        the whole projection never has to filter closed-out positions itself.
        """
        return tuple(
            (bucket, sku_id, quantity)
            for (bucket, sku_id), quantity in self._balances.items()
            if quantity != 0
        )

    def movements(self) -> list[dict[str, Any]]:
        """Return a copy of every movement, in append order."""
        return [movement.to_dict() for movement in self._movements]

    def movement_count(self) -> int:
        """Return how many movements the ledger holds; sequence 1 is index 0."""
        return len(self._movements)

    def page(self, start_index: int, limit: int) -> tuple[Movement, ...]:
        """Return at most `limit` movements from `start_index` (0-based), in order.

        Only the slice asked for is read off the log, so paging the ledger never
        copies the movements outside the page.
        """
        start = max(0, start_index)
        return tuple(self._movements[start : start + max(0, limit)])

    def entries(self) -> tuple[Movement, ...]:
        """Return every movement record in append order; index 0 is sequence 1."""
        return tuple(self._movements)

    def require(self, movement_id: str) -> Movement:
        """Return the movement recorded under `movement_id`, or fail."""
        return self._require_indexed(movement_id)[1]

    def lineage(self, movement_id: str) -> LineageTrace:
        """Return every movement of `movement_id`'s entity up to and including it.

        Movements are matched on their causal entity id, never on their op, and
        are reported in append order; anything appended after the traced
        movement is excluded, so a chain always ends at the movement asked for.
        """
        index, target = self._require_indexed(movement_id)
        return LineageTrace(
            movement_id=target.movement_id,
            entity_id=target.cause.id,
            chain=tuple(
                self._movements[position]
                for position in self._by_cause[target.cause.id]
                if position <= index
            ),
        )

    def replayed_balance(self, bucket: str, sku_id: str) -> int:
        """Replay the movement log and return the balance of `(bucket, sku_id)`.

        This is the authoritative total implied by the append-only ledger; it is
        independent of any direct adjustment of the materialized balance.
        """
        return self._replay(bucket, sku_id, up_to=None)

    def as_of_balance(self, bucket: str, sku_id: str, as_of_date: str) -> int:
        """Replay the balance of `(bucket, sku_id)` as it stood on `as_of_date`.

        Business time is the only clock here: a movement counts when it carries
        an `occurred_at` that is on or before `as_of_date`, so a backdated event
        recorded later is included in the earlier date, and a movement with no
        business timestamp is never counted.
        """
        return self._replay(bucket, sku_id, up_to=as_of_date)

    # -- movements ---------------------------------------------------------
    def record_stock_in(
        self,
        movement_id: str,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Append a movement from the external vendor into a DC's available stock."""
        return self._append(
            Movement(
                movement_id=movement_id,
                from_bucket=EXTERNAL_VENDOR,
                to_bucket=dc_available_bucket(dc_id),
                sku_id=sku_id,
                quantity_each=quantity_each,
                occurred_at=meta.occurred_at,
                cause=meta.cause,
            )
        )

    def record_stock_out(
        self,
        movement_id: str,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Append a movement out of a DC's available stock, keeping it non-negative."""
        from_bucket = dc_available_bucket(dc_id)
        self._require_available(from_bucket, sku_id, quantity_each)
        return self._append(
            Movement(
                movement_id=movement_id,
                from_bucket=from_bucket,
                to_bucket=OUTBOUND_CONSUMED,
                sku_id=sku_id,
                quantity_each=quantity_each,
                occurred_at=meta.occurred_at,
                cause=meta.cause,
            )
        )

    def record_receipt(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Credit a DC's available stock from the external vendor, minting the id.

        Goods receipts have no caller-supplied movement id, so the ledger mints one
        and stays the single owner of movement-id uniqueness.
        """
        return self._record_minted_stock_in(
            RECEIPT_MOVEMENT_PREFIX, dc_id, sku_id, quantity_each, meta=meta
        )

    def record_lot_receipt(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Credit a DC's available stock for one received lot, minting the id.

        Lot receipts carry the caller's `lot_id`, never a movement id, so the
        ledger mints one here for the same uniqueness reason as goods receipts.
        """
        return self._record_minted_stock_in(
            LOT_RECEIPT_MOVEMENT_PREFIX, dc_id, sku_id, quantity_each, meta=meta
        )

    def record_cross_dock(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> list[Movement]:
        """Move vendor stock dock-to-staging, never touching `DC:<dc>:AVAILABLE`.

        Two movements are appended in order: `EXTERNAL_VENDOR -> INBOUND_DOCK`,
        then `INBOUND_DOCK -> OUTBOUND_STAGING`. Both ids are minted here, so the
        ledger stays the only owner of movement-id uniqueness, exactly as it is
        for dock receipts.
        """
        movement_ids = self._mint_movement_ids(2, CROSS_DOCK_MOVEMENT_PREFIX)
        inbound_dock = dc_inbound_dock_bucket(dc_id)
        staging = dc_outbound_staging_bucket(dc_id)
        return [
            self._append(
                Movement(
                    movement_id=movement_ids[0],
                    from_bucket=EXTERNAL_VENDOR,
                    to_bucket=inbound_dock,
                    sku_id=sku_id,
                    quantity_each=quantity_each,
                    occurred_at=meta.occurred_at,
                    cause=meta.cause,
                )
            ),
            self._append(
                Movement(
                    movement_id=movement_ids[1],
                    from_bucket=inbound_dock,
                    to_bucket=staging,
                    sku_id=sku_id,
                    quantity_each=quantity_each,
                    occurred_at=meta.occurred_at,
                    cause=meta.cause,
                )
            ),
        ]

    def record_reservations(
        self,
        dc_id: str,
        lines: Sequence[tuple[str, int]],
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Atomically move `(sku_id, quantity_each)` pairs from AVAILABLE to RESERVED."""
        return self._record_transfer(
            dc_available_bucket(dc_id),
            dc_reserved_bucket(dc_id),
            lines,
            RESERVATION_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_reservations_by_line(
        self,
        dc_id: str,
        lines: Sequence[tuple[str, int]],
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Reserve each `(sku_id, quantity_each)` line as its own movement.

        Unlike `record_reservations`, lines are never aggregated, so per-grant
        reservations stay individually visible and stay in the caller's order.
        Availability is still checked on the aggregated totals before anything
        is appended.
        """
        return self._record_transfer_by_line(
            dc_available_bucket(dc_id),
            dc_reserved_bucket(dc_id),
            lines,
            RESERVATION_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_reservation_release(
        self,
        dc_id: str,
        lines: Sequence[tuple[str, int]],
        movement_prefix: str = CANCELLATION_MOVEMENT_PREFIX,
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Atomically move reserved stock back into a DC's available bucket."""
        return self._record_transfer(
            dc_reserved_bucket(dc_id),
            dc_available_bucket(dc_id),
            lines,
            movement_prefix,
            meta=meta,
        )

    def record_staging_release(
        self,
        dc_id: str,
        lines: Sequence[tuple[str, int]],
        movement_prefix: str = CANCELLATION_MOVEMENT_PREFIX,
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Atomically move outbound-staged stock back into a DC's available bucket."""
        return self._record_transfer(
            dc_outbound_staging_bucket(dc_id),
            dc_available_bucket(dc_id),
            lines,
            movement_prefix,
            meta=meta,
        )

    def record_allocation_release(
        self, dc_id: str, lines: Sequence[tuple[str, int]], *, meta: MovementMeta
    ) -> list[Movement]:
        """Release each store grant of a fair-share allocation, one movement each."""
        return self._record_transfer_by_line(
            dc_reserved_bucket(dc_id),
            dc_available_bucket(dc_id),
            lines,
            ALLOCATION_RELEASE_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_expiry_quarantine(
        self,
        dc_id: str,
        lines: Sequence[tuple[str, int]],
        *,
        meta: Sequence[MovementMeta],
    ) -> list[Movement]:
        """Move each expired lot's `(sku_id, quantity_each)` line into LOSS:EXPIRED.

        One movement per quarantined lot, never aggregated, so every lot's
        write-off stays individually visible; availability is still checked on
        the aggregated totals before anything is appended. Each line carries its
        own meta, because every lot write-off is attributed to its own lot.
        """
        return self._record_transfer_by_line(
            dc_available_bucket(dc_id),
            LOSS_EXPIRED,
            lines,
            EXPIRY_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_lot_available_quarantine(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Move a recalled lot's available EACH into its DC's QUARANTINE bucket."""
        return self._record_transfer(
            dc_available_bucket(dc_id),
            dc_quarantine_bucket(dc_id),
            [(sku_id, quantity_each)],
            LOT_RECALL_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_lot_reserved_quarantine(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Move a recalled lot's reserved EACH into its DC's QUARANTINE bucket."""
        return self._record_transfer(
            dc_reserved_bucket(dc_id),
            dc_quarantine_bucket(dc_id),
            [(sku_id, quantity_each)],
            LOT_RECALL_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_lot_store_quarantine(
        self,
        dc_id: str,
        store_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Move a recalled lot's store on-hand EACH into its DC's QUARANTINE bucket."""
        return self._record_transfer(
            store_on_hand_bucket(store_id),
            dc_quarantine_bucket(dc_id),
            [(sku_id, quantity_each)],
            LOT_RECALL_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_dispatch(
        self, dc_id: str, lines: Sequence[tuple[str, int]], *, meta: MovementMeta
    ) -> list[Movement]:
        """Atomically move a dispatched PO's reserved quantities into IN_TRANSIT."""
        return self._record_transfer(
            dc_reserved_bucket(dc_id),
            IN_TRANSIT,
            lines,
            DISPATCH_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_staged_dispatch(
        self, dc_id: str, lines: Sequence[tuple[str, int]], *, meta: MovementMeta
    ) -> list[Movement]:
        """Atomically move a staged PO's stock from outbound staging to IN_TRANSIT."""
        return self._record_transfer(
            dc_outbound_staging_bucket(dc_id),
            IN_TRANSIT,
            lines,
            DISPATCH_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_store_receipt(
        self, store_id: str, lines: Sequence[tuple[str, int]], *, meta: MovementMeta
    ) -> list[Movement]:
        """Atomically move a received PO's in-transit quantities to a store's on-hand.

        Coverage of `IN_TRANSIT` is checked before anything is appended, so the
        in-transit bucket can never go negative.
        """
        return self._record_transfer(
            IN_TRANSIT,
            store_on_hand_bucket(store_id),
            lines,
            STORE_RECEIPT_MOVEMENT_PREFIX,
            meta=meta,
        )

    def record_discrepancy_receipt(
        self,
        store_id: str,
        sku_id: str,
        good_each: int,
        loss_each: int,
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Split a discrepant store receipt out of `IN_TRANSIT` into good and loss.

        The good quantity lands on the store's ON_HAND bucket and the loss
        quantity in `LOSS:UNSELLABLE`, so every dispatched EACH stays accounted
        for; a leg is appended only when its quantity is positive. Coverage of
        `IN_TRANSIT` is checked against the combined quantity before anything is
        appended, so the in-transit bucket can never go negative.
        """
        legs: list[tuple[str, str, int]] = [
            (to_bucket, sku_id, quantity_each)
            for to_bucket, quantity_each in (
                (store_on_hand_bucket(store_id), good_each),
                (LOSS_UNSELLABLE, loss_each),
            )
            if quantity_each > 0
        ]
        self._require_coverage(
            IN_TRANSIT, _aggregate_lines([(sku, qty) for _, sku, qty in legs])
        )
        return self._append_leg_movements(
            IN_TRANSIT, legs, STORE_RECEIPT_MOVEMENT_PREFIX, meta=meta
        )

    def record_rma_transfer(
        self,
        store_id: str,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Move returned store stock into the destination DC's quarantine bucket."""
        return self._record_transfer(
            store_on_hand_bucket(store_id),
            dc_quarantine_bucket(dc_id),
            [(sku_id, quantity_each)],
            RMA_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_rma_restock(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Move quarantined RMA stock back into the DC's available bucket."""
        return self._record_transfer(
            dc_quarantine_bucket(dc_id),
            dc_available_bucket(dc_id),
            [(sku_id, quantity_each)],
            RMA_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_rma_vendor_return(
        self,
        dc_id: str,
        supplier_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Move quarantined RMA stock out to the owning vendor's credit bucket."""
        return self._record_transfer(
            dc_quarantine_bucket(dc_id),
            vendor_credit_bucket(supplier_id),
            [(sku_id, quantity_each)],
            RMA_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_region_transfer_dispatch(
        self,
        from_dc_id: str,
        to_dc_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Move one SKU out of a DC's AVAILABLE stock into inter-region transit.

        The transit bucket belongs to the `(from_dc, to_dc)` pair, so every
        inter-region shipment keeps its own in-transit stock.
        """
        return self._record_transfer(
            dc_available_bucket(from_dc_id),
            region_transit_bucket(from_dc_id, to_dc_id),
            [(sku_id, quantity_each)],
            REGION_TRANSFER_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_region_transfer_arrival(
        self,
        from_dc_id: str,
        to_dc_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Move one SKU out of inter-region transit into the destination's AVAILABLE."""
        return self._record_transfer(
            region_transit_bucket(from_dc_id, to_dc_id),
            dc_available_bucket(to_dc_id),
            [(sku_id, quantity_each)],
            REGION_TRANSFER_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_dc_transfer_dispatch(
        self, from_dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Move one SKU out of a DC's AVAILABLE stock into the inter-DC transit bucket."""
        return self._record_transfer(
            dc_available_bucket(from_dc_id),
            IN_TRANSIT_INTER_DC,
            [(sku_id, quantity_each)],
            TRANSFER_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_dc_transfer_arrival(
        self, to_dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Move one SKU out of the inter-DC transit bucket into a DC's AVAILABLE stock."""
        return self._record_transfer(
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(to_dc_id),
            [(sku_id, quantity_each)],
            TRANSFER_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_adjustment_gain(
        self, dc_id: str, sku_id: str, quantity_each: int, *, meta: MovementMeta
    ) -> Movement:
        """Credit a DC's available stock from the external adjustment bucket.

        `EXTERNAL_ADJUSTMENT` is an outside source, exactly like `EXTERNAL_VENDOR`,
        so it may go negative and no coverage check applies to it.
        """
        return self._append_sourced_legs(
            [
                (
                    EXTERNAL_ADJUSTMENT,
                    dc_available_bucket(dc_id),
                    sku_id,
                    quantity_each,
                )
            ],
            ADJUSTMENT_MOVEMENT_PREFIX,
            meta=meta,
        )[0]

    def record_adjustment_loss(
        self,
        dc_id: str,
        sku_id: str,
        available_each: int,
        reserved_each: int,
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Move a shortfall out of DC stock into the external adjustment bucket.

        One movement per positive leg (available stock first, then reserved), and
        every source balance is checked before anything is appended, so a
        shortfall a bucket cannot cover leaves the ledger untouched.
        """
        legs = [
            (from_bucket, EXTERNAL_ADJUSTMENT, sku_id, quantity_each)
            for from_bucket, quantity_each in (
                (dc_available_bucket(dc_id), available_each),
                (dc_reserved_bucket(dc_id), reserved_each),
            )
            if quantity_each > 0
        ]
        for from_bucket, _, _, quantity_each in legs:
            self._require_available(from_bucket, sku_id, quantity_each)
        return self._append_sourced_legs(legs, ADJUSTMENT_MOVEMENT_PREFIX, meta=meta)

    # -- materialized projections ------------------------------------------
    def inject_drift(self, bucket: str, sku_id: str, delta_each: int) -> int:
        """Adjust only the materialized balance, appending no ledger movement.

        Used to simulate divergence between the projection and the ledger; it
        returns the new materialized balance of `(bucket, sku_id)`.
        """
        self._adjust(bucket, sku_id, delta_each)
        return self.balance(bucket, sku_id)

    def rebuild_balance(self, bucket: str, sku_id: str) -> int:
        """Overwrite the materialized balance with the ledger-replayed total."""
        replayed = self.replayed_balance(bucket, sku_id)
        self._balances[(bucket, sku_id)] = replayed
        return replayed

    # -- internals ---------------------------------------------------------
    def _replay(self, bucket: str, sku_id: str, up_to: str | None) -> int:
        """Total `(bucket, sku_id)` from the movements indexed for that balance.

        `up_to` bounds the replay by business date: only changes carrying an
        `occurred_at` on or before that date count, so `None` replays the whole
        log while a date answers "what did the bucket hold that day?".
        """
        deltas = self._bucket_sku_deltas.get((bucket, sku_id), ())
        if up_to is None:
            return sum(entry.delta_each for entry in deltas)
        return sum(
            entry.delta_each
            for entry in deltas
            if _occurred_by(entry.occurred_at, up_to)
        )

    def _require_indexed(self, movement_id: str) -> tuple[int, Movement]:
        """Return the append position and record of `movement_id`, or fail."""
        index = self._positions.get(movement_id)
        if index is None:
            raise not_found("movement", movement_id)
        return index, self._movements[index]

    def _record_minted_stock_in(
        self,
        movement_prefix: str,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        *,
        meta: MovementMeta,
    ) -> Movement:
        """Credit a DC's available stock from the vendor under a minted movement id."""
        movement_id = self._mint_movement_ids(1, movement_prefix)[0]
        return self.record_stock_in(
            movement_id, dc_id, sku_id, quantity_each, meta=meta
        )

    def _record_transfer_by_line(
        self,
        from_bucket: str,
        to_bucket: str,
        lines: Sequence[tuple[str, int]],
        movement_prefix: str,
        *,
        meta: MovementMeta | Sequence[MovementMeta],
    ) -> list[Movement]:
        """Move each line as its own movement, in caller order, never aggregated.

        Coverage is checked on the aggregated totals first, so a shortfall on any
        line leaves the ledger untouched.
        """
        self._require_coverage(from_bucket, _aggregate_lines(lines))
        return self._append_transfer_movements(
            from_bucket, to_bucket, tuple(lines), movement_prefix, meta=meta
        )

    def _record_transfer(
        self,
        from_bucket: str,
        to_bucket: str,
        lines: Sequence[tuple[str, int]],
        movement_prefix: str,
        *,
        meta: MovementMeta,
    ) -> list[Movement]:
        """Atomically move aggregated `(sku_id, quantity_each)` pairs between buckets.

        Lines are totalled per SKU first (keeping first-seen order) and then handed
        to `_record_transfer_by_line`, which checks every balance before minting
        ids or appending, so a shortfall on any SKU leaves the ledger untouched.
        """
        return self._record_transfer_by_line(
            from_bucket,
            to_bucket,
            tuple(_aggregate_lines(lines).items()),
            movement_prefix,
            meta=meta,
        )

    def _require_coverage(self, bucket: str, totals: dict[str, int]) -> None:
        """Fail unless `bucket` covers every aggregated SKU total."""
        for sku_id, quantity_each in totals.items():
            self._require_available(bucket, sku_id, quantity_each)

    def _append_transfer_movements(
        self,
        from_bucket: str,
        to_bucket: str,
        lines: Sequence[tuple[str, int]],
        movement_prefix: str,
        *,
        meta: MovementMeta | Sequence[MovementMeta],
    ) -> list[Movement]:
        """Append one movement per line, in order, into the same `to_bucket`."""
        return self._append_leg_movements(
            from_bucket,
            [(to_bucket, sku_id, quantity_each) for sku_id, quantity_each in lines],
            movement_prefix,
            meta=meta,
        )

    def _append_leg_movements(
        self,
        from_bucket: str,
        legs: Sequence[tuple[str, str, int]],
        movement_prefix: str,
        *,
        meta: MovementMeta | Sequence[MovementMeta],
    ) -> list[Movement]:
        """Append one movement per `(to_bucket, sku_id, quantity_each)` leg, in order.

        Legs may land in different buckets, which is what a discrepant store
        receipt needs to keep its good and lost EACH separately visible.
        """
        return self._append_sourced_legs(
            [
                (from_bucket, to_bucket, sku_id, quantity_each)
                for to_bucket, sku_id, quantity_each in legs
            ],
            movement_prefix,
            meta=meta,
        )

    def _append_sourced_legs(
        self,
        legs: Sequence[tuple[str, str, str, int]],
        movement_prefix: str,
        *,
        meta: MovementMeta | Sequence[MovementMeta],
    ) -> list[Movement]:
        """Append one movement per `(from_bucket, to_bucket, sku_id, quantity_each)` leg.

        This is the single append loop for multi-leg movements: legs may leave
        different source buckets and land in different destination buckets, as a
        cycle count loss does when it draws from both available and reserved
        stock. Coverage is the caller's check, because a source may be an
        external bucket that is allowed to go negative. Every leg is stamped with
        the meta it was appended under, so a group of legs caused by one entity
        shares it while a per-entity group (lot write-offs) keeps them apart.
        """
        movement_ids = self._mint_movement_ids(len(legs), movement_prefix)
        metas = _expand_metas(meta, len(legs))
        movements: list[Movement] = []
        for movement_id, leg, leg_meta in zip(movement_ids, legs, metas):
            from_bucket, to_bucket, sku_id, quantity_each = leg
            movements.append(
                self._append(
                    Movement(
                        movement_id=movement_id,
                        from_bucket=from_bucket,
                        to_bucket=to_bucket,
                        sku_id=sku_id,
                        quantity_each=quantity_each,
                        occurred_at=leg_meta.occurred_at,
                        cause=leg_meta.cause,
                    )
                )
            )
        return movements

    def _require_available(self, bucket: str, sku_id: str, quantity_each: int) -> None:
        available = self.balance(bucket, sku_id)
        if available < quantity_each:
            raise insufficient_stock(bucket, sku_id, available, quantity_each)

    def _mint_movement_ids(self, count: int, prefix: str) -> list[str]:
        """Reserve `count` fresh movement ids that collide with no existing movement."""
        minted: list[str] = []
        while len(minted) < count:
            self._minted_seq += 1
            candidate = f"{prefix}-{self._minted_seq}"
            if candidate not in self._positions and candidate not in minted:
                minted.append(candidate)
        return minted

    def _append(self, movement: Movement) -> Movement:
        """Atomically validate, index and append the record, then apply its deltas."""
        if movement.movement_id in self._positions:
            raise duplicate_id("movement", movement.movement_id)
        position = len(self._movements)
        self._positions[movement.movement_id] = position
        self._by_cause.setdefault(movement.cause.id, []).append(position)
        self._movements.append(movement)
        self._note_bucket_delta(
            movement.from_bucket,
            movement.sku_id,
            movement.occurred_at,
            -movement.quantity_each,
        )
        self._note_bucket_delta(
            movement.to_bucket,
            movement.sku_id,
            movement.occurred_at,
            movement.quantity_each,
        )
        self._adjust(movement.from_bucket, movement.sku_id, -movement.quantity_each)
        self._adjust(movement.to_bucket, movement.sku_id, movement.quantity_each)
        self._note_available_departure(movement)
        return movement

    def _note_bucket_delta(
        self,
        bucket: str,
        sku_id: str,
        occurred_at: str | None,
        delta_each: int,
    ) -> None:
        """Index one dated change to a `(bucket, sku_id)` balance for as-of reads."""
        if delta_each == 0:
            return
        self._bucket_sku_deltas.setdefault((bucket, sku_id), []).append(
            _DatedDelta(occurred_at=occurred_at, delta_each=delta_each)
        )

    def _note_available_departure(self, movement: Movement) -> None:
        """Report a departure from a DC's available stock to the sub-ledger.

        Every deduction from `DC:<dc_id>:AVAILABLE` — a reservation, dispatch,
        transfer, write-off, adjustment loss or expiry — is appended here, so
        this single hook keeps a sub-ledger in step with it. Stock arriving in
        the bucket is never reported: it always lands in the unassigned pool.
        """
        if self._available_consumer is None:
            return
        dc_id = available_dc_id(movement.from_bucket)
        if dc_id is None:
            return
        self._available_consumer.consume_available(
            dc_id, movement.sku_id, movement.quantity_each
        )

    def _adjust(self, bucket: str, sku_id: str, delta_each: int) -> None:
        key = (bucket, sku_id)
        self._balances[key] = self._balances.get(key, 0) + delta_each
