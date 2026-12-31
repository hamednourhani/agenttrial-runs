"""Fresh-subprocess ``python_subprocess`` cumulative black-box Gate adapter."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, cast

from lpy.types import Failure, FailureKind, GateResult

PYTHON_SUBPROCESS_CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["type", "package_name", "target", "scenarios_dir"],
    "properties": {
        "type": {"const": "python_subprocess"},
        "package_name": {"type": "string", "minLength": 1},
        "target": {"type": "string", "pattern": "^[^:\\s]+:[^:\\s]+$"},
        "scenarios_dir": {"type": "string", "minLength": 1},
        "timeout_seconds": {"type": "integer", "minimum": 1},
        "invariant_hook": {"type": ["string", "null"]},
    },
}

_NATURAL_CHUNK_RE = re.compile(r"(\d+)")
_MAX_FIELD_BYTES = 512

_GATE_CHILD_SCRIPT = """
import ast
import importlib
import importlib.util
import json
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

sys.dont_write_bytecode = True

payload_path = Path(sys.argv[1])
result_path = Path(sys.argv[2])
payload = json.loads(payload_path.read_text(encoding="utf-8"))

workspace = Path(payload["workspace_path"])
package_name = payload["package_name"]
target = payload["target"]
scenarios = payload["scenarios"]
superseded_ids = payload["superseded_ids"]
hook_path_str = payload["hook_path"]
hook_func_name = payload["hook_func_name"]

@dataclass(frozen=True)
class HookContext:
    task_id: str
    scenario_name: str
    hook_args: object

def cap(text):
    s = str(text)
    b = s.encode("utf-8")
    if len(b) <= 512:
        return s
    return b[:509].decode("utf-8", errors="ignore") + "..."

def substitute(value, idx):
    if isinstance(value, str):
        return value.replace("{i}", str(idx))
    if isinstance(value, list):
        return [substitute(item, idx) for item in value]
    if isinstance(value, dict):
        return {k: substitute(v, idx) for k, v in value.items()}
    return value

def equal_strict(actual, expected):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(equal_strict(actual[k], expected[k]) for k in expected)
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return False
        return all(equal_strict(a, e) for a, e in zip(actual, expected))
    return type(actual) is type(expected) and actual == expected

def write_verdict(passed, active_total, active_passed, failures, passed_ids, failed_ids):
    result_path.write_text(
        json.dumps(
            {
                "passed": passed,
                "active_total": active_total,
                "active_passed": active_passed,
                "failures": failures,
                "passed_ids": passed_ids,
                "failed_ids": failed_ids,
                "superseded_ids": superseded_ids,
            }
        ),
        encoding="utf-8",
    )

def fail_all(kind, message):
    failures = [
        {
            "kind": kind,
            "task_id": sc["task_id"],
            "scenario": sc["name"],
            "step_index": None,
            "expected": "valid boot",
            "actual": cap(message),
        }
        for sc in scenarios
    ]
    failed_ids = [sc["id"] for sc in scenarios]
    write_verdict(False, len(scenarios), 0, failures, [], failed_ids)

pkg_dir = workspace / package_name
if not pkg_dir.exists():
    fail_all("boot_runtime", f"package directory missing: {package_name}")
    raise SystemExit(0)

if pkg_dir.is_dir():
    for py_file in sorted(pkg_dir.rglob("*.py")):
        try:
            ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            fail_all("boot_syntax", f"{py_file.relative_to(workspace)}: {exc}")
            raise SystemExit(0)

module_name, func_name = target.split(":", 1)
sys.path.insert(0, str(workspace.resolve()))
try:
    mod = importlib.import_module(module_name)
    factory = getattr(mod, func_name)
except Exception:
    fail_all("boot_runtime", traceback.format_exc()[-1000:])
    raise SystemExit(0)

hook_fn = None
if hook_path_str and hook_func_name:
    try:
        spec = importlib.util.spec_from_file_location("_agenttrial_hook", hook_path_str)
        if spec is None or spec.loader is None:
            raise RuntimeError("could not load hook module spec")
        hook_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook_mod)
        hook_fn = getattr(hook_mod, hook_func_name)
    except Exception:
        fail_all("boot_runtime", f"hook load failed: {traceback.format_exc()[-800:]}")
        raise SystemExit(0)

failures = []
passed_ids = []
failed_ids = []

for sc in scenarios:
    sc_id = sc["id"]
    task_id = sc["task_id"]
    sc_name = sc["name"]
    sc_failed = False

    try:
        instance = factory()
    except Exception:
        failures.append(
            {
                "kind": "boot_runtime",
                "task_id": task_id,
                "scenario": sc_name,
                "step_index": None,
                "expected": "fresh instance from target()",
                "actual": cap(traceback.format_exc()[-1000:]),
            }
        )
        failed_ids.append(sc_id)
        continue

    if not callable(getattr(instance, "handle", None)):
        failures.append(
            {
                "kind": "boot_runtime",
                "task_id": task_id,
                "scenario": sc_name,
                "step_index": None,
                "expected": "callable handle(request)",
                "actual": "missing callable handle method",
            }
        )
        failed_ids.append(sc_id)
        continue

    expanded = []
    for raw_step in sc["steps"]:
        repeat = int(raw_step.get("repeat", 1))
        for i in range(repeat):
            expanded.append(
                {
                    "request": substitute(raw_step["request"], i),
                    "expect_ok": raw_step["expect_ok"],
                    "has_expect_data": "expect_data" in raw_step,
                    "expect_data": substitute(raw_step.get("expect_data"), i),
                    "expect_error_code": raw_step.get("expect_error_code"),
                    "expect_strict_int_fields": raw_step.get("expect_strict_int_fields", []),
                }
            )

    start_ns = time.monotonic_ns()
    for step_idx, step in enumerate(expanded):
        try:
            resp = instance.handle(step["request"])
        except Exception:
            failures.append(
                {
                    "kind": "raised",
                    "task_id": task_id,
                    "scenario": sc_name,
                    "step_index": step_idx,
                    "expected": "response dict",
                    "actual": cap(traceback.format_exc()[-1000:]),
                }
            )
            sc_failed = True
            break

        if not isinstance(resp, dict) or type(resp.get("ok")) is not bool:
            failures.append(
                {
                    "kind": "bad_response",
                    "task_id": task_id,
                    "scenario": sc_name,
                    "step_index": step_idx,
                    "expected": "dict with strict bool 'ok'",
                    "actual": cap(repr(resp)),
                }
            )
            sc_failed = True
            break

        ok = resp["ok"]
        if not ok:
            err = resp.get("error")
            if not isinstance(err, dict) or not isinstance(err.get("code"), str) or not err["code"]:
                failures.append(
                    {
                        "kind": "bad_response",
                        "task_id": task_id,
                        "scenario": sc_name,
                        "step_index": step_idx,
                        "expected": "error dict with non-empty string code",
                        "actual": cap(repr(resp)),
                    }
                )
                sc_failed = True
                break

        if ok != step["expect_ok"]:
            failures.append(
                {
                    "kind": "step_mismatch",
                    "task_id": task_id,
                    "scenario": sc_name,
                    "step_index": step_idx,
                    "expected": cap(f"ok={step['expect_ok']}"),
                    "actual": cap(repr(resp)),
                }
            )
            sc_failed = True
            break

        if step["has_expect_data"] and not equal_strict(resp.get("data"), step["expect_data"]):
            failures.append(
                {
                    "kind": "step_mismatch",
                    "task_id": task_id,
                    "scenario": sc_name,
                    "step_index": step_idx,
                    "expected": cap(json.dumps(step["expect_data"], sort_keys=True)),
                    "actual": cap(repr(resp.get("data"))),
                }
            )
            sc_failed = True
            break

        if step["expect_error_code"] is not None:
            err_obj = resp.get("error")
            actual_code = err_obj.get("code") if isinstance(err_obj, dict) else None
            if actual_code != step["expect_error_code"]:
                failures.append(
                    {
                        "kind": "step_mismatch",
                        "task_id": task_id,
                        "scenario": sc_name,
                        "step_index": step_idx,
                        "expected": cap(f"error.code={step['expect_error_code']}"),
                        "actual": cap(f"error.code={actual_code!r}"),
                    }
                )
                sc_failed = True
                break

        for field_name in step["expect_strict_int_fields"]:
            data = resp.get("data")
            val = data.get(field_name) if isinstance(data, dict) else None
            if type(val) is not int:
                failures.append(
                    {
                        "kind": "step_mismatch",
                        "task_id": task_id,
                        "scenario": sc_name,
                        "step_index": step_idx,
                        "expected": cap(f"{field_name}: strict int"),
                        "actual": cap(f"{field_name}: {type(val).__name__}({val!r})"),
                    }
                )
                sc_failed = True
                break
        if sc_failed:
            break

    elapsed_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
    max_duration_ms = sc.get("max_duration_ms")
    if not sc_failed and max_duration_ms is not None and elapsed_ms > int(max_duration_ms):
        failures.append(
            {
                "kind": "perf_budget",
                "task_id": task_id,
                "scenario": sc_name,
                "step_index": None,
                "expected": f"<= {int(max_duration_ms)}ms",
                "actual": f"{elapsed_ms}ms",
            }
        )
        sc_failed = True

    if not sc_failed and sc.get("run_hook") and hook_fn is not None:
        ctx = HookContext(
            task_id=task_id,
            scenario_name=sc_name,
            hook_args=MappingProxyType(dict(sc.get("hook_args", {}))),
        )
        try:
            violations = hook_fn(instance, ctx)
        except Exception:
            failures.append(
                {
                    "kind": "invariant",
                    "task_id": task_id,
                    "scenario": sc_name,
                    "step_index": None,
                    "expected": "[] (no invariant violations)",
                    "actual": cap(traceback.format_exc()[-1000:]),
                }
            )
            sc_failed = True
        else:
            if not isinstance(violations, list):
                failures.append(
                    {
                        "kind": "invariant",
                        "task_id": task_id,
                        "scenario": sc_name,
                        "step_index": None,
                        "expected": "list of violation dicts",
                        "actual": cap(f"non-list return: {type(violations).__name__}"),
                    }
                )
                sc_failed = True
            elif violations:
                failures.append(
                    {
                        "kind": "invariant",
                        "task_id": task_id,
                        "scenario": sc_name,
                        "step_index": None,
                        "expected": "[]",
                        "actual": cap(repr(violations)),
                    }
                )
                sc_failed = True

    if sc_failed:
        failed_ids.append(sc_id)
    else:
        passed_ids.append(sc_id)

active_total = len(scenarios)
active_passed = len(passed_ids)
passed = active_total > 0 and not failures
write_verdict(passed, active_total, active_passed, failures, passed_ids, failed_ids)
"""


def _natural_sort_key(text: str) -> tuple[tuple[int, int | str], ...]:
    parts = _NATURAL_CHUNK_RE.split(text)
    key: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return tuple(key)


def _cap_utf8(text: str, max_bytes: int = _MAX_FIELD_BYTES) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "..."
    budget = max(0, max_bytes - len(suffix))
    return encoded[:budget].decode("utf-8", errors="ignore") + suffix


def _allowlisted_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _collect_active_scenarios(
    scenarios_dir: Path,
    current_task_id: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    if not scenarios_dir.is_dir():
        return [], []
    files = sorted(scenarios_dir.glob("*.json"), key=lambda p: _natural_sort_key(p.stem))
    cutoff_key = _natural_sort_key(current_task_id)
    all_entries: list[dict[str, Any]] = []
    superseded: set[str] = set()

    for file_path in files:
        if _natural_sort_key(file_path.stem) > cutoff_key:
            continue
        raw = json.loads(file_path.read_text(encoding="utf-8"))
        task_id = str(raw["task_id"])
        for sc in raw["scenarios"]:
            sc_id = f"{task_id}:{sc['name']}"
            for target in sc.get("supersedes", []):
                superseded.add(str(target))
            all_entries.append(
                {
                    "id": sc_id,
                    "task_id": task_id,
                    "name": str(sc["name"]),
                    "steps": list(sc["steps"]),
                    "max_duration_ms": sc.get("max_duration_ms"),
                    "run_hook": bool(sc.get("run_hook", False)),
                    "hook_args": dict(sc.get("hook_args", {})),
                }
            )

    active = [entry for entry in all_entries if entry["id"] not in superseded]
    superseded_ids = sorted(superseded, key=_natural_sort_key)
    return active, superseded_ids


class PythonSubprocessGate:
    """Cumulative black-box acceptance gate executed in an env-scrubbed subprocess."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._defaults = dict(config) if config is not None else {}

    def evaluate(
        self,
        snapshot_path: Path,
        workspace_path: Path,
        task_id: str,
        config: Any,
    ) -> GateResult:
        """Evaluate all active cumulative scenarios through ``task_id``."""
        merged = {**self._defaults, **(dict(config) if isinstance(config, dict) else {})}
        package_name = str(merged["package_name"])
        target = str(merged["target"])
        scenarios_rel = str(merged["scenarios_dir"])
        timeout_seconds = int(merged.get("timeout_seconds", 30))
        invariant_hook = merged.get("invariant_hook")

        scenarios_dir = snapshot_path / scenarios_rel
        active, superseded_ids = _collect_active_scenarios(scenarios_dir, task_id)
        if not active:
            return GateResult(
                passed=False,
                active_total=0,
                active_passed=0,
                failures=(),
                passed_ids=(),
                failed_ids=(),
                superseded_ids=tuple(superseded_ids),
                wall_time_ms=0,
            )

        hook_path_str: str | None = None
        hook_func_name: str | None = None
        if isinstance(invariant_hook, str) and ":" in invariant_hook:
            rel_hook, func_name = invariant_hook.rsplit(":", 1)
            hook_path_str = str((snapshot_path / rel_hook).resolve())
            hook_func_name = func_name

        payload = {
            "workspace_path": str(workspace_path.resolve()),
            "package_name": package_name,
            "target": target,
            "scenarios": active,
            "superseded_ids": superseded_ids,
            "hook_path": hook_path_str,
            "hook_func_name": hook_func_name,
        }

        start_ns = time.monotonic_ns()
        with tempfile.TemporaryDirectory(prefix="agenttrial-gate-") as tmp_dir:
            payload_path = Path(tmp_dir) / "payload.json"
            result_path = Path(tmp_dir) / "verdict.json"
            payload_path.write_text(json.dumps(payload), encoding="utf-8")

            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        _GATE_CHILD_SCRIPT,
                        str(payload_path),
                        str(result_path),
                    ],
                    cwd=str(workspace_path.resolve()),
                    env=_allowlisted_env(),
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                elapsed_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
                failures = tuple(
                    Failure(
                        kind="timeout",
                        task_id=str(sc["task_id"]),
                        scenario=str(sc["name"]),
                        step_index=None,
                        expected=f"<= {timeout_seconds}s",
                        actual=f"gate subprocess timed out after {timeout_seconds}s",
                    )
                    for sc in active
                )
                return GateResult(
                    passed=False,
                    active_total=len(active),
                    active_passed=0,
                    failures=failures,
                    passed_ids=(),
                    failed_ids=tuple(str(sc["id"]) for sc in active),
                    superseded_ids=tuple(superseded_ids),
                    wall_time_ms=elapsed_ms,
                )

            elapsed_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
            if not result_path.is_file():
                tail = (proc.stderr or proc.stdout or "").strip()[-400:]
                actual = f"gate subprocess exited ({proc.returncode}) without verdict"
                if tail:
                    actual = f"{actual}: {tail}"
                capped_actual = _cap_utf8(actual)
                failures = tuple(
                    Failure(
                        kind="crash",
                        task_id=str(sc["task_id"]),
                        scenario=str(sc["name"]),
                        step_index=None,
                        expected="valid gate verdict",
                        actual=capped_actual,
                    )
                    for sc in active
                )
                return GateResult(
                    passed=False,
                    active_total=len(active),
                    active_passed=0,
                    failures=failures,
                    passed_ids=(),
                    failed_ids=tuple(str(sc["id"]) for sc in active),
                    superseded_ids=tuple(superseded_ids),
                    wall_time_ms=elapsed_ms,
                )

            try:
                verdict = json.loads(result_path.read_text(encoding="utf-8"))
                parsed_failures = tuple(
                    Failure(
                        kind=cast(FailureKind, str(item["kind"])),
                        task_id=str(item["task_id"]),
                        scenario=str(item["scenario"]),
                        step_index=item["step_index"],
                        expected=_cap_utf8(str(item["expected"])),
                        actual=_cap_utf8(str(item["actual"])),
                    )
                    for item in verdict["failures"]
                )
                return GateResult(
                    passed=bool(verdict["passed"]) and not parsed_failures,
                    active_total=int(verdict["active_total"]),
                    active_passed=int(verdict["active_passed"]),
                    failures=parsed_failures,
                    passed_ids=tuple(str(x) for x in verdict["passed_ids"]),
                    failed_ids=tuple(str(x) for x in verdict["failed_ids"]),
                    superseded_ids=tuple(str(x) for x in verdict["superseded_ids"]),
                    wall_time_ms=elapsed_ms,
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                capped_actual = _cap_utf8(f"invalid gate verdict: {exc}")
                failures = tuple(
                    Failure(
                        kind="crash",
                        task_id=str(sc["task_id"]),
                        scenario=str(sc["name"]),
                        step_index=None,
                        expected="valid gate verdict",
                        actual=capped_actual,
                    )
                    for sc in active
                )
                return GateResult(
                    passed=False,
                    active_total=len(active),
                    active_passed=0,
                    failures=failures,
                    passed_ids=(),
                    failed_ids=tuple(str(sc["id"]) for sc in active),
                    superseded_ids=tuple(superseded_ids),
                    wall_time_ms=elapsed_ms,
                )
