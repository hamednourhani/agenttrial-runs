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

---

## Visual Charts

Compare this round directly against the original frozen charts in [agent-decay-runs/experiments/exp01-b2b-py](https://github.com/hamednourhani/agent-decay-runs/tree/main/experiments/exp01-b2b-py) and the original article [Testing codebase decay in Python: when the monolith beat modular code](https://hamednourhani.de/daily/2026/12/23-exp01-when-the-monolith-won/).

### Part A - This Round (`agenttrial`: `guided/run-01` vs. `unguided/run-01`)

> **Legend:** Blue = `guided/run-01` | Green = `unguided/run-01`

#### Total Tokens per Task (Millions)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Total Tokens per Task (M) - This Round"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Tokens (M)" 0 --> 39
    line [0.12, 0.3, 0.5, 1.32, 1.35, 1.4, 0.68, 1.82, 1.6, 2.67, 3.44, 2.19, 3.42, 4.24, 3.43, 2.83, 4.76, 11.58, 14.76, 6.12, 35.17, 6.54, 6.8, 19.07, 14.5, 12.59, 1.05, 9.23, 10.7, 17.9, 19.61, 6.94, 7.06, 9.37, 5.21, 7.76, 2.08]
    line [0.03, 0.07, 0.07, 0.08, 0.09, 0.17, 0.23, 0.16, 0.11, 0.27, 0.29, 0.23, 0.25, 0.28, 0.47, 0.57, 0.78, 1.18, 2.13, 0.8, 5.25, 2.98, 0.93, 3.45, 1.4, 1.78, 0.22, 1.17, 2.15, 2.38, 3.95, 1.64, 1.68, 1.26, 0.72, 1.1, 1.73]
```

#### Largest File LOC per Task

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Largest File LOC per Task - This Round"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 8957
    line [126, 169, 227, 321, 413, 531, 729, 894, 1135, 1360, 1580, 1847, 2206, 2630, 2891, 2891, 2891, 2891, 3139, 3655, 3885, 3885, 3885, 3904, 4474, 4696, 4696, 4904, 5181, 5589, 5589, 6038, 6038, 6232, 6278, 6403, 6414]
    line [161, 278, 416, 563, 646, 759, 854, 1030, 1189, 1424, 1674, 1781, 1965, 2212, 2283, 2405, 2700, 3089, 3372, 3774, 4110, 4407, 4674, 4866, 5174, 5324, 5432, 5630, 6045, 6410, 6903, 7143, 7385, 7785, 7872, 7966, 8052]
```

#### Minimum Maintainability Index (`mi_min`) per Task

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Minimum Maintainability Index per Task - This Round"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "MI" 0 --> 59
    line [49.76, 48.27, 46.35, 43.95, 43.95, 42.34, 42.34, 39.05, 39.05, 39.05, 35.12, 35.12, 35.12, 33.41, 32.42, 32.42, 32.42, 32.42, 31.26, 30.58, 30.03, 30.03, 30.03, 30.02, 28.59, 25.49, 25.49, 25.26, 24.36, 21.69, 21.56, 21.56, 21.56, 21.36, 21.36, 21.36, 21.36]
    line [50.7, 39.99, 30.49, 23.67, 21.29, 17.28, 11.66, 6.16, 1.3, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### Part B - Round-to-Round Comparison (`agenttrial` vs. Original `agent-decay-harness`)

#### Cumulative Cost (USD) Across `T01..T37` - All 4 Runs

> **Legend:** Dark Blue = `guided/run-01` (rerun, `$8.81`) | Light Blue = `path-a` (original, `$3.37`) | Dark Green = `unguided/run-01` (rerun, `$1.84`) | Light Green = `path-b` (original, `$1.74`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #93c5fd, #16a34a, #86efac"
---
xychart-beta
    title "Cumulative Cost (USD) - All 4 Runs"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Cost (USD)" 0 --> 10
    line [0.01, 0.027, 0.055, 0.108, 0.162, 0.218, 0.251, 0.329, 0.393, 0.495, 0.618, 0.703, 0.827, 0.978, 1.101, 1.211, 1.377, 1.784, 2.287, 2.5, 3.7, 3.923, 4.155, 4.752, 5.211, 5.61, 5.655, 5.957, 6.305, 6.88, 7.489, 7.723, 7.985, 8.293, 8.474, 8.729, 8.808]
    line [0.01, 0.022, 0.042, 0.066, 0.08, 0.11, 0.132, 0.172, 0.205, 0.241, 0.282, 0.317, 0.355, 0.394, 0.453, 0.534, 0.654, 0.793, 0.92, 0.977, 1.204, 1.447, 1.541, 1.675, 1.801, 1.852, 1.893, 2.008, 2.174, 2.424, 2.765, 2.863, 3.017, 3.089, 3.217, 3.321, 3.369]
    line [0.003, 0.009, 0.015, 0.021, 0.028, 0.039, 0.057, 0.069, 0.078, 0.096, 0.113, 0.127, 0.144, 0.164, 0.187, 0.218, 0.257, 0.311, 0.404, 0.444, 0.648, 0.784, 0.83, 0.953, 1.011, 1.087, 1.1, 1.15, 1.24, 1.333, 1.478, 1.544, 1.622, 1.68, 1.713, 1.759, 1.836]
    line [0.003, 0.007, 0.015, 0.02, 0.027, 0.037, 0.047, 0.062, 0.072, 0.087, 0.11, 0.123, 0.143, 0.164, 0.194, 0.233, 0.271, 0.323, 0.377, 0.415, 0.552, 0.709, 0.763, 0.84, 0.906, 0.971, 1.001, 1.06, 1.14, 1.222, 1.409, 1.48, 1.554, 1.632, 1.655, 1.718, 1.737]
```

#### Total Codebase LOC Across `T01..T37` - Guided Rerun vs. Original `path-a`

> **Legend:** Dark Blue = `guided/run-01` (rerun, `20,901` LOC) | Light Blue = `path-a` (original, `11,268` LOC)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #93c5fd"
---
xychart-beta
    title "Total Codebase LOC - Guided Rerun vs Original path-a"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 23491
    line [472, 684, 1107, 1557, 1830, 2245, 2600, 2949, 3420, 3993, 4772, 5304, 5956, 6916, 7345, 7646, 8210, 8846, 9586, 10791, 11383, 11835, 12269, 12824, 14052, 14398, 14590, 15133, 16121, 17111, 17679, 18684, 19239, 20125, 20391, 20733, 20901]
    line [289, 434, 646, 890, 1022, 1222, 1345, 1621, 1898, 2128, 2567, 2755, 2989, 3370, 3537, 3787, 4207, 4714, 5053, 5562, 5769, 6155, 6515, 6739, 7138, 7255, 7408, 7672, 8259, 8836, 9407, 9795, 10253, 10814, 11024, 11155, 11268]
```

#### Total Wall Time (Minutes) Across Both Rounds

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta
    title "Total Wall Time (min) - All 4 Runs"
    x-axis ["guided (rerun)", "path-a (orig)", "unguided (rerun)", "path-b (orig)"]
    y-axis "Minutes" 0 --> 145
    bar [122.6, 64.7, 47.4, 34.6]
```
