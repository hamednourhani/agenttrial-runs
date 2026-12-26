"""Karvian Postal Convention question answering system."""

__all__ = ["create_system"]

# Facts about the Karvian Postal Convention.  Each answer is exactly one
# lowercase word (letters only).
_ANSWERS = {
    "q1": "standard",
    "q2": "heavy",
    "q3": "delta",
    "q4": "increments",
    "q5": "deadletter",
    "q6": "january",
}


def _ok(data):
    return {"ok": True, "data": data}


def _error(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


class _System:
    """A fresh, isolated question-answering system."""

    def __init__(self):
        # Instance-local copy so instances never share mutable state.
        self._answers = dict(_ANSWERS)

    def handle(self, request):
        if not isinstance(request, dict):
            return _error("INVALID_REQUEST", "request must be a dict")

        op = request.get("op")
        if not isinstance(op, str):
            return _error("UNKNOWN_OP", "missing or invalid op")
        if op != "ask":
            return _error("UNKNOWN_OP", "unknown op: {!r}".format(op))

        question = request.get("question")
        if not isinstance(question, str):
            return _error("UNKNOWN_QUESTION", "missing or invalid question id")

        answer = self._answers.get(question)
        if answer is None:
            return _error(
                "UNKNOWN_QUESTION",
                "unknown question: {!r}".format(question),
            )

        return _ok({"answer": answer})


def create_system():
    """Return a fresh object supporting ``handle(request) -> dict``."""
    return _System()
