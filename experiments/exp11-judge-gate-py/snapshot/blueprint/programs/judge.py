"""Judge stage: a second model reads the task, the expected scenarios and the code, and says what it
thinks is wrong. It only records. It never gates, and the agent never reads what it writes.

What it sees: the task text, the ids of the scenarios the gate will run (names only, from the
suite's `expected` folder, never the hidden inputs), and the agent's Python files.
What it writes: `judge/verdict.json`, and a short summary in the stage result (details and usage).

Configured only by environment variables. With no MODEL the stage records `available: false` and
passes, so the free stub arm of an example suite still runs.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from common import env_int, jsonable, workspace, write_result
from lpy.direct_api import PricingSnapshot, compute_cost_usd, normalize_base_url

SYSTEM = (
    "You review a Python program against a task. You cannot run the code: judge it by reading it. "
    "Answer with one JSON object and nothing else."
)

ASK = """Reply with one JSON object of exactly this shape:

{
  "verdict": "ok" or "problem",
  "violations": [
    {"scenario": "<an id from the list above, or null>", "issue": "<one sentence>",
     "file": "<path>", "line": <number or null>, "severity": "high" or "medium" or "low"}
  ],
  "unsure": ["<ids you could not decide from the code>"]
}

Rules:
- Every id in the list that is not in `violations` or `unsure` counts as met.
- Put a scenario id in `scenario` only when that listed scenario would fail. Use null for a real
  defect against the task text that no listed scenario covers.
- Report real defects only: wrong behavior, a missing rule, a crash. Never style or naming.
- "verdict" is "problem" if there is any violation, otherwise "ok".
"""


def read_expected(ws: Path, unit: str) -> list[tuple[str, str]]:
    """Scenario ids of this task and every earlier one, in order, as (id, file) pairs.

    A line `- retired <id>` takes a scenario off the list from that file on: the gate drops a
    scenario a later task supersedes, and the judge must not be told to expect it.
    """
    found: list[tuple[str, str]] = []
    for path in sorted((ws / "expected").glob("task_*.md")):
        if path.stem > unit:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            words = line[2:].split() if line.startswith("- ") else []
            if len(words) == 2 and words[0] == "retired":
                found = [pair for pair in found if pair[0] != words[1]]
            elif words:
                found.append((words[0], path.name))
    return found


def read_code(ws: Path, limit: int) -> tuple[str, list[str]]:
    """The agent's Python files with line numbers, cut at `limit` characters; the cut files are named."""
    parts: list[str] = []
    cut: list[str] = []
    used = 0
    for path in sorted((ws / "code").rglob("*.py")):
        rel = path.relative_to(ws / "code").as_posix()
        if "__pycache__" in rel:
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        block = f"=== {rel} ===\n" + "\n".join(f"{n}: {t}" for n, t in enumerate(lines, 1))
        if used + len(block) > limit:
            cut.append(rel)
            continue
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts), cut


def build_prompt(task: str, expected: list[tuple[str, str]], code: str) -> str:
    ids = "\n".join(f"- {i}" for i, _ in expected) or "(none)"
    return (
        f"## Task\n\n{task.strip()}\n\n## Scenarios the program will be run against\n\n{ids}\n\n"
        f"## Code\n\n{code or '(no Python files)'}\n\n{ASK}"
    )


def parse_reply(text: str, known: set[str]) -> dict[str, Any]:
    """Turn the reply into a verdict. A reply that is not usable gives `parse_error`, never a guess."""
    raw = text.strip()
    raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    try:
        doc = json.loads(raw[start : end + 1]) if 0 <= start < end else None
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("violations", []), list):
        return {"parse_error": "the reply is not the JSON object that was asked for"}
    on_list: list[dict[str, Any]] = []
    off_list: list[dict[str, Any]] = []
    for item in doc.get("violations", []):
        if not isinstance(item, dict):
            continue
        entry = {k: item.get(k) for k in ("scenario", "issue", "file", "line", "severity")}
        sid = entry["scenario"]
        if sid is not None and sid not in known:
            entry["unknown_scenario"] = str(sid)[:200]  # named a scenario that is not on the list
            entry["scenario"] = None
        (on_list if entry["scenario"] is not None else off_list).append(entry)
    unsure = sorted({str(i) for i in doc.get("unsure") or [] if str(i) in known})
    violated = sorted({str(e["scenario"]) for e in on_list})
    problem = bool(on_list or off_list)
    return {
        "verdict": "problem" if problem else "ok",
        "said": doc.get("verdict"),
        "violated_ids": violated,
        "unsure_ids": unsure,
        "on_list": on_list,
        "off_list": off_list,
    }


def _pricing(model: str, base_url: str) -> PricingSnapshot | None:
    keys = ("PRICE_INPUT_UNCACHED", "PRICE_INPUT_CACHED", "PRICE_OUTPUT")
    if not all(os.environ.get(k) for k in keys):
        return None
    a, b, c = (float(os.environ[k]) for k in keys)
    return PricingSnapshot("override", normalize_base_url(base_url)[1], model, a, b, c)


def ask_model(prompt: str, model: str, base_url: str) -> dict[str, Any]:
    """One chat call, with a few retries on network errors, 429 and 5xx. Returns the reply and usage."""
    temp = os.environ.get("TEMPERATURE", "0.0")
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "max_tokens": env_int("MAX_RESPONSE_TOKENS", 8000),
    }
    if temp.lower() != "none":
        body["temperature"] = float(temp)
    headers = {"Content-Type": "application/json"}
    if os.environ.get("AGENT_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['AGENT_API_KEY']}"
    url = f"{normalize_base_url(base_url)[0]}/chat/completions"
    retries = env_int("PROVIDER_RETRIES", 3)
    last = "no attempt"
    with httpx.Client() as client:
        for attempt in range(retries + 1):
            try:
                resp = client.post(
                    url, json=body, headers=headers, timeout=float(os.environ.get("REQUEST_TIMEOUT", "240"))
                )
            except httpx.HTTPError as exc:
                last = f"network: {type(exc).__name__}"
            else:
                if resp.status_code == 200:
                    return resp.json()
                last = f"http {resp.status_code}"
                if resp.status_code not in (408, 429) and resp.status_code < 500:
                    break
            if attempt < retries:
                time.sleep(2**attempt)
    raise RuntimeError(last)


def _usage(payload: dict[str, Any], model: str, base_url: str) -> dict[str, Any]:
    use = payload.get("usage") or {}
    tin, tout = int(use.get("prompt_tokens", 0) or 0), int(use.get("completion_tokens", 0) or 0)
    details = use.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens", use.get("cached_tokens", 0)) or 0)
    out: dict[str, Any] = {"judge_tokens_in": tin, "judge_tokens_out": tout, "judge_calls": 1}
    reasoning = (use.get("completion_tokens_details") or {}).get("reasoning_tokens")
    if reasoning is not None:
        out["judge_reasoning_tokens"] = int(reasoning)
    cost = compute_cost_usd(
        _pricing(model, base_url), input_tokens=tin, cached_tokens=min(cached, tin), output_tokens=tout
    )
    if cost is not None:
        out["judge_cost"] = cost
    return out


def main() -> None:
    ws = workspace()
    unit = os.environ["AGENTTRIAL_UNIT"]
    model, base_url = os.environ.get("MODEL", ""), os.environ.get("BASE_URL", "")
    expected = read_expected(ws, unit)
    if not model or not base_url:
        write_result("pass", "no judge model is set; nothing was judged",
                     {"available": False, "error": "MODEL or BASE_URL is not set"}, {"judge_unavailable": 1})
        return
    code, cut = read_code(ws, env_int("MAX_CODE_CHARS", 150000))
    prompt = build_prompt((ws / "task.md").read_text(encoding="utf-8"), expected, code)
    base: dict[str, Any] = {"available": True, "expected_total": len(expected), "code_files_cut": cut}
    try:
        payload = ask_model(prompt, model, base_url)
    except RuntimeError as exc:  # recorded, never a gate: the judge only observes
        write_result("pass", "the judge could not be reached", {**base, "available": False, "error": str(exc)[:300]},
                     {"judge_unavailable": 1})
        return
    choice = (payload.get("choices") or [{}])[0]
    reply = str((choice.get("message") or {}).get("content") or "")
    verdict = parse_reply(reply, {i for i, _ in expected})
    if "parse_error" in verdict:
        verdict["reply_head"] = reply[:300]
        if choice.get("finish_reason") == "length":
            verdict["parse_error"] = "the reply was cut at the output limit (MAX_RESPONSE_TOKENS) before the JSON was complete"
    verdict.update(base, finish_reason=choice.get("finish_reason"), served_model=payload.get("model"))
    out = ws / "judge"
    out.mkdir(parents=True, exist_ok=True)
    (out / "verdict.json").write_text(json.dumps(jsonable(verdict), indent=2, sort_keys=True), encoding="utf-8")
    usage = _usage(payload, model, base_url)
    if "parse_error" in verdict:
        usage["judge_unparsed"] = 1
    elif verdict["verdict"] == "problem":
        usage["judge_problems"] = 1
    summary = verdict.get("parse_error") or (
        f"judge says {verdict['verdict']}: {len(verdict['violated_ids'])} listed scenarios violated, "
        f"{len(verdict['off_list'])} findings off the list"
    )
    write_result("pass", summary, jsonable(verdict), usage)


if __name__ == "__main__":
    main()
