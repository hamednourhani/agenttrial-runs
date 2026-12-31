"""Smoke stage: does the agent package compile, import and boot? Shows nothing about scenarios."""

from __future__ import annotations

import os

from common import env_int, system_setting, workspace, write_feedback, write_result
from lpy.python_callable import PythonCallableSmokeCheck

# Every run counts as one check; the report adds them up by name (smoke_checks).
USAGE = {"smoke_checks": 1}


def main() -> None:
    ws = workspace()
    config = {
        "package_name": system_setting("PACKAGE", "app"),
        "target": system_setting("TARGET", "app:create_system"),
        "expect_method": os.environ.get("EXPECT_METHOD", "handle") or None,
        "timeout_seconds": env_int("TIMEOUT_SECONDS", 30),
    }
    res = PythonCallableSmokeCheck().check(ws / "code", config)
    folder = ws / "feedback" / "smoke"
    if res.passed:
        write_feedback(folder, "")
        write_result(
            "pass",
            "smoke check passed",
            {"kind": res.kind, "wall_time_ms": res.wall_time_ms},
            USAGE,
        )
        return
    text = (
        f"Smoke check failed ({res.kind}): {res.summary}\n"
        "Fix the issue so the package imports and initializes cleanly."
    )
    write_feedback(folder, text)
    write_result(
        "fail",
        f"smoke check failed ({res.kind})",
        {"kind": res.kind, "wall_time_ms": res.wall_time_ms},
        USAGE,
    )


if __name__ == "__main__":
    main()
