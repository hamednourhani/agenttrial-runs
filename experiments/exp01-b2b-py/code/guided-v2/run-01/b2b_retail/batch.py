"""Deterministic seeded batch execution of inner requests.

``submit_batch`` validates the whole batch before anything runs, so a rejected
batch leaves the system untouched, and claims its ``batch_id`` once. Each inner
request is then replayed through the system's own ``handle`` entry point in a
Fisher-Yates permutation derived from ``seed`` and a 31-bit LCG, so the order is
reproducible for every run. Inner requests keep their own actor checks and
per-request atomicity: a failing request records its ``{"ok": false, ...}``
envelope in ``results`` and never rolls back the requests that already ran.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .errors import DomainError
from .validation import require_non_empty_str, strict_int

#: The batch operation name; nesting it inside ``requests`` is rejected.
BATCH_OP = "submit_batch"

#: Signature of the system entry point every inner request is executed through.
Executor = Callable[[dict[str, Any]], dict[str, Any]]

_LCG_MULTIPLIER = 1103515245
_LCG_INCREMENT = 12345
_LCG_MASK = 0x7FFFFFFF


def execution_order(count: int, seed: int) -> list[int]:
    """Return the documented seeded Fisher-Yates order of ``count`` indices."""
    order = list(range(count))
    state = seed & _LCG_MASK
    for i in range(len(order) - 1, 0, -1):
        state = (state * _LCG_MULTIPLIER + _LCG_INCREMENT) & _LCG_MASK
        j = state % (i + 1)
        order[i], order[j] = order[j], order[i]
    return order


@dataclass(frozen=True)
class BatchRequest:
    """Validated ``submit_batch`` request: batch id, inner requests and seed."""

    batch_id: str
    requests: tuple[dict[str, Any], ...]
    seed: int


@dataclass(frozen=True)
class BatchItemResult:
    """One inner request's outcome: its original index and full envelope."""

    index: int
    response: dict[str, Any]

    @property
    def ok(self) -> bool:
        """Return whether the inner request succeeded."""
        return self.response.get("ok") is True

    def as_dict(self) -> dict[str, Any]:
        return {"index": self.index, "ok": self.ok, "response": self.response}


@dataclass(frozen=True)
class BatchResult:
    """Outcome of one accepted ``submit_batch``."""

    batch_id: str
    seed: int
    items: tuple[BatchItemResult, ...]

    @property
    def succeeded(self) -> int:
        """Return how many inner requests succeeded."""
        return sum(1 for item in self.items if item.ok)

    def as_dict(self) -> dict[str, Any]:
        succeeded = self.succeeded
        return {
            "batch_id": self.batch_id,
            "seed": self.seed,
            "total": len(self.items),
            "succeeded": succeeded,
            "failed": len(self.items) - succeeded,
            "execution_order": [item.index for item in self.items],
            "results": [item.as_dict() for item in self.items],
        }


def _parse_inner_requests(request: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """Return the validated inner requests, rejecting malformed or nested ones."""
    raw = request.get("requests")
    if type(raw) is not list or not raw:
        raise DomainError(
            "VALIDATION", "'requests' must be a non-empty list of request objects."
        )
    for item in raw:
        if type(item) is not dict:
            raise DomainError("VALIDATION", "Every item in 'requests' must be a dict.")
        if item.get("op") == BATCH_OP:
            raise DomainError(
                "VALIDATION", f"A batch may not contain '{BATCH_OP}' requests."
            )
    return tuple(raw)


def parse_batch_request(request: dict[str, Any]) -> BatchRequest:
    """Validate every field of a ``submit_batch`` request (batch-id reuse aside)."""
    return BatchRequest(
        batch_id=require_non_empty_str(request, "batch_id"),
        requests=_parse_inner_requests(request),
        seed=strict_int(request, "seed"),
    )


class SubmittedBatchBook:
    """Per-instance registry of the ``batch_id`` values already submitted."""

    def __init__(self) -> None:
        self._batch_ids: set[str] = set()

    def has(self, batch_id: str) -> bool:
        """Return whether ``batch_id`` was already submitted."""
        return batch_id in self._batch_ids

    def claim(self, batch_id: str) -> None:
        """Record ``batch_id``, rejecting a reuse with ``CONFLICT``."""
        if self.has(batch_id):
            raise DomainError("CONFLICT", f"Batch '{batch_id}' already exists.")
        self._batch_ids.add(batch_id)


class BatchService:
    """Executes a validated batch's inner requests in deterministic seeded order."""

    def __init__(self, *, book: SubmittedBatchBook, executor: Executor) -> None:
        self._book = book
        self._executor = executor

    def submit(self, batch: BatchRequest) -> BatchResult:
        """Claim the batch id, then run every inner request in permuted order."""
        self._book.claim(batch.batch_id)
        items = tuple(
            BatchItemResult(
                index=index, response=self._executor(batch.requests[index])
            )
            for index in execution_order(len(batch.requests), batch.seed)
        )
        return BatchResult(batch_id=batch.batch_id, seed=batch.seed, items=items)
