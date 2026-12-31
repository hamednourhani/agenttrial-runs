"""Gate stage: run every active scenario up to this task against the agent's code (black box)."""

from __future__ import annotations

import os
import sys

from common import env_int, jsonable, system_setting, workspace, write_feedback, write_result
from lpy.feedback import FeedbackFormatter
from lpy.python_subprocess import PythonSubprocessGate
from lpy.scrubber import PathScrubber


def main() -> None:
    ws = workspace()
    task_id = os.environ["AGENTTRIAL_UNIT"]
    hook = system_setting("INVARIANT_HOOK") or None
    config = {
        "package_name": system_setting("PACKAGE", "app"),
        "target": system_setting("TARGET", "app:create_system"),
        "scenarios_dir": "scenarios",
        "timeout_seconds": env_int("TIMEOUT_SECONDS", 30),
        "invariant_hook": hook,
    }
    res = PythonSubprocessGate().evaluate(ws / "checks", ws / "code", task_id, config)
    scrubber = PathScrubber(workspace_root=ws / "code", snapshot_root=ws / "checks", home_dir=ws)
    text, capped, truncated = FeedbackFormatter(scrubber).format_failures(res.failures)
    write_feedback(ws / "feedback" / "gate", "" if res.passed else text)
    regressions = sorted({i for i in res.failed_ids if not i.startswith(f"{task_id}:")})
    details = {
        "active_total": res.active_total,
        "active_passed": res.active_passed,
        "failed_ids": list(res.failed_ids)[:200],
        "regression_ids": regressions[:200],
        "failure_kinds": sorted({f.kind for f in res.failures}),
        "feedback_truncated": None
        if truncated is None
        else {"shown": truncated.shown, "total": truncated.total},
        "wall_time_ms": res.wall_time_ms,
    }
    status = "pass" if res.passed else "fail"
    write_result(
        status,
        f"{res.active_passed}/{res.active_total} active scenarios pass",
        jsonable(details),
        {"regressions": len(regressions)},  # failed scenarios of earlier tasks, per run
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
