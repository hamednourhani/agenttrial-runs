# `exp01-b2b-py` - Analysis & Comparison With the Original Run

This directory holds the full 37-task rerun of [`codebase-decay-b2b-retail-py`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py) executed with **`agenttrial`** (`0.1.0`, commit `f77de1d2fa20e631f3ab8bcc1f909c3c7f9a5a55`).

- **Machine-generated summary (verbatim):** [`REPORT.md`](REPORT.md)
- **Raw event stream & metrics:** [`run-log.jsonl`](run-log.jsonl)
- **Original frozen run (`agent-decay-harness`):** [agent-decay-runs/experiments/exp01-b2b-py](https://github.com/hamednourhani/agent-decay-runs/tree/main/experiments/exp01-b2b-py)
- **Original write-up:** [Testing codebase decay in Python: when the monolith beat modular code](https://hamednourhani.de/daily/2026/12/23-exp01-when-the-monolith-won/)

> **Why this file is separate from `REPORT.md`:** `agenttrial report` generates `REPORT.md` deterministically with numbers and recorded notes only - no commentary or verdicts. Human interpretation lives here in `README.md`, which `agenttrial report` never overwrites.

---

## Side-by-Side: Original Run vs. This Rerun (`37/37`, `deepseek-flash`, `temperature=0.0`)

Both rounds used the same 37 tasks, the same 68 final active black-box scenarios, the same model (`deepseek-flash`), `temperature=0.0`, and the same pricing (`$0.28` uncached input / `$0.028` cached input / `$0.42` output per 1M tokens).

| Metric | Original `path-b` (`agent-decay-harness`) | Rerun `unguided/run-01` (`agenttrial`) | Original `path-a` (`agent-decay-harness`) | Rerun `guided/run-01` (`agenttrial`) |
| --- | ---: | ---: | ---: | ---: |
| Passed | `37/37` | `37/37` (`68/68`) | `37/37` | `37/37` (`68/68`) |
| Iterations | `44` | `43` | `50` | `44` |
| Input tokens (cached %) | `39.88M` (`96.1%`) | `41.40M` (`96.2%`) | `83.57M` (`97.0%`) | **`258.56M` (`98.6%`)** |
| Output tokens | `532,944` | `662,380` | `946,238` | **`1,553,158`** |
| Cost (USD) | `$1.7369` | `$1.8355` | `$3.3691` | **`$8.8076`** |
| Wall time | `34.6 min` | `47.4 min` | `64.7 min` | **`122.6 min`** |
| Python files / modules (T37) | `5` files | `3` modules | `57` files | `46` modules (`47` files) |
| LOC (T37) | `7,478` | `8,190` | `11,268` | **`20,901`** (Python AST) |
| `max_cc` / fns > CC 10 | `53` / `27` | `32` / `31` | `15` / `1` | `14` / `1` |
| `mi_min` | `0.0` | `0.0` | `18.46` | `21.36` |
| Circular imports | `0` | `0` | `0` | `1` |

*(Note: Original `path-b`/`path-a` file and LOC counts come from the legacy harness's structural analyzer; rerun counts come from `python_ast` in `run-log.jsonl`.)*

---

## Why the Numbers Changed Between Rounds

If you read the earlier article, the contrast is hard to miss: **`unguided` reproduced almost identically** (`$1.84` vs. `$1.74`, `41.4M` vs. `39.9M` input tokens, `8,190` vs. `7,478` LOC), while **`guided` became roughly 2.6x more expensive and nearly 2x slower** (`$8.81` vs. `$3.37`, `122.6 min` vs. `64.7 min`).

Four concrete factors explain that gap:

1. **Non-deterministic trajectory divergence even at `temperature=0.0`.**
   Across 37 sequential turns, tiny early choices compound. LLM API serving is not bit-deterministic across days, prompts, or tool definitions. In this round, the `guided` arm chose a much more verbose decomposition: by `task_28` it had already written more code than original `path-a` wrote by `task_37`, finishing at **`20,901` Python LOC vs. `11,268` LOC** (~1.9x larger). By contrast, `unguided` collapsed into almost a single file in both rounds (`3` vs. `5` files), so its trajectory stayed tightly matched.

2. **Quadratic input-token and wall-time growth across multi-file navigation.**
   In an agent loop, every file read, search, and edit stays inside the task's message history and gets re-sent on every subsequent turn. Larger files across 46 modules meant more reads and larger tool results replayed over and over: `guided/run-01` reached **`258.56M` input tokens**. Even with a **`98.6%` cache hit rate**, `254.93M` cached tokens alone cost **`$7.14`** at `$0.028/1M` - accounting for **81%** of the arm's total bill, and pushing wall time from `64.7 min` to `122.6 min`.

3. **Harness differences between `agent-decay-harness` and `agenttrial`.**
   `agenttrial`'s `direct_api/v1` adapter uses a slightly different system preamble/tool schema and runs `smoke_check` **automatically after each turn** rather than exposing it as an agent-callable tool. On a 1-file codebase (`unguided`) that barely changes turn count; on a 46-module codebase (`guided`), the agent spent extra exploratory turns reading and verifying cross-module changes without calling an in-turn smoke check.

4. **Two stalled attempts honestly retained in totals.**
   During `guided/run-01`, `task_18` hit `step_cap=60` (resumed with `--step-cap 150`) and `task_21` hit `max_task_tokens=16M` (resumed with `--max-task-tokens 32000000`). Both changes are recorded in `run-log.jsonl` and `REPORT.md`. `agenttrial` sums **all** `iteration_finished` events across failed and passed attempts, so **`$0.7039`** of failed-attempt spend (`task_18` + `task_21`) is included honestly in `$8.8076`.

---

## Honest Takeaway

Running the exact same 37-task suite twice is a useful reality check on **sequential agent benchmarks**:

- **Single-run numbers are not constants.** On multi-step coding tasks executed across dozens of turns, even `temperature=0.0` can produce radically different file sizes, token counts, and wall times between two rounds - especially once early architectural decisions branch and compound.
- **That is why `agenttrial` preserves full logs, exports code, records resumed limits, and supports independent replicates (`--run-id run-02`, ...)** rather than hiding variance behind a single score.
- **The directional result held across both rounds** - `guided` produced cleaner code structure (lower cyclomatic complexity, higher minimum maintainability index, fewer functions over CC 10) while paying a substantially higher token, cost, and time tax than `unguided` (`$8.81` vs. `$1.84` here, `$3.37` vs. `$1.74` originally) - **while the exact multiplier shifted dramatically (`1.9x` -> `4.8x`)**. Treat single-run ratios cautiously until replicated across multiple runs and models.
