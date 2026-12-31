"""Scripted offline ``stub`` Agent adapter with zero embedded domain logic.

Reads an explicit JSON script file specifying per-task file payloads and optional
fault-injection knobs (``fail_iterations``, ``stall``, ``infra_error_at``,
``provider_retries``, ``backoff_ms``, ``served_model``).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from lpy.types import (
    AgentRequest,
    AgentResult,
    AgentStopReason,
    ErrorInfo,
    ExecutionTelemetry,
)

AGENT_CONFIG_VERSION = "1"

AGENT_CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "stub agent_config (v1)",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "stub_script_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "temperature": {"type": "number"},
        "reasoning_effort": {"type": "string", "minLength": 1},
    },
}


def compute_stub_script_sha256(path: Path) -> str:
    """Return the SHA-256 hex digest of a stub script JSON file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_inside_workspace(workspace_path: Path, rel_path: str) -> Path:
    if not rel_path or "\x00" in rel_path:
        msg = f"Invalid stub file path: {rel_path!r}"
        raise ValueError(msg)
    candidate_rel = Path(rel_path)
    if candidate_rel.is_absolute():
        msg = f"Absolute stub file path not allowed: {rel_path!r}"
        raise ValueError(msg)
    root = workspace_path.resolve()
    dest = (workspace_path / candidate_rel).resolve()
    if not dest.is_relative_to(root):
        msg = f"Stub file path escapes workspace: {rel_path!r}"
        raise ValueError(msg)
    return dest


@dataclass(frozen=True)
class StubTaskScript:
    """Per-task scripted actions and fault-injection knobs for ``StubAgent``."""

    task_id: str
    files: dict[str, str]
    fail_iterations: int = 0
    smoke_fail_turns: int = 0
    stall: Literal["step_cap", "token_cap", "context_overflow"] | None = None
    infra_error_at: int | None = None
    provider_retries: int = 0
    backoff_ms: int = 0
    served_model: str | None = None
    input_tokens: int = 100
    cached_tokens: int = 0
    output_tokens: int = 50
    reasoning_tokens: int | None = None
    cost_usd: float | None = None
    wall_time_ms: int = 5
    tool_calls: int | None = None


def load_stub_script(path: Path) -> dict[str, StubTaskScript]:
    """Load a JSON stub script keyed by ``task_id``."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("tasks"), list):
        msg = f"Invalid stub script format in {path.name}: expected object with 'tasks' list"
        raise TypeError(msg)
    entries: dict[str, StubTaskScript] = {}
    for item in raw["tasks"]:
        if not isinstance(item, dict) or "task_id" not in item:
            msg = f"Invalid task entry in stub script {path.name}"
            raise ValueError(msg)
        task_id = str(item["task_id"])
        files_raw = item.get("files", {})
        if not isinstance(files_raw, dict):
            msg = f"Stub script task {task_id!r} 'files' must be an object"
            raise TypeError(msg)
        stall_raw = item.get("stall")
        if stall_raw not in (None, "step_cap", "token_cap", "context_overflow"):
            msg = f"Invalid stall value {stall_raw!r} for stub task {task_id!r}"
            raise ValueError(msg)
        entries[task_id] = StubTaskScript(
            task_id=task_id,
            files={str(k): str(v) for k, v in files_raw.items()},
            fail_iterations=int(item.get("fail_iterations", 0)),
            smoke_fail_turns=int(item.get("smoke_fail_turns", 0)),
            stall=cast(Literal["step_cap", "token_cap", "context_overflow"] | None, stall_raw),
            infra_error_at=(
                None if item.get("infra_error_at") is None else int(item["infra_error_at"])
            ),
            provider_retries=int(item.get("provider_retries", 0)),
            backoff_ms=int(item.get("backoff_ms", 0)),
            served_model=item.get("served_model"),
            input_tokens=int(item.get("input_tokens", 100)),
            cached_tokens=int(item.get("cached_tokens", 0)),
            output_tokens=int(item.get("output_tokens", 50)),
            reasoning_tokens=(
                None if item.get("reasoning_tokens") is None else int(item["reasoning_tokens"])
            ),
            cost_usd=None if item.get("cost_usd") is None else float(item["cost_usd"]),
            wall_time_ms=int(item.get("wall_time_ms", 5)),
            tool_calls=None if item.get("tool_calls") is None else int(item["tool_calls"]),
        )
    return entries


class StubAgent:
    """Offline scripted ``Agent`` implementing the ``contracts.Agent`` protocol."""

    def __init__(self, script_path: Path) -> None:
        self.script_path = script_path
        self.script_sha256 = compute_stub_script_sha256(script_path)
        self._tasks = load_stub_script(script_path)
        self._turns_seen: dict[tuple[str, int, int], int] = {}

    def _telemetry(self, task: StubTaskScript, written_count: int) -> ExecutionTelemetry:
        tool_calls = task.tool_calls if task.tool_calls is not None else written_count
        extensions: dict[str, Any] = {"stub": {"written_files": written_count}}
        return ExecutionTelemetry(
            input_tokens=task.input_tokens,
            cached_tokens=task.cached_tokens,
            output_tokens=task.output_tokens,
            reasoning_tokens=task.reasoning_tokens,
            served_model=task.served_model,
            cost_usd=task.cost_usd,
            tool_calls=tool_calls,
            wall_time_ms=task.wall_time_ms,
            provider_retries=task.provider_retries,
            backoff_ms=task.backoff_ms,
            extensions=extensions,
        )

    def run_turn(self, request: AgentRequest) -> AgentResult:
        """Execute one scripted turn for ``request`` inside ``request.workspace_path``."""
        task = self._tasks.get(request.task_id)
        if task is None:
            return AgentResult(
                telemetry=ExecutionTelemetry(
                    input_tokens=0,
                    cached_tokens=0,
                    output_tokens=0,
                    reasoning_tokens=None,
                    served_model=None,
                    cost_usd=None,
                    tool_calls=0,
                    wall_time_ms=0,
                ),
                stop_reason="completed",
            )

        turn_key = (request.task_id, request.attempt, request.iteration)
        turn_index = self._turns_seen.get(turn_key, 0) + 1
        self._turns_seen[turn_key] = turn_index

        if task.infra_error_at is not None and request.iteration == task.infra_error_at:
            return AgentResult(
                telemetry=self._telemetry(task, 0),
                stop_reason="infra_error",
                error=ErrorInfo(
                    kind="http_5xx",
                    http_status=503,
                    message="stub injected infra error",
                ),
            )

        should_write = (
            request.iteration > task.fail_iterations and turn_index > task.smoke_fail_turns
        )
        written = 0
        if should_write:
            for rel_path, content in task.files.items():
                dest = _resolve_inside_workspace(request.workspace_path, rel_path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")
                written += 1

        if task.stall is not None:
            err = (
                ErrorInfo(
                    kind="context_overflow",
                    http_status=400,
                    message="stub injected context overflow",
                )
                if task.stall == "context_overflow"
                else None
            )
            return AgentResult(
                telemetry=self._telemetry(task, written),
                stop_reason=cast(AgentStopReason, task.stall),
                error=err,
            )

        return AgentResult(
            telemetry=self._telemetry(task, written),
            stop_reason="completed",
        )
