"""Checks for a program in any language: build it, then drive it with the hidden scenarios.

`python check.py smoke`  builds the program (a copy of the code, so the code folder stays clean).
`python check.py gate`   builds it, then for every active scenario starts a fresh process and
                         speaks JSON lines on its stdin and stdout, comparing strictly.

Standard library only. Settings come from the stage's environment variables, then from the
suite's `settings/system.json`, then from DEFAULTS below:
  BUILD_COMMAND   shell command that builds the program (cwd: a writable copy of the code;
                  $OUT is a fresh folder for build outputs)
  RUN_COMMAND     shell command that starts the built program (gate only; same cwd and $OUT)
  TIMEOUT_SECONDS whole-stage budget (default 120)   STEP_TIMEOUT_SECONDS per reply (default 10)
The same scenario files work for every language. Never reads anything but the workspace folders
the flow mounts: `code`, `checks`, `settings`.
"""

from __future__ import annotations

import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# What this blueprint builds and runs when the suite says nothing else.
DEFAULTS = {
    "BUILD_COMMAND": "node -e \"require('node:module').stripTypeScriptTypes(require('node:fs').readFileSync('src/main.ts','utf8'))\"",
    "RUN_COMMAND": "node src/main.ts",
}

# Every smoke run counts as one check; the report adds them up by name.
SMOKE_USAGE = {"smoke_checks": 1}

MAX_FIELD = 512
MAX_SHOWN = 15
KEEP_ENV = (
    "PATH", "HOME", "LANG", "TMPDIR", "JAVA_HOME", "GOPATH", "GOCACHE", "GOFLAGS",
    "GOTOOLCHAIN", "GRADLE_USER_HOME", "GRADLE_OPTS", "JAVA_TOOL_OPTIONS", "NODE_OPTIONS",
)  # fmt: skip


def workspace() -> Path:
    return Path(os.environ.get("AGENTTRIAL_WORKSPACE", "/workspace"))


def write_result(
    status: str,
    summary: str,
    details: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
) -> None:
    doc: dict[str, Any] = {"status": status, "summary": summary[:1900]}
    if details:
        doc["details"] = details
    if usage:
        doc["usage"] = usage
    out = Path(os.environ.get("AGENTTRIAL_RESULT_DIR", "/result"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")


def write_feedback(name: str, text: str) -> None:
    folder = workspace() / "feedback" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "feedback.md").write_text(text, encoding="utf-8")


def cap(text: str) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= MAX_FIELD:
        return text
    return raw[: MAX_FIELD - 3].decode("utf-8", errors="ignore") + "..."


def natural(text: str) -> tuple[tuple[int, int | str], ...]:
    return tuple(
        (0, int(p)) if p.isdigit() else (1, p) for p in re.split(r"(\d+)", text) if p
    )


def clean_env(out: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    env["OUT"] = out
    return env


# ---- building ------------------------------------------------------------------------


def setting(name: str) -> str:
    """How to build or run the program: the stage env first (an arm may override), then the
    suite's `settings/system.json`, then this blueprint's default."""
    raw = os.environ.get(name, "").strip()
    if raw:
        return raw
    path = workspace() / "settings" / "system.json"
    if path.is_file():
        value = str(json.loads(path.read_text(encoding="utf-8")).get(name, "")).strip()
        if value:
            return value
    return DEFAULTS.get(name, "")


def build(src: Path, out: str, timeout: float) -> tuple[str, str] | None:
    """Run BUILD_COMMAND in `src`. Returns (kind, text) when it fails, else None."""
    command = setting("BUILD_COMMAND")
    if not command:
        return None
    try:
        proc = subprocess.run(
            ["sh", "-c", command], cwd=src, env=clean_env(out), capture_output=True,
            text=True, timeout=timeout, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return "timeout", f"the build used more than {timeout:g}s"
    except OSError as exc:
        return "boot_runtime", f"cannot start the build: {exc}"
    if proc.returncode == 0:
        return None
    text = ((proc.stderr or "") + (proc.stdout or "")).replace(str(src), ".")
    return "boot_syntax", f"build failed (exit {proc.returncode}): {text.strip()[-400:]}"


# ---- scenarios -----------------------------------------------------------------------


def active_scenarios(folder: Path, task: str) -> list[dict[str, Any]]:
    """Scenarios of every task up to `task`, minus those a later scenario supersedes."""
    entries: list[dict[str, Any]] = []
    superseded: set[str] = set()
    cutoff = natural(task)
    for path in sorted(folder.glob("*.json"), key=lambda p: natural(p.stem)):
        if natural(path.stem) > cutoff:
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        for sc in raw["scenarios"]:
            superseded.update(str(t) for t in sc.get("supersedes", []))
            entries.append({**sc, "id": f"{raw['task_id']}:{sc['name']}", "task": raw["task_id"]})
    return [e for e in entries if e["id"] not in superseded]


def fill(value: Any, i: int) -> Any:
    if isinstance(value, str):
        return value.replace("{i}", str(i))
    if isinstance(value, list):
        return [fill(v, i) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, i) for k, v in value.items()}
    return value


def steps_of(sc: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for raw in sc["steps"]:
        for i in range(int(raw.get("repeat", 1))):
            step = {**raw, "request": fill(raw["request"], i)}
            if "expect_data" in raw:
                step["expect_data"] = fill(raw["expect_data"], i)
            out.append(step)
    return out


def same(actual: Any, expected: Any) -> bool:
    """Strict equality: same keys, same JSON types (1 is not 1.0, true is not 1)."""
    if isinstance(expected, dict):
        return (
            isinstance(actual, dict)
            and set(actual) == set(expected)
            and all(same(actual[k], expected[k]) for k in expected)
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(same(a, e) for a, e in zip(actual, expected, strict=True))
        )
    return type(actual) is type(expected) and actual == expected


def failure(kind: str, sc: dict[str, Any], step: int | None, expected: str, actual: str) -> dict:
    return {"kind": kind, "id": sc["id"], "step": step,
            "expected": cap(expected), "actual": cap(actual)}  # fmt: skip


def check_step(sc: dict[str, Any], i: int, step: dict[str, Any], resp: Any) -> dict | None:
    if not isinstance(resp, dict) or type(resp.get("ok")) is not bool:
        return failure("bad_response", sc, i, "object with strict bool 'ok'", repr(resp))
    err = resp.get("error")
    if not resp["ok"] and not (isinstance(err, dict) and isinstance(err.get("code"), str)):
        return failure("bad_response", sc, i, "error object with a string code", repr(resp))
    if resp["ok"] != step["expect_ok"]:
        return failure("step_mismatch", sc, i, f"ok={step['expect_ok']}", repr(resp))
    if "expect_data" in step and not same(resp.get("data"), step["expect_data"]):
        return failure("step_mismatch", sc, i, json.dumps(step["expect_data"], sort_keys=True),
                       repr(resp.get("data")))  # fmt: skip
    code = step.get("expect_error_code")
    if code is not None and (err or {}).get("code") != code:
        return failure("step_mismatch", sc, i, f"error.code={code}",
                       f"error.code={(err or {}).get('code')!r}")  # fmt: skip
    for name in step.get("expect_strict_int_fields", []):
        value = (resp.get("data") or {}).get(name) if isinstance(resp.get("data"), dict) else None
        if type(value) is not int:
            return failure("step_mismatch", sc, i, f"{name}: strict int",
                           f"{name}: {type(value).__name__}({value!r})")  # fmt: skip
    return None


class Session:
    """One running program instance speaking JSON lines."""

    def __init__(self, command: str, cwd: Path, env: dict[str, str]) -> None:
        self.err = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            ["sh", "-c", "exec " + command], cwd=cwd, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.err,
        )  # fmt: skip
        self.buf = b""
        self.sel = selectors.DefaultSelector()
        assert self.proc.stdout is not None
        self.sel.register(self.proc.stdout, selectors.EVENT_READ)

    def ask(self, request: dict[str, Any], timeout: float) -> tuple[str, Any]:
        """Returns ('ok', reply) | ('bad_json', text) | ('timeout', None) | ('exited', code)."""
        assert self.proc.stdin is not None and self.proc.stdout is not None
        try:
            self.proc.stdin.write((json.dumps(request, separators=(",", ":")) + "\n").encode())
            self.proc.stdin.flush()
        except OSError:
            return "exited", self.proc.poll()
        end = time.monotonic() + timeout
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            if left <= 0 or not self.sel.select(left):
                return "timeout", None
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                try:
                    return "exited", self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    return "exited", None
            self.buf += chunk
        line, _, self.buf = self.buf.partition(b"\n")
        try:
            return "ok", json.loads(line.decode("utf-8"))
        except ValueError:
            return "bad_json", line.decode("utf-8", errors="replace")

    def stderr_tail(self) -> str:
        self.err.seek(0)
        return self.err.read()[-300:].decode("utf-8", errors="replace").strip()

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()
            self.proc.wait()
        self.sel.close()
        if self.proc.stdout:
            self.proc.stdout.close()
        self.err.close()


def run_scenario(sc: dict, command: str, cwd: Path, env: dict, step_timeout: float,
                 deadline: float) -> dict | None:  # fmt: skip
    if time.monotonic() >= deadline:
        return failure("timeout", sc, None, "the gate finishes in time", "time budget used up")
    try:
        session = Session(command, cwd, env)
    except OSError as exc:
        return failure("boot_runtime", sc, None, "the program starts", f"cannot start: {exc}")
    started = time.monotonic()
    try:
        for i, step in enumerate(steps_of(sc)):
            state, payload = session.ask(step["request"], step_timeout)
            if state == "timeout":
                return failure("timeout", sc, i, f"a reply within {step_timeout:g}s", "no reply")
            if state == "exited":
                actual = f"exited (code {payload}) before replying: {session.stderr_tail()}"
                return failure("boot_runtime", sc, i, "one JSON reply per request", actual)
            if state == "bad_json":
                return failure("bad_response", sc, i, "one JSON object per line", str(payload))
            found = check_step(sc, i, step, payload)
            if found:
                return found
    finally:
        session.close()
    took = int((time.monotonic() - started) * 1000)
    limit = sc.get("max_duration_ms")
    if limit is not None and took > int(limit):
        return failure("perf_budget", sc, None, f"<= {int(limit)}ms", f"{took}ms")
    return None


def feedback_text(failures: list[dict]) -> str:
    lines = []
    for n, f in enumerate(failures[:MAX_SHOWN], 1):
        step = "-" if f["step"] is None else f["step"]
        lines.append(f"{n}. [{f['kind']}] {f['id']} (step {step})\n"
                     f"   expected: {f['expected']}\n   actual:   {f['actual']}")  # fmt: skip
    if len(failures) > MAX_SHOWN:
        lines.append(f"showing {MAX_SHOWN} of {len(failures)} failures")
    return "\n".join(lines)


# ---- the two modes -------------------------------------------------------------------


def with_copy(timeout: float) -> tuple[tempfile.TemporaryDirectory, Path, str, tuple | None]:
    tmp = tempfile.TemporaryDirectory(prefix="agenttrial-check-")
    src, out = Path(tmp.name) / "src", Path(tmp.name) / "out"
    out.mkdir()
    shutil.copytree(workspace() / "code", src, symlinks=True)
    return tmp, src, str(out), build(src, str(out), timeout)


def smoke() -> None:
    timeout = float(os.environ.get("TIMEOUT_SECONDS", "120") or 120)
    tmp, _, _, problem = with_copy(timeout)
    with tmp:
        if problem is None:
            write_feedback("smoke", "")
            write_result("pass", "smoke check passed", None, SMOKE_USAGE)
            return
    kind, text = problem
    write_feedback("smoke", f"Smoke check failed ({kind}): {text}\nFix it so the program builds.")
    write_result("fail", f"smoke check failed ({kind})", {"kind": kind}, SMOKE_USAGE)


def gate() -> None:
    task = os.environ["AGENTTRIAL_UNIT"]
    timeout = float(os.environ.get("TIMEOUT_SECONDS", "120") or 120)
    step_timeout = float(os.environ.get("STEP_TIMEOUT_SECONDS", "10") or 10)
    active = active_scenarios(workspace() / "checks" / "scenarios", task)
    tmp, src, out, problem = with_copy(timeout)
    failures: list[dict] = []
    with tmp:
        if problem is not None:
            kind, text = problem
            failures = [failure(kind, sc, None, "the program builds", text) for sc in active]
        else:
            env, deadline = clean_env(out), time.monotonic() + timeout
            command = setting("RUN_COMMAND")
            for sc in active:
                found = run_scenario(sc, command, src, env, step_timeout, deadline)
                if found:
                    failures.append(found)
    failed = [f["id"] for f in failures]
    passed = [sc["id"] for sc in active if sc["id"] not in failed]
    ok = bool(active) and not failures
    regressions = sorted({i for i in failed if not i.startswith(f"{task}:")})
    write_feedback("gate", "" if ok else feedback_text(failures))
    write_result(
        "pass" if ok else "fail",
        f"{len(passed)}/{len(active)} active scenarios pass",
        {"active_total": len(active), "failed_ids": failed[:200],
         "regression_ids": regressions[:200],
         "failure_kinds": sorted({f["kind"] for f in failures})},  # fmt: skip
        {"regressions": len(regressions)},  # failed scenarios of earlier tasks, per run
    )


if __name__ == "__main__":
    {"smoke": smoke, "gate": gate}[sys.argv[1]]()
