"""Ask stage: one seat writes a multiple-choice question for the template of this round.

The model sees the rules, the state card, the template and the earlier questions; it never sees a
key. The question (text and options) goes to `shared/`, where the other seat can read it; the key and
the reason go to `sealed/`, which no answering stage can read. A reply that is not a valid question
is recorded as it is (with its reason) and scored by the referee; it does not stop the match.

WHO is `first` or `second`: which question of the round this stage writes. The seat that plays that
role depends on the round (the seats swap who asks first).
"""

from __future__ import annotations

import os
from typing import Any

import cards
import game
import model
import rounds
from common import current_round, jsonable, load_state, round_name, workspace, write_json, write_result


def main() -> None:
    ws = workspace()
    try:
        settings = game.load_settings(ws)
        rnd = current_round()
        seat = game.seat_for(rnd, os.environ["WHO"], settings["first_asker_swaps"])
        names = rounds.template_names(ws)
        if not names:
            raise ValueError("the suite gave no templates")
        template_name = game.template_for(rnd, names)
        if not os.environ.get("STUB_SCRIPT", "").strip():
            model.player(ws, str(seat))
    except (ValueError, KeyError) as exc:
        write_result("error", f"cannot start: {str(exc)[:300]}")
        return
    template = (ws / "templates" / template_name).read_text(encoding="utf-8")
    prompt = cards.ask_prompt(
        settings,
        cards.card(load_state(ws), seat, settings),
        template,
        rounds.extra_prompts(ws),
        rounds.earlier_questions(ws, settings["history_questions"], template_name),
    )
    got = model.reply(ws, str(seat), f"{rnd}:{seat}:ask", cards.SYSTEM_PLAY, prompt)
    if got["ok"]:
        question, reason = game.parse_question(got["text"], settings)
    else:
        question, reason = None, "infra_error"
    shared: dict[str, Any] = {"round": rnd, "seat": seat, "template": template_name, "valid": question is not None}
    sealed: dict[str, Any] = {**shared, "reason": reason, "raw": (got["text"] or "")[:6000],
                              "finish_reason": got["finish_reason"], "served_model": got["served_model"]}
    if question is not None and settings["answer_mode"] == "program":
        shared.update(question=question["question"])
        sealed.update(program=question["program"], why=question["why"], key=None)  # the keys stage runs the program
    elif question is not None:
        shared.update(question=question["question"], options=question["options"])
        sealed.update(key=question["key"], why=question["why"])
    write_json(rounds.shared_file(ws, rnd, seat), shared)
    write_json(rounds.sealed_file(ws, rnd, seat), sealed)
    usage = {"seconds": round(got["seconds"], 2), **got["usage"]}
    summary = f"{round_name(rnd)}: seat {seat} asked a valid question" if question else f"{round_name(rnd)}: seat {seat} wrote no valid question ({reason})"
    write_result("pass", summary, jsonable({"seat": seat, "template": template_name, "reason": reason, "error": got["error"],
                                            "served_model": got["served_model"], "finish_reason": got["finish_reason"]}), usage)


if __name__ == "__main__":
    main()
