"""Conformance of the mixed puzzle suite: it validates against its blueprint, its templates are numbered and
its settings ask for program mode.

Needs a checkout of `agenttrial-blueprints` next to this repository (or set `AGENTTRIAL_BLUEPRINTS`
to its folder) and the agenttrial environment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from agenttrial.flowio.bundle import validate_suite

ROOT = Path(__file__).resolve().parents[1]
_CATALOG = Path(os.environ.get("AGENTTRIAL_BLUEPRINTS", ROOT.parents[1] / "agenttrial-blueprints"))
BLUEPRINT = _CATALOG / "blueprints" / "arena" / "arena-duel"


def test_the_suite_name_is_its_folder_name() -> None:
    assert f"name: {ROOT.name}\n" in (ROOT / "suite.yaml").read_text(encoding="utf-8")


def test_suite_validates_against_its_blueprint() -> None:
    flow, problems = validate_suite(ROOT, blueprint_dir=BLUEPRINT)
    assert not problems, problems
    assert flow is not None


def test_the_templates_are_numbered_and_say_how_to_be_fair() -> None:
    names = sorted(p.name for p in (ROOT / "templates").glob("*.md"))
    assert names == [f"t{i:02d}.md" for i in range(1, 7)]
    for number, name in enumerate(names, 1):
        text = (ROOT / "templates" / name).read_text(encoding="utf-8")
        assert text.startswith(f"# Template {number}: ") and "Keep it fair:" in text, name


def test_the_settings_ask_for_program_mode_and_six_rounds() -> None:
    settings = json.loads((ROOT / "settings" / "game.json").read_text(encoding="utf-8"))
    assert settings == {"time_limit_seconds": 21600, "max_turns": 6, "answer_mode": "program", "points": {"too_easy": -1, "too_hard": 0}}


def test_ascii_only() -> None:
    for path in ROOT.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            path.read_text(encoding="utf-8").encode("ascii")
