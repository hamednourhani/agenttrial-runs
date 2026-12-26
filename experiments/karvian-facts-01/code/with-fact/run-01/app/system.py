"""Question answering system for the Karvian Postal Convention (2019).

Reference facts (authoritative):

- The standard envelope size is called a **tessel**.
- Parcels over 20 kg must carry the label **umber**.
- Letters addressed to zone D are carried on the **lanthe** route.
- Weights are rounded up in steps called a **quart** (250 g each).
- Misaddressed mail is forwarded to the **orrery** office.
- The yearly review of the convention is held in the month of **sorrel**.

Every answer is exactly one lowercase word (letters only).
"""

from __future__ import annotations

from typing import Any, Dict

# Canonical answers keyed by question id. Treated as immutable reference data;
# each system instance takes its own copy so instances stay fully isolated.
_REFERENCE_ANSWERS: Dict[str, str] = {
    "q1": "tessel",
    "q2": "umber",
    "q3": "lanthe",
    "q4": "quart",
    "q5": "orrery",
    "q6": "sorrel",
}


def _success(data: Dict[str, Any]) -> Dict[str, Any]:
    """Build a success envelope."""
    return {"ok": True, "data": data}


def _failure(code: str, message: str) -> Dict[str, Any]:
    """Build a failure envelope."""
    return {"ok": False, "error": {"code": code, "message": message}}


class PostalSystem:
    """Isolated handler exposing ``handle(request) -> response``."""

    def __init__(self) -> None:
        # Per-instance copy: no state is shared between instances or stored in
        # module globals, so one instance can never affect another.
        self._answers: Dict[str, str] = dict(_REFERENCE_ANSWERS)

    # -- public API ---------------------------------------------------------

    def handle(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Dispatch a request dict and return the response envelope."""
        if not isinstance(request, dict):
            return _failure("UNKNOWN_OP", "request must be a dict with an 'op' field")

        op = request.get("op")

        if op == "ask":
            return self._ask(request.get("question"))

        if isinstance(op, str) and op:
            return _failure("UNKNOWN_OP", f"unknown op: {op}")
        return _failure("UNKNOWN_OP", "missing or invalid 'op'")

    # -- operations ---------------------------------------------------------

    def _ask(self, question: Any) -> Dict[str, Any]:
        if not isinstance(question, str):
            return _failure(
                "UNKNOWN_QUESTION",
                "question must be a string question id",
            )

        answer = self._answers.get(question)
        if answer is None:
            return _failure("UNKNOWN_QUESTION", f"unknown question id: {question}")

        return _success({"answer": answer})


def create_system() -> PostalSystem:
    """Return a fresh, isolated system object with a ``handle`` method."""
    return PostalSystem()
