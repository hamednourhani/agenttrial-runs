"""Whole-system state checkpoints: isolated full snapshots and exact restores.

`CheckpointService` owns the set of stateful components of one system. A
component is any object exposing `snapshot_state()` (a deep-copied, plain view
of everything mutable it owns) and `restore_state(state)` (which replaces its
state with a fresh deep copy of that view). Creating a checkpoint deep-copies
every registered component's state; restoring re-applies a fresh copy of it.

The stored checkpoints are never part of any snapshot and never restored, so
they survive a restore intact and the same checkpoint can be restored any
number of times with identical results.
"""

from __future__ import annotations

from typing import Any, Mapping, Protocol

from .contract import ERROR_CONFLICT, ERROR_NOT_FOUND, DomainError, Handler, Request
from .ledger import StockLedger
from .outbox import EventOutbox
from .validation import require_text


class Snapshotable(Protocol):
    """A stateful component that can export and re-import its whole state."""

    def snapshot_state(self) -> Any:
        """A deep-copied, isolated view of every piece of mutable state."""
        ...

    def restore_state(self, snapshot: Any) -> None:
        """Replace the component's state with a fresh deep copy of `snapshot`."""
        ...


class CheckpointService:
    """Named full-state checkpoints over every stateful component of one system."""

    def __init__(self, *, ledger: StockLedger, outbox: EventOutbox) -> None:
        self._ledger = ledger
        self._outbox = outbox
        self._components: dict[str, Snapshotable] = {}
        self._checkpoints: dict[str, dict[str, Any]] = {}

    # --- composition ------------------------------------------------------

    def register(self, name: str, component: Snapshotable) -> None:
        """Add one stateful component to the captured state (once per name)."""
        if name in self._components:
            raise ValueError(f"State component '{name}' is already registered.")
        self._components[name] = component

    def register_all(self, components: Mapping[str, Snapshotable]) -> None:
        """Add every `name -> component` pair of one wiring group."""
        for name, component in components.items():
            self.register(name, component)

    # --- operations -------------------------------------------------------

    def create_checkpoint(self, *, checkpoint_id: str) -> dict[str, Any]:
        """Snapshot every component under `checkpoint_id`; ids are never reused."""
        if checkpoint_id in self._checkpoints:
            raise DomainError(
                ERROR_CONFLICT, f"Checkpoint '{checkpoint_id}' already exists."
            )
        self._checkpoints[checkpoint_id] = {
            name: component.snapshot_state()
            for name, component in self._components.items()
        }
        return self._summary(checkpoint_id)

    def restore_checkpoint(self, *, checkpoint_id: str) -> dict[str, Any]:
        """Replace the live state with a fresh deep copy of `checkpoint_id`."""
        snapshot = self._checkpoints.get(checkpoint_id)
        if snapshot is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Checkpoint '{checkpoint_id}' does not exist."
            )
        for name, component in self._components.items():
            component.restore_state(snapshot[name])
        return self._summary(checkpoint_id)

    def _summary(self, checkpoint_id: str) -> dict[str, Any]:
        """The live counters a caller uses to check a checkpoint round-trip."""
        return {
            "checkpoint_id": checkpoint_id,
            "movement_count": self._ledger.movement_count,
            "outbox_last_seq": self._outbox.last_seq,
        }


# --- operation handlers ---------------------------------------------------


def _create_checkpoint(service: CheckpointService, request: Request) -> dict[str, Any]:
    return service.create_checkpoint(
        checkpoint_id=require_text(request.get("checkpoint_id"), "checkpoint_id")
    )


def _restore_checkpoint(service: CheckpointService, request: Request) -> dict[str, Any]:
    return service.restore_checkpoint(
        checkpoint_id=require_text(request.get("checkpoint_id"), "checkpoint_id")
    )


def handlers(service: CheckpointService) -> dict[str, Handler]:
    return {
        "create_checkpoint": lambda request: _create_checkpoint(service, request),
        "restore_checkpoint": lambda request: _restore_checkpoint(service, request),
    }
