"""Metrics stage for any language: how big is the code. Never gates. Standard library only."""

from __future__ import annotations

import json
import os
from pathlib import Path

SKIP = {".git", "build", "node_modules", "target", "bin", "obj", ".gradle", "__pycache__"}


def main() -> None:
    ws = Path(os.environ.get("AGENTTRIAL_WORKSPACE", "/workspace"))
    files = lines = 0
    by_ext: dict[str, int] = {}
    for path in sorted((ws / "code").rglob("*")):
        if not path.is_file() or SKIP & set(path.relative_to(ws / "code").parts):
            continue
        files += 1
        by_ext[path.suffix or "(none)"] = by_ext.get(path.suffix or "(none)", 0) + 1
        try:
            lines += len(path.read_text(encoding="utf-8").splitlines())
        except UnicodeDecodeError:
            continue
    details = {"total_files": files, "total_lines": lines, "files_by_extension": by_ext}
    doc = {"status": "pass", "summary": "metrics collected", "details": details}
    out = Path(os.environ.get("AGENTTRIAL_RESULT_DIR", "/result"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")


if __name__ == "__main__":
    main()
