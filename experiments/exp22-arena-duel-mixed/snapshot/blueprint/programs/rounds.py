"""Where each file of the match lives, and how the stages find the earlier rounds.

    shared/round_NN/seat_S.json     the question the seat S asked (text and options only)
    sealed/round_NN/seat_S.json     its key and why (read only by the asking stages, the referee, the audit)
    answers/round_NN/for_seat_S.json  the answer to the question of seat S, written by the other seat
    game/round_NN.json              the referee's record of the round (keys and points included)
    state/state.json                what the players may know: score, time, how the last round went
    audit/round_NN_seat_S.json      the judge's verdict on the key of seat S in that round
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from common import read_json, round_name


def shared_file(ws: Path, rnd: int, seat: int) -> Path:
    return ws / "shared" / round_name(rnd) / f"seat_{seat}.json"


def sealed_file(ws: Path, rnd: int, seat: int) -> Path:
    return ws / "sealed" / round_name(rnd) / f"seat_{seat}.json"


def answer_file(ws: Path, rnd: int, asker: int) -> Path:
    return ws / "answers" / round_name(rnd) / f"for_seat_{asker}.json"


def game_file(ws: Path, rnd: int) -> Path:
    return ws / "game" / f"{round_name(rnd)}.json"


def audit_file(ws: Path, rnd: int, asker: int) -> Path:
    return ws / "audit" / f"{round_name(rnd)}_seat_{asker}.json"


def template_names(ws: Path) -> list[str]:
    if not (ws / "templates").is_dir():
        return []
    return sorted(p.name for p in (ws / "templates").iterdir() if p.is_file() and not p.name.startswith("."))


def extra_prompts(ws: Path) -> str:
    folder = ws / "prompts"
    if not folder.is_dir():
        return ""
    return "\n\n".join(p.read_text(encoding="utf-8").strip() for p in sorted(folder.glob("*.md")))


def earlier_questions(ws: Path, limit: int, template: str = "") -> list[str]:
    """The questions a seat is shown so it does not repeat them: the last `limit` valid questions of
    both seats, plus every earlier valid question on `template` (so a template that comes back is not
    asked the same way again). Oldest first, one short line each, with its round and seat."""
    found: list[tuple[str, bool]] = []
    folder = ws / "shared"
    if folder.is_dir():
        for path in sorted(folder.glob("round_*/seat_*.json")):
            doc = read_json(path) or {}
            if doc.get("valid"):
                text = " ".join(str(doc.get("question", "")).split())[:240]
                found.append((f"{path.parent.name.replace('_', ' ')}, {path.stem.replace('_', ' ')}: {text}",
                              bool(template) and doc.get("template") == template))
    recent = {line for line, _ in found[-limit:]}
    return [line for line, same in found if same or line in recent]


def game_rounds(ws: Path) -> list[dict[str, Any]]:
    """The referee's records, in round order."""
    folder = ws / "game"
    docs = [read_json(p) for p in sorted(folder.glob("round_*.json"))] if folder.is_dir() else []
    return [d for d in docs if isinstance(d, dict)]


_DELIVERED = ("right", "wrong", "invalid_not_an_option", "invalid_no_answer", "infra_error_answer")


def question_record(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Per asker: how many of its questions arrived, and how many the other seat got right or wrong."""
    out = {"1": {"asked": 0, "right": 0, "wrong": 0}, "2": {"asked": 0, "right": 0, "wrong": 0}}
    for rec in records:
        for q in rec["questions"]:
            row = out[str(q["asker"])]
            if q["label"] in _DELIVERED:
                row["asked"] += 1
            if q["label"] in ("right", "wrong"):
                row[q["label"]] += 1
    return out
