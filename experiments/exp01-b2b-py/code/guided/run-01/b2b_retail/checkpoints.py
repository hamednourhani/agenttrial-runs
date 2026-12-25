"""Full-state checkpoints: deep snapshots of every state-owning object.

Every book, registry, ledger, clock and state-carrying service of one system is
registered as a *state owner*. A checkpoint is one deep copy of every owner's
attribute dictionary, taken in a single `copy.deepcopy` pass so that aliasing
inside one owner (a back-reference to another owner, a shared sub-dict) is
preserved; restoring reinstates a fresh deep copy of exactly that snapshot into
the very same live owner objects, so every collaborator keeps pointing at the
owner it was wired to while the state it sees is the state that was captured.

Owners that point at each other (the ledger at its bin sub-ledger, a service at
the books it shares) cannot be copied as links: each reference to a registered
owner is replaced inside the snapshot by a frozen `_OwnerRef` token, and a
restore maps every token back to the live owner it stands for. Tokens are shared
between the places they occur, so their ids identify them, and a snapshot stays
immutable and re-restorable as many times as a caller likes. Checkpoints
themselves are meta-state: they survive a restore untouched.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Sequence

from b2b_retail.errors import duplicate_id, not_found
from b2b_retail.ledger import StockLedger
from b2b_retail.outbox import EventOutbox


@dataclass(frozen=True)
class _OwnerRef:
    """Placeholder for one registered state owner inside a saved snapshot."""

    index: int


@dataclass(frozen=True)
class _Snapshot:
    """One saved checkpoint: every owner's deep state plus the tokens it holds.

    `tokens` is in owner order, so `tokens[index]` stands for `owners[index]`.
    """

    states: tuple[dict[str, Any], ...]
    tokens: tuple[_OwnerRef, ...]


@dataclass(frozen=True)
class CheckpointSummary:
    """What a checkpoint operation reports: its id and the state it covers."""

    checkpoint_id: str
    movement_count: int
    outbox_last_seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "movement_count": self.movement_count,
            "outbox_last_seq": self.outbox_last_seq,
        }


class CheckpointStore:
    """Owns the saved snapshots and reinstates a system's state owners.

    It is the single owner of the checkpoint namespace (`capture` rejects a
    repeated id, `reinstate` an unknown one) and never snapshots itself, so the
    saved checkpoints outlive every restore.
    """

    def __init__(self, owners: Sequence[object]) -> None:
        self._owners: tuple[object, ...] = tuple(owners)
        self._snapshots: dict[str, _Snapshot] = {}

    def capture(self, checkpoint_id: str) -> None:
        """Save a deep, isolated copy of every owner's state under `checkpoint_id`."""
        if checkpoint_id in self._snapshots:
            raise duplicate_id("checkpoint", checkpoint_id)
        tokens = tuple(_OwnerRef(index) for index in range(len(self._owners)))
        memo: dict[int, Any] = {
            id(owner): token for owner, token in zip(self._owners, tokens)
        }
        states = copy.deepcopy(tuple(owner.__dict__ for owner in self._owners), memo)
        self._snapshots[checkpoint_id] = _Snapshot(states=states, tokens=tokens)

    def reinstate(self, checkpoint_id: str) -> None:
        """Replace every owner's live state with a fresh copy of the snapshot."""
        snapshot = self._snapshots.get(checkpoint_id)
        if snapshot is None:
            raise not_found("checkpoint", checkpoint_id)
        memo: dict[int, Any] = {
            id(token): owner
            for owner, token in zip(self._owners, snapshot.tokens)
        }
        states = copy.deepcopy(snapshot.states, memo)
        for owner, state in zip(self._owners, states):
            owner.__dict__.clear()
            owner.__dict__.update(state)


class CheckpointService:
    """Creates and restores full-state checkpoints over one system's state."""

    def __init__(
        self,
        *,
        store: CheckpointStore,
        ledger: StockLedger,
        outbox: EventOutbox,
    ) -> None:
        self._store = store
        self._ledger = ledger
        self._outbox = outbox

    def create(self, checkpoint_id: str) -> CheckpointSummary:
        """Snapshot the live state and report how much of it there is."""
        self._store.capture(checkpoint_id)
        return self._summary(checkpoint_id)

    def restore(self, checkpoint_id: str) -> CheckpointSummary:
        """Reinstate a saved snapshot and report the state now live."""
        self._store.reinstate(checkpoint_id)
        return self._summary(checkpoint_id)

    def _summary(self, checkpoint_id: str) -> CheckpointSummary:
        return CheckpointSummary(
            checkpoint_id=checkpoint_id,
            movement_count=self._ledger.movement_count(),
            outbox_last_seq=self._outbox.last_seq(),
        )
