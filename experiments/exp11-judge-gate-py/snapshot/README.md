# codebase-decay-b2b-retail-py-judge-v1

The same tasks and hidden scenarios as [`codebase-decay-b2b-retail-py-compact-v1`](../codebase-decay-b2b-retail-py-compact-v1/), for the blueprint with an LLM judge before the gate. The only addition is `files/expected/`, which the judge reads. A B2B retail supply-chain service that grows over 23 tasks. After every task the gate re-runs the hidden checks of all tasks so far, so you can see whether later work breaks earlier work.

| | |
| --- | --- |
| Tasks | 23 tasks |
| Hidden scenarios | 73 hidden scenarios (68 active) |
| Blueprint | `python-dev-judge-gate` (Python, with a judge that records and never gates) |
| Guides to test as an arm | nine guides in `guides/`, from a guided one to a bloated one |

## Run it

Install [agenttrial](https://github.com/hamednourhani/agenttrial/blob/main/docs/start/install.md), clone the [blueprints](https://github.com/hamednourhani/agenttrial-blueprints) next to this repository, and follow [Run one](../README.md#run-one) in the main README. This suite ships no `stub` arm, so a first real run costs money; to try your machine for free, use the example suite of the blueprint.

## The expected lists

`files/expected/task_XX.md` lists, for each task, the ids of the scenarios the gate will run, for example `task_01:uom_conversions_integral`. Names only: never the hidden inputs or the expected answers. The judge reads the lists of this task and every earlier one. A line `- retired <id>` takes a scenario off the list from that task on, because a later task supersedes it, exactly as the gate does. They were generated from the scenario names in `files/checks/scenarios/` and are not edited by hand, so the judge and the gate always name the same scenarios.

## Notes

- The agent never sees `files/checks/` (the hidden scenarios). They are only mounted for the gate.
- `files/settings/system.json` tells the smoke check and the gate which package and entry point to load.
- `INVARIANT_HOOK` in `files/settings/system.json` names an extra check (`hooks.py:check_ledger_invariants`). It works with the Python blueprint only.
- `agenttrial validate` checks the folder lists only, not the scenario files; the conformance tests in `tests/` run the reference solution against the hidden checks. Run them from this folder: `pytest codebase-decay-b2b-retail-py-compact-v1/tests -v`.
