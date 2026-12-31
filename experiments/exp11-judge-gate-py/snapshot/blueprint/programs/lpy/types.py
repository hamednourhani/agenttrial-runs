"""Stdlib-only frozen contract dataclasses and literal enums for agenttrial.

Draft status: until Phase 1 Step 8 passes and one real experiment is archived,
these types may be refined with an ADR note and updated snapshot files.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

SessionMode = Literal["cold_per_task"]
TurnKind = Literal["task", "gate_feedback", "smoke_feedback"]
SmokeKind = Literal["ok", "boot_syntax", "boot_runtime", "missing_method", "timeout", "crash"]
FailureKind = Literal[
    "step_mismatch",
    "raised",
    "bad_response",
    "invariant",
    "perf_budget",
    "boot_syntax",
    "boot_runtime",
    "timeout",
    "crash",
]
FailureClass = Literal[
    "boot_syntax",
    "boot_runtime",
    "regression",
    "semantic",
    "timeout",
]
AgentStopReason = Literal[
    "completed",
    "step_cap",
    "token_cap",
    "context_overflow",
    "truncated",
    "infra_error",
]
StopReason = Literal[
    "passed",
    "max_iters",
    "token_cap",
    "step_cap",
    "context_overflow",
    "infra_error",
]


@dataclass(frozen=True)
class DiffStats:
    """Line and file diff summary between a task base commit and current state."""

    files_changed: int
    lines_added: int
    lines_deleted: int


@dataclass(frozen=True)
class ErrorInfo:
    """Structured error payload stored on infra errors and context overflows."""

    kind: str
    http_status: int | None
    message: str


@dataclass(frozen=True)
class ExecutionTelemetry:
    """Normalized execution telemetry returned for a single agent turn.

    Token invariant: ``input_tokens`` always includes ``cached_tokens``
    (``cached_tokens <= input_tokens``). ``cost_usd`` is ``None`` when pricing
    for ``(host, model)`` is unknown; it is never guessed as ``0``.
    """

    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_tokens: int | None
    served_model: str | None
    cost_usd: float | None
    tool_calls: int
    wall_time_ms: int
    provider_retries: int = 0
    backoff_ms: int = 0
    extensions: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentRequest:
    """Input passed to ``Agent.run_turn`` for one outer or feedback turn."""

    task_id: str
    attempt: int
    kind: TurnKind
    iteration: int
    workspace_path: Path
    prompt: str
    standing_brief: str | None
    context_blocks: tuple[tuple[str, str], ...]
    max_response_tokens: int
    remaining_tokens: int | None
    step_cap: int
    session_mode: SessionMode = "cold_per_task"


@dataclass(frozen=True)
class AgentResult:
    """Outcome and telemetry returned by ``Agent.run_turn``."""

    telemetry: ExecutionTelemetry
    stop_reason: AgentStopReason
    error: ErrorInfo | None = None


@dataclass(frozen=True)
class SmokeResult:
    """Neutral post-turn smoke check outcome (reveals zero scenario details)."""

    passed: bool
    kind: SmokeKind
    summary: str
    wall_time_ms: int


@dataclass(frozen=True)
class Failure:
    """Single black-box gate failure record.

    ``step_index`` is 0-based for step failures and ``None`` for non-step
    failures (boot, timeout, crash, invariant, or perf_budget).
    """

    kind: FailureKind
    task_id: str
    scenario: str
    step_index: int | None
    expected: str
    actual: str


@dataclass(frozen=True)
class GateResult:
    """Cumulative black-box acceptance gate outcome.

    ``passed`` is ``True`` only when ``active_total > 0`` and ``failures`` is empty.
    """

    passed: bool
    active_total: int
    active_passed: int
    failures: tuple[Failure, ...]
    passed_ids: tuple[str, ...]
    failed_ids: tuple[str, ...]
    superseded_ids: tuple[str, ...]
    wall_time_ms: int


@dataclass(frozen=True)
class MetricsResult:
    """Optional metrics collector output; failures report ``available=False``."""

    collector: str
    available: bool
    values: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class HookContext:
    """Read-only context passed to an opt-in suite invariant hook inside the gate."""

    task_id: str
    scenario_name: str
    hook_args: Mapping[str, Any]


@dataclass(frozen=True)
class TaskLimits:
    """Operational limits recorded per ``task_started`` event (changeable on resume)."""

    max_iters: int
    max_task_tokens: int
    auto_smoke_retries: int
    step_cap: int


@dataclass(frozen=True)
class ContextBlock:
    """Frozen metadata entry for one snapshotted ``--context`` file."""

    order: int
    label: str
    snapshot_path: str
    sha256: str
    bytes: int


@dataclass(frozen=True)
class ContextSkipped:
    """Entry describing a file or directory skipped during ``--context`` expansion."""

    label: str
    reason: str


@dataclass(frozen=True)
class ForkOrigin:
    """Origin record stored when an arm is created via ``--fork-from``."""

    arm: str
    run_id: str
    task_id: str
    commit: str
    inherited_task_ids: tuple[str, ...]
    experiment_id: str | None = None


@dataclass(frozen=True)
class TreatmentSpec:
    """Canonical frozen treatment identity loaded from ``treatments/<arm>/treatment.json``.

    Agent-specific settings live in ``agent_config``, an opaque mapping owned by the agent
    adapter (ADR-0011). Core and contracts never read keys inside it.
    """

    experiment_id: str
    arm: str
    agent: str
    model: str | None
    max_response_tokens: int
    session_mode: SessionMode
    feedback_formatter_version: str
    context: tuple[ContextBlock, ...]
    context_skipped: tuple[ContextSkipped, ...]
    metrics_collectors: tuple[str, ...]
    forked_from: ForkOrigin | None
    agent_config: Mapping[str, Any]
    agent_config_version: str
    agent_config_sha256: str
    description: str | None = None
