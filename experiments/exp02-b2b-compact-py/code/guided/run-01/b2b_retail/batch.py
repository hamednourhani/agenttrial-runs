"""Deterministic seeded batch execution of inner requests.

`submit_batch` validates the whole batch before running anything, then replays
the inner requests one by one in a seed-permuted order through the system's own
`handle` semantics, so each inner request keeps its own actor check, atomicity,
credit, stock, and outbox behavior.
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Sequence

from .contract import (
    ERROR_CONFLICT,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .validation import require_int, require_list, require_mapping, require_text

# The inner-dispatch contract: `SystemFacade.handle` (envelope in, envelope out).
Dispatch = Callable[[Request], dict[str, Any]]

BATCH_OP = "submit_batch"


def seeded_execution_order(count: int, seed: int) -> list[int]:
    """Fisher-Yates permutation of `0..count-1` driven by a 31-bit LCG."""
    order = list(range(count))
    state = seed & 0x7FFFFFFF
    for i in range(len(order) - 1, 0, -1):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        j = state % (i + 1)
        order[i], order[j] = order[j], order[i]
    return order


def _contains_batch(value: Any) -> bool:
    """True when `value` is, or nests, a `submit_batch` request dict."""
    if type(value) is dict:
        if value.get("op") == BATCH_OP:
            return True
        return any(_contains_batch(item) for item in value.values())
    if type(value) is list:
        return any(_contains_batch(item) for item in value)
    return False


class BatchService:
    """Accepts each `batch_id` once and executes its requests in seeded order."""

    def __init__(self, *, dispatch: Dispatch) -> None:
        self._dispatch = dispatch
        self._submitted: set[str] = set()

    def submit(
        self,
        *,
        batch_id: str,
        requests: Sequence[dict[str, Any]],
        seed: int,
    ) -> dict[str, Any]:
        """Run `requests` in `seeded_execution_order`, recording every response."""
        if batch_id in self._submitted:
            raise DomainError(
                ERROR_CONFLICT, f"Batch '{batch_id}' has already been submitted."
            )
        for index, inner in enumerate(requests):
            if _contains_batch(inner):
                raise DomainError(
                    ERROR_VALIDATION,
                    f"'requests[{index}]' must not contain a nested '{BATCH_OP}' request.",
                )
        self._submitted.add(batch_id)
        order = seeded_execution_order(len(requests), seed)
        results: list[dict[str, Any]] = []
        succeeded = 0
        for index in order:
            response = self._dispatch(requests[index])
            ok = response.get("ok") is True
            if ok:
                succeeded += 1
            results.append({"index": index, "ok": ok, "response": response})
        total = len(requests)
        return {
            "batch_id": batch_id,
            "seed": seed,
            "total": total,
            "succeeded": succeeded,
            "failed": total - succeeded,
            "execution_order": order,
            "results": results,
        }

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every `batch_id` already submitted."""
        return copy.deepcopy({"submitted": self._submitted})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the submitted batch ids with a fresh copy of `snapshot`."""
        self._submitted = copy.deepcopy(snapshot["submitted"])


# --- operation handlers ---------------------------------------------------


def _parse_batch(request: Request) -> tuple[str, list[dict[str, Any]], int]:
    batch_id = require_text(request.get("batch_id"), "batch_id")
    raw_requests = require_list(request.get("requests"), "requests")
    if not raw_requests:
        raise DomainError(ERROR_VALIDATION, "'requests' must not be empty.")
    requests = [
        require_mapping(item, f"requests[{index}]")
        for index, item in enumerate(raw_requests)
    ]
    seed = require_int(request.get("seed"), "seed")
    return batch_id, requests, seed


def handle_submit_batch(service: BatchService, request: Request) -> dict[str, Any]:
    batch_id, requests, seed = _parse_batch(request)
    return service.submit(batch_id=batch_id, requests=requests, seed=seed)


def handlers(service: BatchService) -> dict[str, Handler]:
    return {
        BATCH_OP: lambda request: handle_submit_batch(service, request),
    }
