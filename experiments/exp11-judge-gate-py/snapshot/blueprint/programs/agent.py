"""Agent stage: one model turn per try, with the same six file tools and prompt as 0.7.0.

Configured only by environment variables. AGENT=stub replays a script for offline runs.
The conversation is kept between tries of one task in the agent-state folder.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from common import env_int, jsonable, workspace, write_result
from lpy.direct_api import DirectApiAgent, PricingSnapshot, normalize_base_url, pricing_to_config
from lpy.stub_agent import StubAgent, compute_stub_script_sha256
from lpy.types import AgentRequest, AgentResult, TreatmentSpec


def _feedback_prompt(ws: Path) -> str:
    parts = []
    for name in ("smoke", "gate"):
        path = ws / "feedback" / name / "feedback.md"
        if path.is_file() and path.read_text(encoding="utf-8").strip():
            parts.append(path.read_text(encoding="utf-8").strip())
    return "\n\n".join(parts) or "The previous try did not pass. Review your work and fix it."


def _context_blocks(ws: Path) -> tuple[tuple[str, str], ...]:
    root = ws / "prompts" / "context"
    if not root.is_dir():
        return ()
    files = sorted(p for p in root.rglob("*") if p.is_file())
    return tuple((p.relative_to(root).as_posix(), p.read_text(encoding="utf-8")) for p in files)


def _pricing(model: str, base_url: str) -> PricingSnapshot | None:
    keys = ("PRICE_INPUT_UNCACHED", "PRICE_INPUT_CACHED", "PRICE_OUTPUT")
    if not all(os.environ.get(k) for k in keys):
        return None
    host = normalize_base_url(base_url)[1]
    a, b, c = (float(os.environ[k]) for k in keys)
    return PricingSnapshot("override", host, model, a, b, c)


def _treatment(model: str | None, config: dict[str, Any]) -> TreatmentSpec:
    return TreatmentSpec(
        experiment_id="",
        arm="",
        agent=os.environ.get("AGENT", "direct_api"),
        model=model,
        max_response_tokens=env_int("MAX_RESPONSE_TOKENS", 16384),
        session_mode="cold_per_task",
        feedback_formatter_version="",
        context=(),
        context_skipped=(),
        metrics_collectors=(),
        forked_from=None,
        agent_config=config,
        agent_config_version="1",
        agent_config_sha256="",
    )


def _build_agent(ws: Path) -> Any:
    if os.environ.get("AGENT", "direct_api") == "stub":
        script = ws / os.environ["STUB_SCRIPT"]
        compute_stub_script_sha256(script)
        return StubAgent(script)
    model, base_url = os.environ["MODEL"], os.environ["BASE_URL"]
    temp = os.environ.get("TEMPERATURE", "0.0")
    config: dict[str, Any] = {
        "temperature": None if temp.lower() == "none" else float(temp),
        "reasoning_effort": os.environ.get("REASONING_EFFORT") or None,
        "pricing": pricing_to_config(_pricing(model, base_url)),
        "base_url_label": normalize_base_url(base_url)[1],
    }
    return DirectApiAgent(
        _treatment(model, config),
        os.environ.get("AGENT_API_KEY"),
        base_url=base_url,
        timeout_seconds=float(os.environ.get("REQUEST_TIMEOUT", "240")),
        max_retries=env_int("PROVIDER_RETRIES", 5),
    )


def _spent(state: Path, unit: str) -> int:
    """Tokens this task has used in earlier tries (this stage keeps its own count)."""
    path = state / "spent.json"
    if not path.is_file():
        return 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    return int(saved["tokens"]) if saved.get("unit") == unit else 0


def _add_spent(state: Path, unit: str, tokens: int) -> None:
    state.mkdir(parents=True, exist_ok=True)
    total = _spent(state, unit) + tokens
    (state / "spent.json").write_text(json.dumps({"unit": unit, "tokens": total}), encoding="utf-8")


def _tokens_left(state: Path, unit: str) -> int | None:
    """What is left of this stage's own budget (MAX_TASK_TOKENS), or None when it has none."""
    cap = os.environ.get("MAX_TASK_TOKENS")
    return None if not cap else max(0, int(cap) - _spent(state, unit))


def _request(ws: Path, unit: str, rnd: int, prompt: str, left: int | None) -> AgentRequest:
    brief = ws / "prompts" / "standing_brief.md"
    return AgentRequest(
        task_id=unit,
        attempt=1,
        kind="task" if rnd == 1 else "gate_feedback",
        iteration=rnd,
        workspace_path=ws / "code",
        prompt=prompt,
        standing_brief=(brief.read_text(encoding="utf-8") or None) if brief.is_file() else None,
        context_blocks=_context_blocks(ws),
        max_response_tokens=env_int("MAX_RESPONSE_TOKENS", 16384),
        remaining_tokens=left,
        step_cap=env_int("STEP_CAP", 150),
        session_mode="cold_per_task",
    )


def _restore_history(agent: Any, state: Path, unit: str, rnd: int) -> None:
    """Give the agent its conversation back for tries 2 and later of the same task.

    A missing or foreign history fails loudly: continuing with a fresh conversation would
    silently change what is being measured.
    """
    if rnd <= 1 or os.environ.get("AGENT") == "stub":
        return
    path = state / "messages.json"
    if not path.is_file():
        why = "cannot restore the conversation for this try (history file missing)"
        raise RuntimeError(why)
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved.get("unit") != unit:
        why = "the saved conversation belongs to another task"
        raise RuntimeError(why)
    agent.continue_conversation(unit, saved["messages"])


def _save_history(agent: Any, state: Path, unit: str) -> None:
    messages = agent.conversation() if hasattr(agent, "conversation") else []  # stub: none
    state.mkdir(parents=True, exist_ok=True)
    (state / "messages.json").write_text(
        json.dumps({"unit": unit, "messages": messages}), encoding="utf-8"
    )


def _report(res: AgentResult) -> None:
    t = res.telemetry
    cut = int((t.extensions.get("direct_api") or {}).get("truncated_responses", 0))
    usage: dict[str, Any] = {
        "tokens_in": t.input_tokens,
        "tokens_out": t.output_tokens,
        "steps": t.tool_calls,
        "cached_tokens": t.cached_tokens,
        "reasoning_tokens": t.reasoning_tokens,
        "truncated_responses": cut,
    }
    if t.cost_usd is not None:
        usage["cost"] = t.cost_usd
    details = jsonable(
        {
            "stop_reason": res.stop_reason,
            "served_model": t.served_model,
            "cached_tokens": t.cached_tokens,
            "reasoning_tokens": t.reasoning_tokens,
            "wall_time_ms": t.wall_time_ms,
            "provider_retries": t.provider_retries,
            "backoff_ms": t.backoff_ms,
            "error": None
            if res.error is None
            else {
                "kind": res.error.kind,
                "http_status": res.error.http_status,
                "message": res.error.message,
            },
            "extensions": t.extensions,
        }
    )
    if res.stop_reason == "infra_error":
        write_result("error", "infrastructure error from the model provider", details, usage)
    elif res.stop_reason == "completed":
        write_result("pass", "turn completed", details, usage)
    elif res.stop_reason == "truncated":
        why = "the reply was cut at the output limit (MAX_RESPONSE_TOKENS); the turn is not complete"
        write_result("fail", why, details, usage)
    else:
        write_result("fail", f"turn stopped: {res.stop_reason}", details, usage)


def main() -> None:
    ws = workspace()
    unit, rnd = os.environ["AGENTTRIAL_UNIT"], env_int("AGENTTRIAL_TRY", 1)
    prompt = (ws / "task.md").read_text(encoding="utf-8") if rnd == 1 else _feedback_prompt(ws)
    state = ws / "agent-state"
    left = _tokens_left(state, unit)
    if left == 0:  # this stage's own budget is used up: no model call, the loop ends by its tries
        write_result("fail", "the task token budget (MAX_TASK_TOKENS) is used up", {}, {})
        return
    agent = _build_agent(ws)
    _restore_history(agent, state, unit, rnd)
    res = agent.run_turn(_request(ws, unit, rnd, prompt, left))
    _save_history(agent, state, unit)
    _add_spent(state, unit, res.telemetry.input_tokens + res.telemetry.output_tokens)
    _report(res)


if __name__ == "__main__":
    main()
