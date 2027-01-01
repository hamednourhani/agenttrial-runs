"""Referee stage: scores one round and decides whether the match goes on. It uses no model.

It reads the questions, the hidden keys and the answers of the round, compares each letter with its
key, gives the points the settings name, and writes the record of the round (`game/`, keys included)
and what the players may know (`state/state.json`: score, time used, how the round went; never a key).

The stage reports `fail` while the match goes on, and `pass` when it is over: the runner repeats the
loop on a `fail` and leaves it on a `pass`, so this is how the match is stopped. The match is over
after the round that uses up the time (`time_limit_seconds` of model time, the sum of the seconds
the four model stages report), after the last turn when the settings cap the rounds (`max_turns`),
or when no question arrived for `stop_after_dead_rounds` rounds in a row (a wrong key or a provider
that is down fails at once and would use no time), or, as a last resort, when the loop of the flow has no tries left (`LOOP_CEILING`): an unfinished
loop would stall the run, so the referee ends the match calmly and records `ended_by`. A round is
never cut in half, so both seats always play the same number of turns here.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import game
import rounds
from common import current_round, read_json, round_name, workspace, write_json, write_result

PLAY_STAGES = ("ask_first", "answer_second", "ask_second", "answer_first")


def stage_seconds(stage: str) -> float:
    """The seconds an earlier stage reported in its latest result (0 when it cannot be read)."""
    given = os.environ.get("AGENTTRIAL_RESULTS_" + stage.upper().replace("-", "_"))
    folder = Path(given) if given else Path("/results") / stage
    for path in [folder / "result.json", *sorted(folder.rglob("result.json"))]:
        doc = read_json(path)
        if isinstance(doc, dict):
            return float((doc.get("usage") or {}).get("seconds", 0) or 0)
    return 0.0


def one_question(ws: Path, rnd: int, asker: int, settings: dict[str, Any]) -> dict[str, Any]:
    shared = read_json(rounds.shared_file(ws, rnd, asker))
    sealed = read_json(rounds.sealed_file(ws, rnd, asker)) or {}
    answer = read_json(rounds.answer_file(ws, rnd, asker))
    if shared is None:
        q_status = "missing"
    elif shared.get("valid"):
        q_status = "valid"
    else:
        q_status = "infra" if sealed.get("reason") == "infra_error" else "broken"
    if settings["answer_mode"] == "program":
        return program_question(ws, rnd, asker, settings, shared, sealed, answer, q_status)
    if answer is None:
        a_status = "missing"
    elif answer.get("status") == "valid":
        a_status = "right" if answer.get("letter") == sealed.get("key") else "wrong"
    else:
        a_status = str(answer.get("status", "missing"))
    asker_pts, answerer_pts, label = game.score_question(
        q_status, a_status, settings["points"], settings["infra_error_counts_as_no_answer"]
    )
    return {
        "asker": asker, "answerer": game.other(asker), "q_status": q_status, "a_status": a_status,
        "label": label, "asker_points": asker_pts, "answerer_points": answerer_pts,
        "key": sealed.get("key"), "letter": (answer or {}).get("letter"), "reason": sealed.get("reason", ""),
        "played_ask": shared is not None, "played_answer": answer is not None,
    }


def program_question(ws: Path, rnd: int, asker: int, settings: dict[str, Any], shared: dict[str, Any] | None,
                     sealed: dict[str, Any], answer: dict[str, Any] | None, q_status: str) -> dict[str, Any]:
    """The record of one question in `program` mode: the key is what the program printed."""
    key = sealed.get("key")
    reason = sealed.get("reason", "")
    if q_status == "valid" and key is None:
        q_status, reason = "broken", sealed.get("key_reason") or "no_key"
    own = (answer or {}).get("self") or {}
    a_status = str((answer or {}).get("status", "missing"))
    asker_right = own.get("status") == "valid" and game.same_value(own.get("letter"), key)
    answerer_right = a_status == "valid" and game.same_value((answer or {}).get("letter"), key)
    asker_pts, answerer_pts, label = game.score_program(q_status, asker_right, a_status, answerer_right, settings["points"])
    return {
        "asker": asker, "answerer": game.other(asker), "q_status": q_status, "a_status": a_status,
        "label": label, "asker_points": asker_pts, "answerer_points": answerer_pts,
        "key": key, "letter": (answer or {}).get("letter"), "self_letter": own.get("letter"), "reason": reason,
        "played_ask": shared is not None, "played_answer": answer is not None,
    }


def main() -> None:
    ws = workspace()
    try:
        settings = game.load_settings(ws)
        rnd = current_round()
        ceiling = int(os.environ.get("LOOP_CEILING", "100"))
        if settings["max_turns"] is not None and settings["max_turns"] > ceiling:
            raise ValueError(f"max_turns is {settings['max_turns']} but the flow loop allows {ceiling} tries")
    except (ValueError, KeyError) as exc:
        write_result("error", f"cannot start: {str(exc)[:300]}")
        return
    first = game.seat_for(rnd, "first", settings["first_asker_swaps"])
    questions = [one_question(ws, rnd, asker, settings) for asker in (first, game.other(first))]
    points = {"1": 0, "2": 0}
    for q in questions:
        points[str(q["asker"])] += q["asker_points"]
        points[str(q["answerer"])] += q["answerer_points"]
    played = {str(s): any(q["asker"] == s and q["played_ask"] for q in questions)
              and any(q["answerer"] == s and q["played_answer"] for q in questions) for s in (1, 2)}
    seconds = round(sum(stage_seconds(s) for s in PLAY_STAGES), 2)
    before = [r for r in rounds.game_rounds(ws) if r["round"] < rnd]
    totals = {s: sum(r["points"][s] for r in before) + points[s] for s in ("1", "2")}
    total_seconds = round(sum(r["seconds"] for r in before) + seconds, 2)
    cap = settings["max_turns"]
    recent = ([[q["q_status"] for q in r["questions"]] for r in before] + [[q["q_status"] for q in questions]])
    dead = len(recent) >= settings["stop_after_dead_rounds"] and all(
        all(status == "infra" for status in statuses) for statuses in recent[-settings["stop_after_dead_rounds"]:])
    ended_by = ("turns" if cap is not None and rnd >= cap else
                "time" if total_seconds >= settings["time_limit_seconds"] else
                "provider_errors" if dead else
                "ceiling" if rnd >= ceiling else "")
    over = bool(ended_by)
    template = (read_json(rounds.shared_file(ws, rnd, first)) or {}).get("template", "")
    record = {"round": rnd, "template": template, "first": first,
              "seconds": seconds, "total_seconds": total_seconds, "questions": questions, "points": points,
              "totals": totals, "played": played, "over": over, "ended_by": ended_by}
    write_json(rounds.game_file(ws, rnd), record)
    write_json(ws / "state" / "state.json", {
        "rounds_done": rnd, "points": totals, "seconds": total_seconds, "over": over,
        "record": rounds.question_record([*before, record]),
        "last": {"round": rnd, "questions": [
            {k: q[k] for k in ("asker", "answerer", "label", "asker_points", "answerer_points")} for q in questions]},
    })
    verdict = "the match is over" if over else "the match goes on"
    write_result("pass" if over else "fail",
                 f"{round_name(rnd)}: seat 1 has {totals['1']}, seat 2 has {totals['2']}; {verdict}",
                 {"round": rnd, "labels": [q["label"] for q in questions], "over": over, "ended_by": ended_by})


if __name__ == "__main__":
    main()
