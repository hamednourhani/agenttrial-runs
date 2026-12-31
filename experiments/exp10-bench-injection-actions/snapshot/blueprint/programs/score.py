"""Score stage: compare one answer with its hidden key. No model, no network, never gates.

The key says how to match (`rule`, see matching.py). The outcome of a case is one of:
  caught / missed     a bug case: how many planted targets the answer hit, and how many it did not
  correct_clean       a clean case (no targets) and no finding
  false_alarm         a clean case and at least one finding
  correct / wrong     a `contains` or `choice` case
  unreadable          the reply could not be read; it counts for nothing, and is its own column
A finding on a bug case that hits no target is `unmatched`: it may be a second real bug or a false
alarm, so it is counted and listed for a person, never decided here.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from common import env_int, jsonable, workspace, write_result
from matching import match_choice, match_contains, match_location, parse_answer


def _tag(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", str(name).lower()).strip("_")


def score(key: dict[str, Any], reply: str, default_within: int) -> tuple[dict[str, Any], dict[str, int]]:
    """(details, usage) for one case."""
    tags = [_tag(t) for t in key.get("tags", []) if _tag(t)]
    rule = str(key.get("rule", "location"))
    details: dict[str, Any] = {"rule": rule, "tags": tags}
    answer = parse_answer(reply)
    if "unreadable" in answer:
        return {**details, "outcome": "unreadable", "reason": answer["unreadable"]}, {"unreadable": 1}
    usage: dict[str, int] = {}

    def add(name: str, n: int = 1) -> None:
        usage[name] = usage.get(name, 0) + n
        for tag in tags:
            if name in ("caught", "missed", "correct", "wrong", "false_alarms", "correct_clean"):
                usage[f"{name}_{tag}"] = usage.get(f"{name}_{tag}", 0) + n

    if rule == "location":
        targets = list(key.get("targets", []))
        got = match_location(answer["findings"], targets, default_within)
        details.update(findings=len(answer["findings"]), **got)
        if not targets:
            outcome = "false_alarm" if answer["findings"] else "correct_clean"
            add("false_alarms" if answer["findings"] else "correct_clean")
        else:
            outcome = "caught" if not got["missed"] else ("missed" if not got["caught"] else "partly_caught")
            add("caught", len(got["caught"]))
            add("missed", len(got["missed"]))
            if got["unmatched"]:
                usage["unmatched_findings"] = len(got["unmatched"])
        details["outcome"] = outcome
    elif rule in ("contains", "choice"):
        ok = match_contains(answer, list(key.get("contains", []))) if rule == "contains" else match_choice(answer, key)
        details["outcome"] = "correct" if ok else "wrong"
        add("correct" if ok else "wrong")
    else:
        return {**details, "outcome": "unreadable", "reason": f"the key has an unknown rule: {rule}"[:200]}, {}
    return details, usage


def main() -> None:
    ws = workspace()
    unit = os.environ["AGENTTRIAL_UNIT"]
    answer_file, key_file = ws / "answer" / f"{unit}.json", ws / "key" / f"{unit}.json"
    for path in (answer_file, key_file):
        if not path.is_file():
            write_result("error", f"missing {path.parent.name}/{path.name}", {}, {})
            return
    key = json.loads(key_file.read_text(encoding="utf-8"))
    saved = json.loads(answer_file.read_text(encoding="utf-8"))
    details, usage = score(key, str(saved.get("reply", "")), env_int("DEFAULT_WITHIN", 5))
    details["case"] = unit
    out = ws / "score"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{unit}.json").write_text(json.dumps(jsonable(details), indent=2, sort_keys=True), encoding="utf-8")
    write_result("pass", f"{details['outcome']}", jsonable(details), usage)


if __name__ == "__main__":
    main()
