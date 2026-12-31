"""Shared helpers for the stage programs: where things are, how a result is written."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def workspace() -> Path:
    return Path(os.environ.get("AGENTTRIAL_WORKSPACE", "/workspace"))


def result_dir() -> Path:
    return Path(os.environ.get("AGENTTRIAL_RESULT_DIR", "/result"))


def system_setting(name: str, default: str = "") -> str:
    """A fact about the system under test: stage env first (an arm may override), then the suite's
    `settings/system.json`, then the default."""
    raw = os.environ.get(name, "").strip()
    if raw:
        return raw
    path = workspace() / "settings" / "system.json"
    if path.is_file():
        value = json.loads(path.read_text(encoding="utf-8")).get(name, "")
        if str(value).strip():
            return str(value).strip()
    return default


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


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
    out = result_dir()
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")


def write_feedback(folder: Path, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "feedback.md").write_text(text, encoding="utf-8")


def jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))
