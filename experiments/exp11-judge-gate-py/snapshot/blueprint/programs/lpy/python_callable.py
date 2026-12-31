"""Fresh-subprocess ``python_callable`` SmokeCheck adapter."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Literal, cast

from lpy.types import SmokeKind, SmokeResult

PYTHON_CALLABLE_CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["type", "package_name", "target"],
    "properties": {
        "type": {"const": "python_callable"},
        "package_name": {"type": "string", "minLength": 1},
        "target": {"type": "string", "pattern": "^[^:\\s]+:[^:\\s]+$"},
        "expect_method": {"type": ["string", "null"]},
        "timeout_seconds": {"type": "integer", "minimum": 1},
    },
}

_MAX_SUMMARY_BYTES = 512

_SMOKE_CHILD_SCRIPT = """
import ast
import importlib
import json
import sys
import traceback
from pathlib import Path

sys.dont_write_bytecode = True

workspace = Path(sys.argv[1])
package_name = sys.argv[2]
target = sys.argv[3]
expect_method = sys.argv[4]
result_path = Path(sys.argv[5])

def write(passed, kind, summary=""):
    result_path.write_text(
        json.dumps({"passed": passed, "kind": kind, "summary": summary[:2000]}),
        encoding="utf-8",
    )

pkg_dir = workspace / package_name
if not pkg_dir.exists():
    write(False, "boot_runtime", f"package directory missing: {package_name}")
    raise SystemExit(0)

if pkg_dir.is_dir():
    for py_file in sorted(pkg_dir.rglob("*.py")):
        try:
            ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, UnicodeDecodeError, SyntaxError) as exc:
            write(False, "boot_syntax", f"{py_file.relative_to(workspace)}: {exc}")
            raise SystemExit(0)

module_name, func_name = target.split(":", 1)
sys.path.insert(0, str(workspace.resolve()))
try:
    mod = importlib.import_module(module_name)
    factory = getattr(mod, func_name)
    instance = factory()
except Exception:
    write(False, "boot_runtime", traceback.format_exc()[-1000:])
    raise SystemExit(0)

if expect_method and not callable(getattr(instance, expect_method, None)):
    write(False, "missing_method", f"object missing callable method {expect_method!r}")
    raise SystemExit(0)

write(True, "ok", "")
"""


def _cap_utf8(text: str, max_bytes: int = _MAX_SUMMARY_BYTES) -> str:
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


class PythonCallableSmokeCheck:
    """Compile, import, instantiate, and check ``expect_method`` in a fresh subprocess."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._defaults = dict(config) if config is not None else {}

    def check(self, workspace_path: Path, config: Any) -> SmokeResult:
        """Execute the smoke check in an env-scrubbed child Python process."""
        merged = {**self._defaults, **(dict(config) if isinstance(config, dict) else {})}
        package_name = str(merged["package_name"])
        target = str(merged["target"])
        expect_method_raw = merged.get("expect_method", "handle")
        expect_method = "" if expect_method_raw is None else str(expect_method_raw)
        timeout_seconds = int(merged.get("timeout_seconds", 30))

        start_ns = time.monotonic_ns()
        with tempfile.TemporaryDirectory(prefix="agenttrial-smoke-") as tmp_dir:
            result_path = Path(tmp_dir) / "verdict.json"
            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        _SMOKE_CHILD_SCRIPT,
                        str(workspace_path.resolve()),
                        package_name,
                        target,
                        expect_method,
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
                return SmokeResult(
                    passed=False,
                    kind="timeout",
                    summary=_cap_utf8(f"smoke check timed out after {timeout_seconds}s"),
                    wall_time_ms=elapsed_ms,
                )

            elapsed_ms = int((time.monotonic_ns() - start_ns) / 1_000_000)
            if not result_path.is_file():
                tail = (proc.stderr or proc.stdout or "").strip()[-400:]
                summary = f"smoke subprocess exited ({proc.returncode}) without verdict"
                if tail:
                    summary = f"{summary}: {tail}"
                return SmokeResult(
                    passed=False,
                    kind="crash",
                    summary=_cap_utf8(summary),
                    wall_time_ms=elapsed_ms,
                )

            try:
                verdict = json.loads(result_path.read_text(encoding="utf-8"))
                passed = bool(verdict["passed"])
                kind_raw = str(verdict["kind"])
                if kind_raw not in {
                    "ok",
                    "boot_syntax",
                    "boot_runtime",
                    "missing_method",
                    "timeout",
                    "crash",
                }:
                    kind_raw = "crash"
                kind = cast(
                    Literal[
                        "ok",
                        "boot_syntax",
                        "boot_runtime",
                        "missing_method",
                        "timeout",
                        "crash",
                    ],
                    kind_raw,
                )
                summary = _cap_utf8(str(verdict.get("summary", "")))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                return SmokeResult(
                    passed=False,
                    kind="crash",
                    summary=_cap_utf8(f"invalid smoke verdict: {exc}"),
                    wall_time_ms=elapsed_ms,
                )

            return SmokeResult(
                passed=passed,
                kind=cast(SmokeKind, kind),
                summary=summary,
                wall_time_ms=elapsed_ms,
            )
