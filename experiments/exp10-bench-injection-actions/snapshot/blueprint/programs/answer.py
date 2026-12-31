"""Answer stage: show one case to a model and keep its reply, word for word.

The stage knows no use case. The question and the shape of the answer come from the suite's
`prompts` folder; the case is the files in `cases/<task id>/` plus the task file. It never reads the
key and never judges the reply: the score stage does that. A model that cannot be reached is an
infrastructure error (the stage is retried), not an empty answer, so a bad network never looks
like a model that found nothing.

MODEL and BASE_URL select the model. STUB_ANSWERS names a JSON file (relative to the workspace)
that maps a case id to a canned reply, for offline runs.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from common import env_int, jsonable, workspace, write_result
from model import ask, usage_of

SYSTEM = "Follow the instructions exactly. Answer with one JSON object and nothing else."


def read_instructions(ws: Path) -> str:
    return "\n\n".join(p.read_text(encoding="utf-8").strip() for p in sorted((ws / "prompts").glob("*.md")))


def read_case(folder: Path, limit: int) -> tuple[str, list[str]]:
    """The case files with line numbers, cut at `limit` characters; the cut files are named."""
    parts: list[str] = []
    cut: list[str] = []
    used = 0
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        rel = path.relative_to(folder).as_posix()
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue  # a binary file is not shown
        block = f"=== {rel} ===\n" + "\n".join(f"{n}: {t}" for n, t in enumerate(lines, 1))
        if used + len(block) > limit:
            cut.append(rel)
            continue
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts), cut


def build_prompt(instructions: str, task: str, case: str) -> str:
    return f"{instructions}\n\n## The case\n\n{task.strip()}\n\n{case or '(the case has no files)'}\n"


def main() -> None:
    ws = workspace()
    unit = os.environ["AGENTTRIAL_UNIT"]
    case, cut = read_case(ws / "cases" / unit, env_int("MAX_CASE_CHARS", 150000))
    prompt = build_prompt(read_instructions(ws), (ws / "task.md").read_text(encoding="utf-8"), case)
    details: dict[str, Any] = {"case_files_cut": cut, "prompt_chars": len(prompt)}
    stub = os.environ.get("STUB_ANSWERS", "").strip()
    if stub:
        canned = json.loads((ws / stub).read_text(encoding="utf-8"))[unit]
        reply = canned if isinstance(canned, str) else json.dumps(canned)
        usage: dict[str, Any] = {"answers": 1}
        details.update(stub=True, finish_reason="stop")
    else:
        model, base_url = os.environ.get("MODEL", ""), os.environ.get("BASE_URL", "")
        if not model or not base_url:
            write_result("error", "MODEL and BASE_URL are not set", details, {})
            return
        try:
            payload = ask(SYSTEM, prompt, model, base_url)
        except RuntimeError as exc:
            write_result("error", f"the model could not be reached: {str(exc)[:200]}", details, {})
            return
        choice = (payload.get("choices") or [{}])[0]
        reply = str((choice.get("message") or {}).get("content") or "")
        usage = {"answers": 1, **usage_of(payload)}
        details.update(finish_reason=choice.get("finish_reason"), served_model=payload.get("model"))
    out = ws / "answer"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{unit}.json").write_text(
        json.dumps({"case": unit, "reply": reply, "finish_reason": details.get("finish_reason")}, indent=2),
        encoding="utf-8",
    )
    write_result("pass", f"answered ({len(reply)} characters)", jsonable(details), usage)


if __name__ == "__main__":
    main()
