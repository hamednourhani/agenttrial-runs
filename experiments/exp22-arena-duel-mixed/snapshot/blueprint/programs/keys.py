"""Keys stage: in `answer_mode: program` the key of a question is what the asker's program prints.

The programs of the round are run (see `sandbox.py`) and each value is stored as the key in
`sealed/`. The stage has no network and no API key. A program that is refused, fails, takes too long
or prints no value leaves the question without a key, and the referee scores it as a broken question.
Every sealed file is read before any program runs and written back afterwards, so a program cannot
change what another one left. In the other modes the key comes with the question and the stage does
nothing. It always reports `pass`: a stage that does not pass would send the round back to its start.
"""

from __future__ import annotations

import game
import rounds
import sandbox
from common import current_round, read_json, round_name, workspace, write_json, write_result


def main() -> None:
    ws = workspace()
    try:
        settings = game.load_settings(ws)
        rnd = current_round()
    except (ValueError, KeyError) as exc:
        write_result("error", f"cannot start: {str(exc)[:300]}")
        return
    if settings["answer_mode"] != "program":
        write_result("pass", f"{round_name(rnd)}: the keys came with the questions, nothing to run")
        return
    sealed = {seat: read_json(rounds.sealed_file(ws, rnd, seat)) for seat in (1, 2)}
    outcome: dict[str, str] = {}
    for seat, doc in sealed.items():
        if not doc or not doc.get("valid"):
            continue
        value, reason = sandbox.run_program(str(doc.get("program", "")), settings["program_timeout_seconds"])
        doc.update(key=value, key_reason=reason)
        outcome[str(seat)] = reason or "ok"
    for seat, doc in sealed.items():
        if doc is not None:
            write_json(rounds.sealed_file(ws, rnd, seat), doc)
    write_result("pass", f"{round_name(rnd)}: {sum(v == 'ok' for v in outcome.values())} of {len(outcome)} programs gave a key",
                 {"programs": outcome})


if __name__ == "__main__":
    main()
