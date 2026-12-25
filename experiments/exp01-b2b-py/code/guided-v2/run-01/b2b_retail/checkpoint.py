"""Full state checkpoint and restore across every stateful component.

A checkpoint captures an isolated deep copy of the state of every root a
system instance owns -- master data, ledger, inventory sub-ledgers, orders,
financials, planning and the business clock. Restoring one reinstalls a fresh
deep copy of that data into the live components.

The components themselves are never replaced, only mutated in place, so every
service keeps pointing at the same books. Two rules keep a restore clean:

* the attribute names in ``StateRoot.wiring`` hold references to collaborators
  (a bound observer, a lookup table of bound methods) rather than state. They
  are excluded from the snapshot and preserved as-is on restore, so a restored
  root is never wired to a copy of one of its collaborators;
* the saved snapshot is never installed by reference -- ``install`` deep copies
  it every time -- so one checkpoint can be restored any number of times and
  always produces the same state.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from .errors import DomainError
from .ledger import StockLedger
from .outbox import EventOutbox
from .validation import require_non_empty_str


@dataclass(frozen=True)
class CheckpointSummary:
    """The ledger and outbox positions a checkpoint (or its restore) leaves behind."""

    checkpoint_id: str
    movement_count: int
    outbox_last_seq: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "movement_count": self.movement_count,
            "outbox_last_seq": self.outbox_last_seq,
        }


def parse_checkpoint_id(request: dict[str, Any]) -> str:
    """Validate ``checkpoint_id``, which must be a non-empty string."""
    return require_non_empty_str(request, "checkpoint_id")


@dataclass(frozen=True)
class StateRoot:
    """One stateful component, plus the attribute names of it that are wiring.

    ``wiring`` names the attributes that hold references to collaborators
    instead of state, such as the ledger's available-debit observer. They are
    excluded from the snapshot and left untouched on restore.
    """

    component: Any
    wiring: frozenset[str] = frozenset()


class CapturedState:
    """A deep, isolated copy of the state of every root of one system instance.

    Only its owning :class:`StateSnapshotter` reads it, and only to deep copy it
    again, so a captured state stays intact across any number of restores.
    """

    def __init__(self, states: Sequence[dict[str, Any]]) -> None:
        self._states = tuple(states)

    def states(self) -> tuple[dict[str, Any], ...]:
        """Return one captured state mapping per root, in root order."""
        return self._states


class StateSnapshotter:
    """Captures and reinstalls the state of every registered stateful root."""

    def __init__(self, roots: Iterable[StateRoot]) -> None:
        self._roots: tuple[StateRoot, ...] = tuple(roots)

    def capture(self) -> CapturedState:
        """Return an isolated deep copy of every root's state."""
        return CapturedState(
            {
                key: copy.deepcopy(value)
                for key, value in vars(root.component).items()
                if key not in root.wiring
            }
            for root in self._roots
        )

    def install(self, captured: CapturedState) -> None:
        """Replace every root's live state with a fresh copy of ``captured``."""
        for root, state in zip(self._roots, captured.states()):
            live = vars(root.component)
            wiring = {key: live[key] for key in root.wiring if key in live}
            fresh = copy.deepcopy(state)
            live.clear()
            live.update(fresh)
            live.update(wiring)


class CheckpointService:
    """Creates and restores named full-state checkpoints of one system instance."""

    def __init__(
        self,
        *,
        state: StateSnapshotter,
        ledger: StockLedger,
        outbox: EventOutbox,
    ) -> None:
        self._state = state
        self._ledger = ledger
        self._outbox = outbox
        self._checkpoints: dict[str, CapturedState] = {}

    def create(self, checkpoint_id: str) -> CheckpointSummary:
        """Capture every root's state under ``checkpoint_id``."""
        if checkpoint_id in self._checkpoints:
            raise DomainError(
                "CONFLICT", f"Checkpoint '{checkpoint_id}' already exists."
            )
        self._checkpoints[checkpoint_id] = self._state.capture()
        return self._summary(checkpoint_id)

    def restore(self, checkpoint_id: str) -> CheckpointSummary:
        """Replace the live state with a fresh copy of the saved checkpoint."""
        captured = self._checkpoints.get(checkpoint_id)
        if captured is None:
            raise DomainError(
                "NOT_FOUND", f"Unknown checkpoint: '{checkpoint_id}'."
            )
        self._state.install(captured)
        return self._summary(checkpoint_id)

    def _summary(self, checkpoint_id: str) -> CheckpointSummary:
        """Report the live ledger and outbox positions after a checkpoint step."""
        return CheckpointSummary(
            checkpoint_id=checkpoint_id,
            movement_count=self._ledger.movement_count,
            outbox_last_seq=self._outbox.last_seq,
        )
