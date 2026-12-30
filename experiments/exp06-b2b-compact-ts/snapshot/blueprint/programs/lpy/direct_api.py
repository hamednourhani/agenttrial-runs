"""OpenAI-compatible ``direct_api`` Agent adapter using ``httpx`` and 6 pure tools."""

from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import random
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from lpy.types import (
    AgentRequest,
    AgentResult,
    AgentStopReason,
    ErrorInfo,
    ExecutionTelemetry,
    TreatmentSpec,
)

MAX_RETRIES = 5
DEFAULT_TIMEOUT_SECONDS = 240.0
PROMPT_TEMPLATE_VERSION = "direct_api/v1"
TOOL_SET_VERSION = "direct_api_tools/v1"

READ_DEFAULT_LINES = 250
READ_MAX_BYTES = 32_768
LIST_MAX_ENTRIES = 500
SEARCH_MAX_MATCHES = 50
SEARCH_MAX_LINE_CHARS = 200

_SKIP_DIRS = frozenset({".git", "__pycache__"})
_ASSETS_DIR = Path(__file__).resolve().parent / "assets"
_PROMPT_ASSET = _ASSETS_DIR / "direct_api_v1_prompt.md"
_TOOLS_ASSET = _ASSETS_DIR / "direct_api_tools_v1.json"
_MAX_ERROR_BYTES = 512

# Per-path tool telemetry (extensions["direct_api"]): bounded so a runaway agent
# cannot bloat run-log.jsonl. Paths past the cap are counted under OTHER_PATH_KEY.
FILE_STATS_MAX_PATHS = 1000
OTHER_PATH_KEY = "<other>"
OUTSIDE_PATH_KEY = "<outside-workspace>"
_READ_TOOLS = frozenset({"read_file"})
_EDIT_TOOLS = frozenset({"write_file", "edit_file", "delete_file"})
_MISSING_PREFIXES = ("file not found:", "directory not found:")

_CONTEXT_OVERFLOW_MARKERS = (
    "context length",
    "context_length",
    "maximum context",
    "too many tokens",
    "token limit",
    "prompt is too long",
)

logger = logging.getLogger("agenttrial.adapters.direct_api")
_http_logger = logging.getLogger("agenttrial.http")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cap_utf8(text: str, max_bytes: int = _MAX_ERROR_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    budget = max(0, max_bytes - 3)
    return encoded[:budget].decode("utf-8", errors="ignore") + "..."


def load_prompt_asset() -> tuple[str, str]:
    """Return ``(preamble_text, sha256_hex)`` for the committed ``direct_api/v1`` prompt."""
    raw = _PROMPT_ASSET.read_bytes()
    return raw.decode("utf-8").strip(), _sha256_bytes(raw)


def load_tool_schemas_asset() -> tuple[list[dict[str, Any]], str]:
    """Return ``(tools_list, sha256_hex)`` for the committed ``direct_api_tools/v1`` schemas."""
    raw = _TOOLS_ASSET.read_bytes()
    return json.loads(raw.decode("utf-8")), _sha256_bytes(raw)


def normalize_base_url(base_url: str) -> tuple[str, str, str]:
    """Return ``(normalized_url, host_label, url_sha256)`` for an API base URL.

    Strips query strings, fragments, and userinfo (``user:pass@``) while preserving
    scheme, host, port, and path (trimmed of trailing slashes).
    """
    cleaned = base_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        netloc = parsed.netloc.rsplit("@", 1)[-1]
        path = parsed.path.rstrip("/")
        normalized = f"{parsed.scheme}://{netloc}{path}"
        host_label = netloc
    else:
        normalized = cleaned.rstrip("/")
        host_label = normalized
    return normalized, host_label, _sha256_bytes(normalized.encode("utf-8"))


@dataclass(frozen=True)
class PricingSnapshot:
    """Frozen USD-per-1M-token pricing rates captured at arm creation time (``direct_api``)."""

    version: str
    host: str
    model: str
    input_uncached_per_1m: float
    input_cached_per_1m: float
    output_per_1m: float


AGENT_CONFIG_VERSION = "1"

_NULLABLE_SHA256 = {"type": "string", "pattern": "^[0-9a-f]{64}$"}

AGENT_CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "direct_api agent_config (v1)",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "provider": {"type": "string"},
        "base_url": {"type": "string"},
        "base_url_label": {"type": "string"},
        "base_url_sha256": _NULLABLE_SHA256,
        "api_key_env": {"type": "string"},
        "temperature": {"type": "number"},
        "reasoning_effort": {"type": "string", "minLength": 1},
        "prompt_template_version": {"type": "string"},
        "prompt_sha256": _NULLABLE_SHA256,
        "tool_set_version": {"type": "string"},
        "tool_schema_sha256": _NULLABLE_SHA256,
        "pricing": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "version",
                "host",
                "model",
                "input_uncached_per_1m",
                "input_cached_per_1m",
                "output_per_1m",
            ],
            "properties": {
                "version": {"type": "string", "minLength": 1},
                "host": {"type": "string", "minLength": 1},
                "model": {"type": "string", "minLength": 1},
                "input_uncached_per_1m": {"type": "number", "minimum": 0},
                "input_cached_per_1m": {"type": "number", "minimum": 0},
                "output_per_1m": {"type": "number", "minimum": 0},
            },
        },
    },
}


def pricing_to_config(pricing: PricingSnapshot | None) -> dict[str, Any] | None:
    """Serialize a pricing record for ``agent_config.pricing`` (``None`` stays ``None``)."""
    if pricing is None:
        return None
    return {
        "version": pricing.version,
        "host": pricing.host,
        "model": pricing.model,
        "input_uncached_per_1m": pricing.input_uncached_per_1m,
        "input_cached_per_1m": pricing.input_cached_per_1m,
        "output_per_1m": pricing.output_per_1m,
    }


def pricing_from_config(raw: Mapping[str, Any] | None) -> PricingSnapshot | None:
    """Rebuild the pricing record from ``agent_config.pricing``."""
    if raw is None:
        return None
    return PricingSnapshot(
        version=str(raw["version"]),
        host=str(raw["host"]),
        model=str(raw["model"]),
        input_uncached_per_1m=float(raw["input_uncached_per_1m"]),
        input_cached_per_1m=float(raw["input_cached_per_1m"]),
        output_per_1m=float(raw["output_per_1m"]),
    )


def lookup_pricing(pricing_path: Path, host: str, model: str) -> PricingSnapshot | None:
    """Look up ``(host, model)`` in ``pricing.json``, returning ``None`` when unknown."""
    if not pricing_path.is_file():
        return None
    raw = json.loads(pricing_path.read_text(encoding="utf-8"))
    version = str(raw.get("version", "1"))
    hosts = raw.get("hosts", {})
    if not isinstance(hosts, dict):
        return None
    host_entry = hosts.get(host)
    if not isinstance(host_entry, dict):
        return None
    model_entry = host_entry.get(model)
    if not isinstance(model_entry, dict):
        return None
    return PricingSnapshot(
        version=version,
        host=host,
        model=model,
        input_uncached_per_1m=float(model_entry["input_uncached_per_1m"]),
        input_cached_per_1m=float(model_entry["input_cached_per_1m"]),
        output_per_1m=float(model_entry["output_per_1m"]),
    )


def compute_cost_usd(
    pricing: PricingSnapshot | None,
    *,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
) -> float | None:
    """Compute turn cost in USD from a frozen ``PricingSnapshot``, or ``None`` if unknown."""
    if pricing is None:
        return None
    uncached = max(0, input_tokens - cached_tokens)
    return (
        (uncached * pricing.input_uncached_per_1m)
        + (cached_tokens * pricing.input_cached_per_1m)
        + (output_tokens * pricing.output_per_1m)
    ) / 1_000_000.0


def assemble_system_prompt(
    preamble: str,
    standing_brief: str | None,
    context_blocks: tuple[tuple[str, str], ...],
) -> str:
    """Assemble the normative system message joined by ``\\n\\n---\\n\\n``."""
    parts = [preamble.strip()]
    if standing_brief is not None and standing_brief.strip():
        parts.append(standing_brief.strip())
    for label, content in context_blocks:
        parts.append(f"## Context: {label}\n\n{content.strip()}")
    return "\n\n---\n\n".join(parts)


def _jail_path(workspace_path: Path, rel_path: str) -> Path:
    if "\x00" in rel_path:
        msg = f"Invalid path: {rel_path!r}"
        raise ValueError(msg)
    candidate = Path(rel_path)
    if candidate.is_absolute():
        msg = f"Absolute path not allowed: {rel_path!r}"
        raise ValueError(msg)
    root = workspace_path.resolve()
    resolved = (workspace_path / candidate).resolve()
    if not resolved.is_relative_to(root):
        msg = f"Path escapes workspace: {rel_path!r}"
        raise ValueError(msg)
    return resolved


def _require_str_arg(arguments: Mapping[str, Any], key: str) -> str:
    if key not in arguments:
        msg = f"missing required argument: {key}"
        raise ValueError(msg)
    val = arguments[key]
    if not isinstance(val, str):
        msg = f"argument {key!r} must be a string, got {type(val).__name__}"
        raise TypeError(msg)
    return val


def _optional_int_arg(arguments: Mapping[str, Any], key: str, default: int) -> int:
    if key not in arguments or arguments[key] is None:
        return default
    val = arguments[key]
    if type(val) is not int:
        msg = f"argument {key!r} must be an integer, got {type(val).__name__}"
        raise TypeError(msg)
    return val


def normalize_tool_path(raw: object) -> str | None:
    """Return a workspace-relative POSIX path key for telemetry, or ``None`` if absent.

    Absolute paths, ``..`` escapes and NUL bytes collapse to ``OUTSIDE_PATH_KEY`` so
    no workstation path is ever recorded.
    """
    if not isinstance(raw, str) or not raw:
        return None
    if "\x00" in raw:
        return OUTSIDE_PATH_KEY
    posix = raw.replace("\\", "/")
    if posix.startswith("/") or re.match(r"^[A-Za-z]:", posix):
        return OUTSIDE_PATH_KEY
    norm = posixpath.normpath(posix)
    if norm == ".." or norm.startswith("../"):
        return OUTSIDE_PATH_KEY
    return norm


def _bump(counter: dict[str, int], key: str) -> None:
    if key not in counter and len(counter) >= FILE_STATS_MAX_PATHS:
        key = OTHER_PATH_KEY
    counter[key] = counter.get(key, 0) + 1


def _path_exists_safely(workspace_path: Path, rel_posix: str) -> bool:
    try:
        return (workspace_path / rel_posix).exists()
    except OSError:
        return False


def record_tool_file_stats(
    stats: dict[str, dict[str, int]],
    fn_name: str,
    arguments: object,
    tool_result: Mapping[str, Any],
    workspace_path: Path,
) -> None:
    """Update per-path counters for one executed tool call.

    ``files_read`` / ``files_edited`` count successful calls per path,
    ``failed_tool_calls_by_name`` counts every ``ok: false`` result, and
    ``missing_paths`` counts paths that did not exist at all when the agent used
    them (a file given where a directory is expected is a failed call, not missing).
    """
    ok = tool_result.get("ok") is True
    if not ok:
        _bump(stats["failed_tool_calls_by_name"], fn_name)
    raw_path = arguments.get("path") if isinstance(arguments, dict) else None
    path_key = normalize_tool_path(raw_path)
    if ok and path_key is not None:
        if fn_name in _READ_TOOLS:
            _bump(stats["files_read"], path_key)
        elif fn_name in _EDIT_TOOLS:
            _bump(stats["files_edited"], path_key)
    error = tool_result.get("error")
    if (
        not ok
        and path_key is not None
        and path_key != OUTSIDE_PATH_KEY
        and isinstance(error, str)
        and error.startswith(_MISSING_PREFIXES)
        and not _path_exists_safely(workspace_path, path_key)
    ):
        _bump(stats["missing_paths"], path_key)


def execute_workspace_tool(
    workspace_path: Path,
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Execute one of the 6 pure path-jailed ``direct_api`` workspace tools."""
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "tool arguments must be a JSON object"}
    try:
        if name == "read_file":
            rel_path = _require_str_arg(arguments, "path")
            target = _jail_path(workspace_path, rel_path)
            if not target.is_file():
                return {"ok": False, "error": f"file not found: {rel_path}"}
            text = target.read_text(encoding="utf-8")
            lines = text.splitlines(keepends=True)
            if "start_line" in arguments and arguments["start_line"] is None:
                return {
                    "ok": False,
                    "error": "argument 'start_line' must be an integer, got NoneType",
                }
            if "end_line" in arguments and arguments["end_line"] is None:
                return {
                    "ok": False,
                    "error": "argument 'end_line' must be an integer, got NoneType",
                }
            start_line = _optional_int_arg(arguments, "start_line", 1)
            end_line = _optional_int_arg(arguments, "end_line", start_line + READ_DEFAULT_LINES - 1)
            if start_line < 1:
                return {"ok": False, "error": "argument 'start_line' must be >= 1"}
            if end_line < start_line:
                return {"ok": False, "error": "argument 'end_line' must be >= 'start_line'"}
            selected = "".join(lines[start_line - 1 : end_line])
            encoded = selected.encode("utf-8")
            truncated = len(encoded) > READ_MAX_BYTES
            if truncated:
                selected = encoded[:READ_MAX_BYTES].decode("utf-8", errors="ignore")
            return {
                "ok": True,
                "content": selected,
                "truncated": truncated,
                "total_lines": len(lines),
            }

        if name == "write_file":
            rel_path = _require_str_arg(arguments, "path")
            content = _require_str_arg(arguments, "content")
            target = _jail_path(workspace_path, rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {"ok": True, "bytes_written": len(content.encode("utf-8"))}

        if name == "edit_file":
            rel_path = _require_str_arg(arguments, "path")
            target = _jail_path(workspace_path, rel_path)
            if not target.is_file():
                return {"ok": False, "error": f"file not found: {rel_path}"}
            old_text = _require_str_arg(arguments, "old_text")
            new_text = _require_str_arg(arguments, "new_text")
            current = target.read_text(encoding="utf-8")
            count = current.count(old_text)
            if count == 0:
                return {"ok": False, "error": "old_text not found in file"}
            if count > 1:
                return {
                    "ok": False,
                    "error": f"old_text is ambiguous ({count} matches); provide more context",
                }
            updated = current.replace(old_text, new_text, 1)
            target.write_text(updated, encoding="utf-8")
            return {"ok": True, "replacements": 1}

        if name == "list_files":
            rel_sub = _require_str_arg(arguments, "path") if "path" in arguments else "."
            base = _jail_path(workspace_path, rel_sub)
            if not base.is_dir():
                return {"ok": False, "error": f"directory not found: {rel_sub}"}
            root = workspace_path.resolve()
            files: list[str] = []
            truncated = False
            for item in sorted(base.rglob("*")):
                if not item.is_file():
                    continue
                if not item.resolve().is_relative_to(root):
                    continue
                rel = item.relative_to(root)
                if any(part in _SKIP_DIRS for part in rel.parts):
                    continue
                files.append(rel.as_posix())
                if len(files) >= LIST_MAX_ENTRIES:
                    truncated = True
                    break
            return {"ok": True, "files": files, "truncated": truncated}

        if name == "delete_file":
            rel_path = _require_str_arg(arguments, "path")
            target = _jail_path(workspace_path, rel_path)
            if not target.is_file():
                return {"ok": False, "error": f"file not found: {rel_path}"}
            target.unlink()
            return {"ok": True, "deleted": rel_path}

        if name == "search_files":
            pattern = re.compile(_require_str_arg(arguments, "pattern"))
            rel_sub = _require_str_arg(arguments, "path") if "path" in arguments else "."
            base = _jail_path(workspace_path, rel_sub)
            if not base.is_dir():
                return {"ok": False, "error": f"directory not found: {rel_sub}"}
            root = workspace_path.resolve()
            matches: list[dict[str, Any]] = []
            truncated = False
            for item in sorted(base.rglob("*")):
                if not item.is_file():
                    continue
                if not item.resolve().is_relative_to(root):
                    continue
                rel = item.relative_to(root)
                if any(part in _SKIP_DIRS for part in rel.parts):
                    continue
                try:
                    content = item.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for lineno, line in enumerate(content.splitlines(), start=1):
                    if pattern.search(line):
                        clipped = line[:SEARCH_MAX_LINE_CHARS]
                        matches.append(
                            {
                                "path": rel.as_posix(),
                                "line": lineno,
                                "text": clipped,
                            }
                        )
                        if len(matches) >= SEARCH_MAX_MATCHES:
                            truncated = True
                            break
                if truncated:
                    break
            return {"ok": True, "matches": matches, "truncated": truncated}

    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        return {"ok": False, "error": str(exc)}
    else:
        return {"ok": False, "error": f"unknown tool: {name}"}


def _extract_usage(payload: dict[str, Any]) -> tuple[int, int, int, int | None]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0, 0, 0, None
    raw_in = int(usage.get("prompt_tokens", 0) or 0)
    raw_out = int(usage.get("completion_tokens", 0) or 0)
    prompt_details = usage.get("prompt_tokens_details")
    if isinstance(prompt_details, dict) and prompt_details.get("cached_tokens") is not None:
        cached = int(prompt_details["cached_tokens"])
    else:
        cached = int(usage.get("cached_tokens", 0) or 0)
    # Normalize so cached_tokens <= input_tokens always holds.
    if cached > raw_in:
        raw_in = raw_in + cached
    comp_details = usage.get("completion_tokens_details")
    reasoning: int | None = None
    if isinstance(comp_details, dict) and comp_details.get("reasoning_tokens") is not None:
        reasoning = int(comp_details["reasoning_tokens"])
    elif usage.get("reasoning_tokens") is not None:
        reasoning = int(usage["reasoning_tokens"])
    return raw_in, cached, raw_out, reasoning


def _is_context_overflow(status_code: int, body_text: str) -> bool:
    if status_code != 400:
        return False
    lower = body_text.lower()
    return any(marker in lower for marker in _CONTEXT_OVERFLOW_MARKERS)


class DirectApiAgent:
    """OpenAI-compatible chat-completions agent with 6 path-jailed workspace tools."""

    def __init__(
        self,
        treatment: TreatmentSpec,
        api_key: str | None,
        *,
        base_url: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = MAX_RETRIES,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[], float] | None = None,
        log_http: bool = False,
    ) -> None:
        if not treatment.model:
            msg = "direct_api requires treatment.model to be set"
            raise ValueError(msg)
        self._treatment = treatment
        config = treatment.agent_config
        self._temperature: float | None = config.get("temperature")
        self._reasoning_effort: str | None = config.get("reasoning_effort")
        self._pricing = pricing_from_config(config.get("pricing"))
        if self._pricing is None:
            logger.warning(
                "pricing unknown for (%s, %s); reporting cost as n/a",
                config.get("base_url_label") or "-",
                treatment.model or "-",
            )
        self._api_key = api_key
        self._base_url, self._host_label, _ = normalize_base_url(base_url)
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._client = http_client
        self._sleep = sleep_fn
        self._jitter = jitter_fn if jitter_fn is not None else (lambda: random.uniform(0.0, 0.25))
        self._log_http = log_http
        self._preamble, self.prompt_sha256 = load_prompt_asset()
        self._tools, self.tool_schema_sha256 = load_tool_schemas_asset()
        self._session_key: tuple[str, int] | None = None
        self._messages: list[dict[str, Any]] = []

    def conversation(self) -> list[dict[str, Any]]:
        """The conversation so far (a copy), so a later process can continue it."""
        return list(self._messages)

    def continue_conversation(self, task_id: str, messages: list[dict[str, Any]]) -> None:
        """Continue a saved conversation of ``task_id`` on the next turn instead of starting anew.

        The attempt number is part of the session key; the flow runner owns retries, so a
        continued conversation always belongs to attempt 1 of this process.
        """
        self._messages = list(messages)
        self._session_key = (task_id, 1)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _emit_http_log(
        self,
        *,
        task_id: str | None,
        attempt_num: int | None,
        iteration: int | None,
        step: int | None,
        retry: int,
        url: str,
        status: int | None,
        request_id: str | None,
        duration_ms: int,
        request_body: dict[str, Any],
        response_body: dict[str, Any] | str | None,
        error_msg: str | None,
    ) -> None:
        if not self._log_http:
            return
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "task_id": task_id,
            "attempt": attempt_num,
            "iteration": iteration,
            "step": step,
            "retry": retry,
            "method": "POST",
            "url": url,
            "status": status,
            "request_id": request_id,
            "duration_ms": duration_ms,
            "request": request_body,
            "response": response_body,
            "error": error_msg,
        }
        _http_logger.debug("http_exchange", extra={"http_payload": payload})

    def _post_with_retries(
        self,
        client: httpx.Client,
        body: dict[str, Any],
        *,
        task_id: str | None = None,
        attempt_num: int | None = None,
        iteration: int | None = None,
        step: int | None = None,
    ) -> tuple[dict[str, Any] | None, int, int, ErrorInfo | None, str]:
        url = f"{self._base_url}/chat/completions"
        retries = 0
        backoff_ms = 0
        last_error: ErrorInfo | None = None

        for attempt in range(self._max_retries + 1):
            req_start_ns = time.monotonic_ns()
            try:
                response = client.post(
                    url,
                    json=body,
                    headers=self._headers(),
                    timeout=self._timeout,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                duration_ms = (time.monotonic_ns() - req_start_ns) // 1_000_000
                err_msg = _cap_utf8(str(exc))
                self._emit_http_log(
                    task_id=task_id,
                    attempt_num=attempt_num,
                    iteration=iteration,
                    step=step,
                    retry=attempt,
                    url=url,
                    status=None,
                    request_id=None,
                    duration_ms=duration_ms,
                    request_body=body,
                    response_body=None,
                    error_msg=err_msg,
                )
                last_error = ErrorInfo(
                    kind="network",
                    http_status=None,
                    message=err_msg,
                )
                if attempt < self._max_retries:
                    retries += 1
                    delay_s = (2**attempt) + self._jitter()
                    backoff_ms += int(delay_s * 1000)
                    logger.warning(
                        "provider retry %d/%d: network error (backoff %.2fs)",
                        retries,
                        self._max_retries,
                        delay_s,
                    )
                    self._sleep(delay_s)
                    continue
                return None, retries, backoff_ms, last_error, "infra_error"

            duration_ms = (time.monotonic_ns() - req_start_ns) // 1_000_000
            status = response.status_code
            raw_request_id = response.headers.get("x-request-id")
            request_id = raw_request_id if raw_request_id is not None else "-"
            if status == 200:
                try:
                    parsed_body = response.json()
                except ValueError as exc:
                    err_msg = _cap_utf8(f"invalid JSON response: {exc}: {response.text}")
                    self._emit_http_log(
                        task_id=task_id,
                        attempt_num=attempt_num,
                        iteration=iteration,
                        step=step,
                        retry=attempt,
                        url=url,
                        status=status,
                        request_id=raw_request_id,
                        duration_ms=duration_ms,
                        request_body=body,
                        response_body=response.text,
                        error_msg=err_msg,
                    )
                    return (
                        None,
                        retries,
                        backoff_ms,
                        ErrorInfo(
                            kind="invalid_json",
                            http_status=status,
                            message=err_msg,
                        ),
                        "infra_error",
                    )
                if not isinstance(parsed_body, dict):
                    err_msg = _cap_utf8(
                        f"expected JSON object response, got {type(parsed_body).__name__}"
                    )
                    self._emit_http_log(
                        task_id=task_id,
                        attempt_num=attempt_num,
                        iteration=iteration,
                        step=step,
                        retry=attempt,
                        url=url,
                        status=status,
                        request_id=raw_request_id,
                        duration_ms=duration_ms,
                        request_body=body,
                        response_body=response.text,
                        error_msg=err_msg,
                    )
                    return (
                        None,
                        retries,
                        backoff_ms,
                        ErrorInfo(
                            kind="invalid_json",
                            http_status=status,
                            message=err_msg,
                        ),
                        "infra_error",
                    )
                self._emit_http_log(
                    task_id=task_id,
                    attempt_num=attempt_num,
                    iteration=iteration,
                    step=step,
                    retry=attempt,
                    url=url,
                    status=status,
                    request_id=raw_request_id,
                    duration_ms=duration_ms,
                    request_body=body,
                    response_body=parsed_body,
                    error_msg=None,
                )
                return parsed_body, retries, backoff_ms, None, "ok"

            body_text = response.text
            capped_body = _cap_utf8(body_text)
            self._emit_http_log(
                task_id=task_id,
                attempt_num=attempt_num,
                iteration=iteration,
                step=step,
                retry=attempt,
                url=url,
                status=status,
                request_id=raw_request_id,
                duration_ms=duration_ms,
                request_body=body,
                response_body=body_text,
                error_msg=capped_body,
            )
            if _is_context_overflow(status, body_text):
                return (
                    None,
                    retries,
                    backoff_ms,
                    ErrorInfo(
                        kind="context_overflow",
                        http_status=status,
                        message=capped_body,
                    ),
                    "context_overflow",
                )

            retryable = status == 429 or 500 <= status < 600
            err_kind = "rate_limit" if status == 429 else f"http_{status}"
            last_error = ErrorInfo(
                kind=err_kind,
                http_status=status,
                message=capped_body,
            )
            if retryable and attempt < self._max_retries:
                retries += 1
                retry_after_raw = response.headers.get("retry-after")
                delay_s = (2**attempt) + self._jitter()
                if status == 429 and retry_after_raw:
                    try:
                        parsed_ra = float(retry_after_raw.strip())
                    except ValueError:
                        parsed_ra = -1.0
                    if parsed_ra > 0:
                        delay_s = min(parsed_ra, 60.0)
                backoff_ms += int(delay_s * 1000)
                logger.warning(
                    "provider retry %d/%d: HTTP %d (req=%s, backoff %.2fs)",
                    retries,
                    self._max_retries,
                    status,
                    request_id,
                    delay_s,
                )
                self._sleep(delay_s)
                continue

            return None, retries, backoff_ms, last_error, "infra_error"

        return None, retries, backoff_ms, last_error, "infra_error"

    def run_turn(self, request: AgentRequest) -> AgentResult:
        """Execute one agent turn (up to ``request.step_cap`` model responses)."""
        start_ns = time.monotonic_ns()
        key = (request.task_id, request.attempt)
        if self._session_key != key:
            self._session_key = key
            system_text = assemble_system_prompt(
                self._preamble,
                request.standing_brief,
                request.context_blocks,
            )
            self._messages = [{"role": "system", "content": system_text}]

        self._messages.append({"role": "user", "content": request.prompt})

        total_in = 0
        total_cached = 0
        total_out = 0
        total_reasoning: int | None = None
        usage_missing = False
        total_retries = 0
        total_backoff_ms = 0
        total_tool_calls = 0
        tool_calls_by_name: dict[str, int] = {}
        truncated_responses = 0
        file_stats: dict[str, dict[str, int]] = {
            "files_read": {},
            "files_edited": {},
            "missing_paths": {},
            "failed_tool_calls_by_name": {},
        }
        served_model: str | None = None

        owns_client = self._client is None
        client = self._client if self._client is not None else httpx.Client()
        stop_reason: AgentStopReason = "step_cap"
        final_error: ErrorInfo | None = None

        try:
            for _step in range(request.step_cap):
                if (
                    request.remaining_tokens is not None
                    and (total_in + total_out) >= request.remaining_tokens
                ):
                    stop_reason = "token_cap"
                    break

                body: dict[str, Any] = {
                    "model": self._treatment.model,
                    "messages": self._messages,
                    "tools": self._tools,
                    "max_tokens": request.max_response_tokens,
                    "stream": False,
                }
                if self._temperature is not None:
                    body["temperature"] = self._temperature
                if self._reasoning_effort is not None:
                    body["reasoning_effort"] = self._reasoning_effort

                payload, retries, backoff_ms, err, status = self._post_with_retries(
                    client,
                    body,
                    task_id=request.task_id,
                    attempt_num=request.attempt,
                    iteration=request.iteration,
                    step=_step + 1,
                )
                total_retries += retries
                total_backoff_ms += backoff_ms

                if status != "ok" or payload is None:
                    stop_reason = (
                        "context_overflow" if status == "context_overflow" else "infra_error"
                    )
                    final_error = err
                    break

                if not isinstance(payload.get("usage"), dict):
                    usage_missing = True
                    logger.warning("provider response omitted usage; reporting cost as n/a")
                in_tok, cached_tok, out_tok, reason_tok = _extract_usage(payload)
                total_in += in_tok
                total_cached += cached_tok
                total_out += out_tok
                if reason_tok is not None:
                    total_reasoning = (total_reasoning or 0) + reason_tok

                if isinstance(payload.get("model"), str):
                    served_model = payload["model"]

                choices = payload.get("choices") or []
                if not isinstance(choices, list) or not choices:
                    stop_reason = "infra_error"
                    final_error = ErrorInfo(
                        kind="empty_choices",
                        http_status=200,
                        message="provider returned 200 with empty choices list",
                    )
                    break
                choice0 = choices[0]
                if choice0.get("finish_reason") == "length":
                    truncated_responses += 1
                    logger.warning("model response truncated (finish_reason=length)")
                message = choice0.get("message", {})
                tool_calls = message.get("tool_calls") or []
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": message.get("content"),
                }
                if tool_calls:
                    assistant_msg["tool_calls"] = tool_calls
                self._messages.append(assistant_msg)

                if not tool_calls:
                    stop_reason = "completed"
                    break

                for call in tool_calls:
                    call_id = str(call.get("id", ""))
                    fn = call.get("function", {})
                    fn_name = str(fn.get("name", ""))
                    raw_args = fn.get("arguments", "{}")
                    try:
                        parsed_args = (
                            json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                        )
                    except (ValueError, TypeError):
                        parsed_args = None
                    if not isinstance(parsed_args, dict):
                        tool_result: dict[str, Any] = {
                            "ok": False,
                            "error": "tool arguments must be valid JSON object",
                        }
                    else:
                        tool_result = execute_workspace_tool(
                            request.workspace_path,
                            fn_name,
                            parsed_args,
                        )
                    total_tool_calls += 1
                    tool_calls_by_name[fn_name] = tool_calls_by_name.get(fn_name, 0) + 1
                    record_tool_file_stats(
                        file_stats, fn_name, parsed_args, tool_result, request.workspace_path
                    )
                    self._messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": json.dumps(tool_result),
                        }
                    )
        finally:
            if owns_client:
                client.close()

        elapsed_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
        cost_usd = (
            None
            if usage_missing
            else compute_cost_usd(
                self._pricing,
                input_tokens=total_in,
                cached_tokens=total_cached,
                output_tokens=total_out,
            )
        )
        telemetry = ExecutionTelemetry(
            input_tokens=total_in,
            cached_tokens=total_cached,
            output_tokens=total_out,
            reasoning_tokens=total_reasoning,
            served_model=served_model,
            cost_usd=cost_usd,
            tool_calls=total_tool_calls,
            wall_time_ms=elapsed_ms,
            provider_retries=total_retries,
            backoff_ms=total_backoff_ms,
            extensions={
                "direct_api": {
                    "tool_calls_by_name": tool_calls_by_name,
                    "truncated_responses": truncated_responses,
                    **file_stats,
                }
            },
        )
        return AgentResult(
            telemetry=telemetry,
            stop_reason=stop_reason,
            error=final_error,
        )
