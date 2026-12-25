"""Deterministic seeded batch execution.

`submit_batch` applies a whole list of requests inside one call, in the
permutation a 31-bit LCG derives from the caller's seed. `execution_order` is
the single Fisher-Yates permutation rule, `BatchBook` owns the submitted batch
ids and `BatchService` replays each request through the system's own `handle`
boundary, so every inner request keeps its own actor check, atomicity and
domain rules; a failing inner request is recorded without rolling back the
requests that already succeeded.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from b2b_retail.errors import duplicate_id, invalid_request

# The op this module owns; a batch may never nest one, so execution cannot recurse.
BATCH_OP = "submit_batch"

Dispatch = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class BatchDraft:
    """A validated `submit_batch` request: its id, seed and inner requests.

    `requests` holds shallow copies of the caller's dicts, so later mutation of
    the submitted list cannot change what the batch is about to execute.
    """

    batch_id: str
    requests: tuple[dict[str, Any], ...]
    seed: int


@dataclass(frozen=True)
class BatchOutcome:
    """The deterministic result of running one batch, in execution order."""

    batch_id: str
    seed: int
    total: int
    succeeded: int
    failed: int
    execution_order: tuple[int, ...]
    results: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "seed": self.seed,
            "total": self.total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "execution_order": list(self.execution_order),
            "results": [dict(result) for result in self.results],
        }


def execution_order(count: int, seed: int) -> tuple[int, ...]:
    """Return the 0-based indices of `count` requests in seeded Fisher-Yates order.

    This is the one permutation rule: a 31-bit LCG seeded from the request seed
    drives a descending Fisher-Yates shuffle, so the same seed and request count
    always yield the same order.
    """
    order = list(range(count))
    state = seed & 0x7FFFFFFF
    for i in range(len(order) - 1, 0, -1):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        j = state % (i + 1)
        order[i], order[j] = order[j], order[i]
    return tuple(order)


def require_batch_requests(value: Any) -> tuple[dict[str, Any], ...]:
    """Require a non-empty list of plain-dict requests, none of them a batch."""
    if not isinstance(value, list):
        raise invalid_request("requests must be a list.")
    if not value:
        raise invalid_request("requests must contain at least one request.")
    requests: list[dict[str, Any]] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, dict):
            raise invalid_request(f"requests[{index}] must be a dict.")
        if entry.get("op") == BATCH_OP:
            raise invalid_request(
                f"requests[{index}] may not be a {BATCH_OP} request."
            )
        requests.append(dict(entry))
    return tuple(requests)


class BatchBook:
    """Owns the identifiers of every batch submitted so far."""

    def __init__(self) -> None:
        self._batch_ids: set[str] = set()

    def claim(self, batch_id: str) -> None:
        """Reserve `batch_id` for this batch, rejecting a repeated one."""
        if batch_id in self._batch_ids:
            raise duplicate_id("batch", batch_id)
        self._batch_ids.add(batch_id)


class BatchDispatcher:
    """Late-bound port onto the system's own `handle`.

    The batch runner replays inner requests through the very facade boundary the
    caller used, which only exists once the handlers (the batch handler
    included) have been wired, so the port is bound at the end of composition.
    """

    def __init__(self) -> None:
        self._handle: Dispatch | None = None

    def bind(self, handle: Dispatch) -> None:
        """Point the port at the system's `handle`."""
        self._handle = handle

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        if self._handle is None:
            raise RuntimeError("Batch dispatcher is not bound to a system.")
        return self._handle(request)


class BatchService:
    """Applies one batch's requests in seeded order through the system boundary."""

    def __init__(self, *, book: BatchBook, dispatch: Dispatch) -> None:
        self._book = book
        self._dispatch = dispatch

    def submit(self, draft: BatchDraft) -> BatchOutcome:
        """Claim the batch id, then run every request in `execution_order`.

        The whole batch is validated by the time `submit` is called, so the
        claim happens before any inner request runs and nothing is executed for
        a rejected batch. An inner failure is recorded as a failed result only:
        the requests that already succeeded stay applied.
        """
        self._book.claim(draft.batch_id)
        order = execution_order(len(draft.requests), draft.seed)
        results: list[dict[str, Any]] = []
        for index in order:
            response = self._dispatch(draft.requests[index])
            results.append(
                {
                    "index": index,
                    "ok": response.get("ok") is True,
                    "response": response,
                }
            )
        succeeded = sum(1 for result in results if result["ok"])
        return BatchOutcome(
            batch_id=draft.batch_id,
            seed=draft.seed,
            total=len(draft.requests),
            succeeded=succeeded,
            failed=len(results) - succeeded,
            execution_order=order,
            results=tuple(results),
        )
