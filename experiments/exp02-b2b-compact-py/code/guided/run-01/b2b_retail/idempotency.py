"""Idempotency rule shared by the ingestion operations.

`IdempotencyRegistry` is the single owner of the "already seen" rule for
`ingest_wms_dispatch` and `ingest_store_receipt`. An ingested event is identified
by the `(event_id, idempotency_key)` pair it was first accepted under:

- neither key has been seen  -> a brand-new event the caller must process;
- the exact pair replays the same `po_id`/`shipment_id` payload -> the original
  success response is returned with no further effects;
- anything else (a different `po_id`/`shipment_id`, one known key paired with a
  brand-new partner key, or two keys belonging to different events) -> rejected
  as `IDEMPOTENCY_CONFLICT` before the caller can touch any state.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Mapping

from .contract import ERROR_IDEMPOTENCY_CONFLICT, DomainError


@dataclass(frozen=True)
class IdempotencyRecord:
    """One successfully ingested event, replayable under both of its keys."""

    event_id: str
    idempotency_key: str
    po_id: str
    shipment_id: str
    response: Mapping[str, Any]

    def matches(self, *, po_id: str, shipment_id: str) -> bool:
        """Whether a replay carries the exact payload this event was ingested with."""
        return (self.po_id, self.shipment_id) == (po_id, shipment_id)


class IdempotencyRegistry:
    """Remembers successful ingestion responses under `event_id` and `idempotency_key`."""

    def __init__(self) -> None:
        self._by_event_id: dict[str, IdempotencyRecord] = {}
        self._by_idempotency_key: dict[str, IdempotencyRecord] = {}

    def replay(
        self,
        *,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
    ) -> dict[str, Any] | None:
        """The original success payload for an exact replay; `None` for a new event.

        Raises `IDEMPOTENCY_CONFLICT` when either key is already known but the pair
        or the payload does not match the event that first claimed it.
        """
        record = self._resolve(event_id, idempotency_key)
        if record is None:
            return None
        if not record.matches(po_id=po_id, shipment_id=shipment_id):
            raise DomainError(
                ERROR_IDEMPOTENCY_CONFLICT,
                f"Event '{event_id}' with idempotency key '{idempotency_key}' was "
                f"already ingested for purchase order '{record.po_id}' and shipment "
                f"'{record.shipment_id}'.",
            )
        return dict(record.response)

    def remember(
        self,
        *,
        event_id: str,
        idempotency_key: str,
        po_id: str,
        shipment_id: str,
        response: Mapping[str, Any],
    ) -> None:
        """Cache one successful ingestion response under both of its keys."""
        record = IdempotencyRecord(
            event_id=event_id,
            idempotency_key=idempotency_key,
            po_id=po_id,
            shipment_id=shipment_id,
            response=dict(response),
        )
        self._by_event_id[event_id] = record
        self._by_idempotency_key[idempotency_key] = record

    def _resolve(self, event_id: str, idempotency_key: str) -> IdempotencyRecord | None:
        """The record both keys must agree on, `None` when neither key is known."""
        by_event_id = self._by_event_id.get(event_id)
        by_key = self._by_idempotency_key.get(idempotency_key)
        if by_event_id is None and by_key is None:
            return None
        if by_event_id is None or by_event_id is not by_key:
            raise DomainError(
                ERROR_IDEMPOTENCY_CONFLICT,
                f"Event '{event_id}' and idempotency key '{idempotency_key}' do not "
                f"identify the same ingestion event.",
            )
        return by_event_id

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every ingested event (both key indexes derive from it)."""
        return copy.deepcopy({"records": list(self._by_event_id.values())})

    def restore_state(self, snapshot: Any) -> None:
        """Rebuild both key indexes from fresh copies, keeping their shared identity."""
        records = copy.deepcopy(snapshot["records"])
        self._by_event_id = {record.event_id: record for record in records}
        self._by_idempotency_key = {
            record.idempotency_key: record for record in records
        }
