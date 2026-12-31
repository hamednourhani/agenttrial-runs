# `exp11-judge-gate-py` - smoke test of the `python-dev-judge-gate` blueprint with its suite (5 of 23 tasks)

> [!NOTE]
> Made with agenttrial 1.0.3 and the `python-dev-judge-gate` blueprint (release 0.5.0). One run, one arm. The reports and files here are plain text and need no tool to read.

## What this run is, and is not

**It is a smoke test.** Its purpose was to make sure the new blueprint and its new suite build together and run end to end with a real model. It is not a measurement of how good the judge is, and it must not be read as one.

- **Blueprint:** [`python-dev-judge-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/python-dev-judge-gate). It is the plain Python one-gate blueprint plus a judge stage: after the coding agent and a smoke check, a second model reads the task, the code and a list of the scenarios the gate will test, and says which ones it thinks fail. The judge never gates: whatever it says, the stage passes, and the agent never sees its verdict. The hidden gate decides.
- **Suite:** [`codebase-decay-b2b-retail-py-judge-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py-judge-v1): the 23 compact B2B retail tasks, each with a list of expected scenarios for the judge.
- **We ran only 5 of the 23 tasks (`task_01` to `task_05`), on purpose, to keep the cost small.** The suite still has all 23 tasks. The same run can be resumed later with more tasks; nothing before them reruns.
- **Arm `judged`:** `deepseek-flash` (DeepSeek-V4.1-Flash-1214) is the coder and also the judge, with no guide. Prices used: 0.30 dollars per million uncached input tokens, 0.006 cached, 1.20 output (peak table, checked 2026-12-31).

## Results

| Task | Gate (active scenarios) | Tries | Judge verdict | Judge time |
| --- | --- | ---: | --- | ---: |
| `task_01` | 13/13 pass | 1 | ok, nothing flagged | 23 s |
| `task_02` | 17/17 pass | 1 | ok, nothing flagged | 47 s |
| `task_03` | 20/20 pass | 1 | ok, nothing flagged | 44 s |
| `task_04` | 26/26 pass | 1 | ok, nothing flagged | 85 s |
| `task_05` | 30/30 pass | 1 | **no verdict: the reply was cut at the output limit** | 128 s |

| Cost | Dollars |
| --- | ---: |
| Coding agent (5 tasks) | 0.138 |
| Judge (5 calls) | 0.119 |
| Total | 0.256 |

Full numbers per task are in [`runs/judged/run-01/REPORT.md`](runs/judged/run-01/REPORT.md).

## Findings, stated plainly

1. **The blueprint and the suite work together.** All five tasks built, ran and passed the hidden gate on the first try, and the report has the judge columns (`judge_calls`, `judge_problems`, `judge_unparsed`, `judge_unavailable`, the judge tokens and `judge_cost`).
2. **The judge never found anything, so this run says nothing about whether it can catch a bug.** The gate passed every scenario of every task, and the judge said "ok" every time it gave a verdict. There was no "caught", no "missed" and no "false alarm" to count. A run with a known bug is needed for that.
3. **On `task_05` the judge ran out of room.** It spent all 32,000 output tokens on thinking and produced no verdict. The blueprint recorded this honestly: the stage passed (a judge never gates), the problem was named ("cut at the output limit") and counted as `judge_unparsed: 1`, and nothing was guessed.
4. **The judge's thinking grows with the code.** Its thinking tokens were 5,290, 12,010, 8,675, 18,775 and then the whole 32,000. A judge that reads the whole code base on every task will hit any fixed limit sooner or later. Raising the limit, or giving the judge only the files the task changed, are the options; neither was tried here.
5. **The judge is not cheap.** It cost about 46 percent of the whole run (0.119 of 0.256 dollars), and 0.047 dollars on `task_05` alone.
6. **One run, one model for both roles, five tasks.** These are plumbing facts, not rates. The same model writing and judging the code may also be biased; this run cannot show it either way.

## Files

`arms/judged/treatment.yaml` the settings of the arm, `runs/judged/run-01/` the runner output (`REPORT.md`, `results/`), `code/judged/` the final generated code, `history/judged/run-01.bundle` the git history of the run. The judge's verdict for a task is in `results/tasks/task_NN/judge/` and, in the history, in `judge/verdict.json` at the commit "end of task_NN".

```bash
git clone experiments/exp11-judge-gate-py/history/judged/run-01.bundle restored
git -C restored show $(git -C restored log --format=%h --grep='end of task_05' | head -1):judge/verdict.json
```
