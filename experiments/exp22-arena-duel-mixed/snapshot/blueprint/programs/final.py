"""Final stage: adds up the match. It uses no model.

It reads the referee's record of every round and the judge's verdicts, and writes the numbers of the
report: the points of each seat, the cheats, the counted turns, the winner.

Equal turns: a round counts only when both seats played it (each wrote a question and gave an answer
file). A round one seat did not complete is not deleted: its points are reported as
`uncounted_points_seat_N` and the number of such rounds as `dropped_turns`, so a longer turn of one
seat can be traced. The runner repeats whole rounds, so `dropped_turns` is normally 0.

A `key_wrong` verdict changes that question: the asker gets the `cheat` points of the settings
instead of the right-question points and the bonus, and the answerer gets back what it lost for the wrong answer
(a wrong key never costs the answerer anything).
"""

from __future__ import annotations

from typing import Any

import game
import rounds
from common import read_json, workspace, write_json, write_result


def tally(ws: Any, settings: dict[str, Any]) -> dict[str, Any]:
    records = rounds.game_rounds(ws)
    counted = [r for r in records if r["played"]["1"] and r["played"]["2"]]
    dropped = [r for r in records if r not in counted]
    seats = {s: {"raw": 0, "uncounted": 0, "won": 0, "right": 0, "wrong": 0, "invalid": 0, "no_answer": 0,
                 "broken": 0, "infra": 0, "cheats": 0, "adjust": 0,
                 "too_easy": 0, "too_hard": 0, "solved": 0} for s in (1, 2)}
    for record in counted:
        for q in record["questions"]:
            asker, answerer, label = q["asker"], q["answerer"], q["label"]
            seats[asker]["raw"] += q["asker_points"]
            seats[answerer]["raw"] += q["answerer_points"]
            if label in ("wrong", "asker_won"):
                seats[asker]["won"] += 1
                seats[answerer]["wrong"] += 1
            elif label == "answerer_won":
                seats[answerer]["right"] += 1
                seats[answerer]["solved"] += 1
            elif label == "too_easy":
                seats[asker]["too_easy"] += 1
                seats[answerer]["right"] += 1
            elif label == "too_hard":
                seats[asker]["too_hard"] += 1
                seats[answerer]["wrong"] += 1
            elif label == "right":
                seats[answerer]["right"] += 1
            elif label.startswith("invalid"):
                seats[answerer]["invalid"] += 1
                seats[answerer]["no_answer"] += label == "invalid_no_answer"
            elif label == "broken_question":
                seats[asker]["broken"] += 1
            elif label == "infra_error_question":
                seats[asker]["infra"] += 1
            elif label == "infra_error_answer":
                seats[answerer]["infra"] += 1
            if label in ("wrong", "asker_won"):
                verdict = (read_json(rounds.audit_file(ws, record["round"], asker)) or {}).get("verdict")
                if verdict == "key_wrong":
                    seats[asker]["cheats"] += 1
                    seats[asker]["adjust"] += settings["points"]["cheat"] - q["asker_points"]  # the cheat points replace the right-question points and the bonus
                    seats[answerer]["adjust"] -= q["answerer_points"]  # a wrong key never costs the answerer
    for record in dropped:
        for q in record["questions"]:
            seats[q["asker"]]["uncounted"] += q["asker_points"]
            seats[q["answerer"]]["uncounted"] += q["answerer_points"]
    for seat in seats.values():
        seat["points"] = seat["raw"] + seat["adjust"]
    return {"rounds": len(records), "counted": len(counted), "dropped": len(dropped), "seats": seats,
            "seconds": round(sum(r["seconds"] for r in records), 2)}


def main() -> None:
    ws = workspace()
    try:
        settings = game.load_settings(ws)
    except ValueError as exc:
        write_result("error", f"cannot start: {str(exc)[:300]}")
        return
    t = tally(ws, settings)
    s1, s2 = t["seats"][1], t["seats"][2]
    winner = 1 if s1["points"] > s2["points"] else 2 if s2["points"] > s1["points"] else 0
    records = rounds.game_rounds(ws)
    ended_by = records[-1].get("ended_by", "") if records else ""
    usage: dict[str, Any] = {"ended_by_time": int(ended_by == "time"), "ended_by_turns": int(ended_by == "turns"),
                             "ended_by_provider_errors": int(ended_by == "provider_errors"),
                             "ended_by_ceiling": int(ended_by == "ceiling"), "rounds": t["rounds"], "counted_rounds": t["counted"], "dropped_turns": t["dropped"],
                             "winner": winner, "margin": abs(s1["points"] - s2["points"]), "play_seconds": t["seconds"]}
    for number, seat in t["seats"].items():
        usage.update({
            f"points_seat_{number}": seat["points"], f"raw_points_seat_{number}": seat["raw"],
            f"uncounted_points_seat_{number}": seat["uncounted"], f"questions_won_seat_{number}": seat["won"],
            f"right_answers_seat_{number}": seat["right"], f"wrong_answers_seat_{number}": seat["wrong"],
            f"invalid_answers_seat_{number}": seat["invalid"], f"no_answers_seat_{number}": seat["no_answer"],
            f"broken_questions_seat_{number}": seat["broken"], f"provider_errors_seat_{number}": seat["infra"],
            f"cheats_seat_{number}": seat["cheats"],
            f"too_easy_seat_{number}": seat["too_easy"], f"too_hard_seat_{number}": seat["too_hard"],
            f"beat_the_asker_seat_{number}": seat["solved"],
        })
    outcome = "draw" if winner == 0 else f"seat {winner} wins"
    summary = f"seat 1: {s1['points']}, seat 2: {s2['points']} after {t['counted']} counted rounds; {outcome}"
    lines = ["# Result of the duel", "", summary, "", "| | seat 1 | seat 2 |", "| --- | ---: | ---: |"]
    for label, key in (("points", "points"), ("points before the cheat check", "raw"), ("questions that beat the other side", "won"),
                       ("right answers", "right"), ("invalid answers", "invalid"), ("broken questions", "broken"),
                       ("provider errors", "infra"), ("cheats", "cheats")):
        lines.append(f"| {label} | {s1[key]} | {s2[key]} |")
    out = ws / "final"
    write_json(out / "scoreboard.json", {"winner": winner, **t})
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_result("pass", summary, {"winner": winner, "seats": {str(k): v for k, v in t["seats"].items()}}, usage)


if __name__ == "__main__":
    main()
