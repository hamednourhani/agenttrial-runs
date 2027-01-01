"""Runs a program a model wrote and returns the one value it printed.

This is defence in depth, not a proof of safety: the stage that calls it runs in a container with no
network and no API key, and on top of that the program is (1) checked before it runs: only a few pure
modules may be imported, and no name that reaches files, processes or the interpreter; (2) run in its
own isolated interpreter with limits on time, memory, output and file size, and an audit hook that
refuses files, processes and sockets; (3) run twice, and refused when the two outputs differ.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile

ALLOWED_MODULES = frozenset({"bisect", "collections", "copy", "datetime", "decimal", "fractions", "functools",
                             "heapq", "itertools", "math", "operator", "re", "statistics", "string"})
_BANNED_NAMES = frozenset({"__import__", "breakpoint", "compile", "delattr", "dir", "eval", "exec", "exit", "getattr",
                           "globals", "input", "locals", "memoryview", "open", "quit", "setattr", "vars"})
_BANNED_ATTRIBUTES = frozenset({"builtins", "modules", "os", "sys", "subprocess", "importlib", "inspect",
                                "attrgetter", "methodcaller", "format_map"})
MAX_PROGRAM_CHARS = 6000
MAX_VALUE_CHARS = 80

# Runs in the child before the program: the program arrives on stdin.
_CHILD = """
import sys, resource
source = sys.stdin.read()
for name, limit in (("RLIMIT_CPU", @SECONDS@), ("RLIMIT_AS", 512 * 1024 * 1024), ("RLIMIT_FSIZE", 0), ("RLIMIT_CORE", 0)):
    resource.setrlimit(getattr(resource, name), (limit, limit))
for module in @MODULES@:
    __import__(module)
code = compile(source, "program", "exec")
def guard(event, args):
    if event == "open" and (args[1] is None or set("wax+") & set(str(args[1]))):
        raise RuntimeError("files are not allowed")
    if event.startswith(("subprocess.", "socket.", "ctypes.", "os.", "shutil.", "signal.", "resource.")):
        raise RuntimeError("not allowed: " + event)
sys.addaudithook(guard)
exec(code, {"__name__": "__main__"})
"""


def refuse_reason(source: str) -> str:
    """"" when the program may run, else why not."""
    if len(source) > MAX_PROGRAM_CHARS:
        return "program_too_long"
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return "program_syntax"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name not in ALLOWED_MODULES for a in node.names):
                return "program_import"
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_MODULES or any(a.name.startswith("_") or a.name in _BANNED_ATTRIBUTES or a.name == "*" for a in node.names):
                return "program_import"
        elif isinstance(node, ast.Name) and (node.id in _BANNED_NAMES or (node.id.startswith("__") and node.id != "__name__")):
            return "program_forbidden_name"
        elif isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in _BANNED_ATTRIBUTES):
            return "program_forbidden_name"
    return ""


def _once(source: str, timeout: int) -> tuple[str | None, str]:
    child = _CHILD.replace("@SECONDS@", str(timeout)).replace("@MODULES@", repr(sorted(ALLOWED_MODULES)))
    with tempfile.TemporaryDirectory() as folder:
        try:
            done = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", child], input=source, capture_output=True,
                                  text=True, timeout=timeout + 2, cwd=folder, env={}, check=False)
        except subprocess.TimeoutExpired:
            return None, "program_timeout"
        except (OSError, UnicodeError):
            return None, "program_failed"
    if done.returncode != 0:
        return None, "program_failed"
    lines = [line.strip() for line in done.stdout[-4000:].splitlines() if line.strip()]
    if not lines or len(lines[-1]) > MAX_VALUE_CHARS:
        return None, "program_no_value"
    return lines[-1], ""


def run_program(source: str, timeout: int) -> tuple[str | None, str]:
    """(value, "") with the last line the program printed, or (None, reason)."""
    reason = refuse_reason(source)
    if reason:
        return None, reason
    first, reason = _once(source, timeout)
    if reason:
        return None, reason
    second, reason = _once(source, timeout)
    if reason or second != first:
        return None, reason or "program_not_deterministic"
    return first, ""
