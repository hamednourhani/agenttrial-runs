"""Metrics stage: size and complexity of the agent's code. Never gates anything."""

from __future__ import annotations

import os
from pathlib import Path

from common import jsonable, workspace, write_result
from lpy.python_ast import PythonAstMetrics


def _totals(root: Path) -> dict[str, int]:
    files = lines = 0
    for path in sorted(root.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            files += 1
            try:
                lines += len(path.read_text(encoding="utf-8").splitlines())
            except UnicodeDecodeError:
                continue
    return {"total_files": files, "total_lines": lines}


def main() -> None:
    code = workspace() / "code"
    config = {}
    if os.environ.get("PACKAGE_ROOT"):
        config["package_root"] = os.environ["PACKAGE_ROOT"]
    res = PythonAstMetrics().collect(code, None, config)
    details = {
        "baseline": _totals(code),
        "python_ast": {
            "available": res.available,
            "values": jsonable(res.values),
            "error": res.error,
        },
    }
    write_result("pass", "metrics collected", details)


if __name__ == "__main__":
    main()
