"""Shared helpers for the arena stages: where things are, how a result and a JSON file are written."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def workspace() -> Path:
    return Path(os.environ.get("AGENTTRIAL_WORKSPACE", "/workspace"))


def result_dir() -> Path:
    return Path(os.environ.get("AGENTTRIAL_RESULT_DIR", "/result"))


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def current_round() -> int:
    """The round of the match: how many times this stage has started in the task."""
    return int(os.environ["AGENTTRIAL_TRY"])


def round_name(number: int) -> str:
    return f"round_{number:02d}"


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_state(ws: Path) -> dict[str, Any] | None:
    """What the players may know (state/state.json), or None before the first round."""
    doc = read_json(ws / "state" / "state.json")
    return doc if isinstance(doc, dict) else None


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")


def write_result(
    status: str,
    summary: str,
    details: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
) -> None:
    doc: dict[str, Any] = {"status": status, "summary": summary[:1900]}
    if details:
        doc["details"] = details
    if usage:
        doc["usage"] = usage
    write_json(result_dir() / "result.json", doc)


def jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))
