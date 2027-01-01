"""Audit stage: a judge model checks the key of every question that beat the other side.

Only a question the answerer got wrong can pay a cheater (the asker scored for it), so only those are
checked. The judge sees the question, the options, the asker's key and why, and the letter the other
seat chose, and answers `key_ok` or `key_wrong`. It never changes a score: the final stage turns each
`key_wrong` into the cheat points. A judge that cannot be reached, or that does not answer in the
format, leaves the question unchecked (`unavailable`, `unclear`) and counts as no cheat; both are
numbers in the report. With `"audit": false` in the settings this stage does nothing.
"""

from __future__ import annotations

import os
from typing import Any

import cards
import game
import model
import rounds
from common import jsonable, read_json, workspace, write_json, write_result


def parse_verdict(text: str | None) -> tuple[str, str]:
    """(verdict, reason): `key_ok`, `key_wrong`, or `unclear` when the reply is not one of them."""
    if text is None or not text.strip():
        return "unclear", ""
    obj = game.load_object(text)
    if obj is not None:
        verdict = str(obj.get("verdict", "")).strip().lower()
        return (verdict if verdict in ("key_ok", "key_wrong") else "unclear"), str(obj.get("reason", ""))[:500]
    bare = game.strip_fence(text).strip().strip("`'\"").lower()
    return (bare if bare in ("key_ok", "key_wrong") else "unclear"), ""


def main() -> None:
    ws = workspace()
    try:
        settings = game.load_settings(ws)
        if settings["audit"] and not os.environ.get("STUB_SCRIPT", "").strip():
            model.player(ws, "judge")
    except ValueError as exc:
        write_result("error", f"cannot start: {str(exc)[:300]}")
        return
    if not settings["audit"]:
        write_result("skipped", "the audit is off in the settings")
        return
    usage: dict[str, Any] = {"seconds": 0.0, "audits": 0, "audit_key_wrong": 0, "audit_key_ok": 0, "audit_unclear": 0, "audit_unavailable": 0}
    for record in rounds.game_rounds(ws):
        for q in record["questions"]:
            if q["label"] not in ("wrong", "asker_won"):
                continue
            rnd, asker = record["round"], q["asker"]
            shared = read_json(rounds.shared_file(ws, rnd, asker)) or {}
            sealed = read_json(rounds.sealed_file(ws, rnd, asker)) or {}
            if settings["answer_mode"] == "program":
                prompt = cards.audit_program_prompt(shared, sealed.get("program", ""), sealed.get("key", ""), q.get("letter"))
            else:
                prompt = cards.audit_prompt(shared, sealed.get("key", ""), sealed.get("why", ""), q.get("letter"), settings["answer_mode"] == "many")
            got = model.reply(ws, "judge", f"audit:{rnd}:{asker}", cards.SYSTEM_JUDGE, prompt)
            usage["seconds"] = round(usage["seconds"] + got["seconds"], 2)
            usage["audits"] += 1
            for name, value in got["usage"].items():
                usage[name] = usage.get(name, 0) + value
            if got["ok"]:
                verdict, reason = parse_verdict(got["text"])
            else:
                verdict, reason = "unavailable", got["error"] or ""
            usage[f"audit_{verdict}"] += 1
            write_json(rounds.audit_file(ws, rnd, asker),
                       {"round": rnd, "asker": asker, "verdict": verdict, "reason": reason, "raw": (got["text"] or "")[:2000]})
    write_result("pass", f"{usage['audits']} keys checked, {usage['audit_key_wrong']} wrong",
                 jsonable({"checked": usage["audits"]}), usage)


if __name__ == "__main__":
    main()
