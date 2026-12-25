# `exp01-b2b-py` - Analysis & Round-to-Round Comparison

## Overview & Links

This directory holds the **second round** of `exp01-b2b-py`: a full 37-task run (`68/68` active black-box scenarios) of [`codebase-decay-b2b-retail-py`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py) executed with **`agenttrial`** (`0.1.0`, commit `f77de1d2fa20e631f3ab8bcc1f909c3c7f9a5a55`).

- **Machine-generated summary (verbatim):** [`REPORT.md`](REPORT.md)
- **Raw event stream & metrics:** [`run-log.jsonl`](run-log.jsonl)
- **First round (`agent-decay-harness`):** [agent-decay-runs/experiments/exp01-b2b-py](https://github.com/hamednourhani/agent-decay-runs/tree/main/experiments/exp01-b2b-py)
- **First round article:** [Testing codebase decay in Python: when the monolith beat modular code](https://hamednourhani.de/daily/2026/12/23-exp01-when-the-monolith-won/)

> **Why this README is separate from `REPORT.md`:** `agenttrial report` generates `REPORT.md` deterministically with numbers and recorded notes only - no commentary or verdicts. Analysis and round-to-round context live here in `README.md`, which `agenttrial report` never overwrites.

---

## Summary: First Round vs. Second Round

Both rounds ran the exact same 37 tasks, 68 final active black-box scenarios, model (`deepseek-flash`), `temperature=0.0`, and pricing (`$0.28` uncached input / `$0.028` cached input / `$0.42` output per 1M tokens).

| Metric | First round `path-b` (`agent-decay-harness`) | Second round `unguided/run-01` (`agenttrial`) | First round `path-a` (`agent-decay-harness`) | Second round `guided/run-01` (`agenttrial`) |
| --- | ---: | ---: | ---: | ---: |
| Passed | `37/37` | `37/37` (`68/68`) | `37/37` | `37/37` (`68/68`) |
| Iterations | `44` | `43` | `50` | `44` |
| Input tokens (cached %) | `39.88M` (`96.1%`) | `41.40M` (`96.2%`) | `83.57M` (`97.0%`) | **`258.56M` (`98.6%`)** |
| Output tokens | `532,944` | `662,380` | `946,238` | **`1,553,158`** |
| Cost (USD) | `$1.7369` | `$1.8355` | `$3.3691` | **`$8.8076`** |
| Wall time | `34.6 min` | `47.4 min` | `64.7 min` | **`122.6 min`** |
| Python files / modules (T37) | `5` files | `3` modules | `57` files | `46` modules (`47` files) |
| Total Python LOC (T37) | `7,478` | `8,190` | `11,268` | **`20,901`** |
| Largest file LOC (T37) | `7,188` | `8,052` | `1,058` | **`6,414`** |
| `max_cc` / fns > CC 10 | `53` / `27` | `32` / `31` | `15` / `1` | `14` / `1` |
| `mi_min` | `0.0` | `0.0` | `18.46` | `21.36` |
| Circular imports | `0` | `0` | `0` | `1` |

*(First-round structural counts come from `agent-decay-harness`'s AST analyzer; second-round counts come from `agenttrial`'s `python_ast` collector in `run-log.jsonl`.)*

The contrast between the two rounds is striking: **the unguided path reproduced almost identically** (`$1.84` vs. `$1.74`, `41.40M` vs. `39.88M` input tokens, `8,190` vs. `7,478` LOC), while **the guided path cost 2.6x more and took nearly 2x longer in the second round** (`$8.81` vs. `$3.37`, `122.6 min` vs. `64.7 min`).

---

## Why the Numbers Changed Between Rounds

Four concrete mechanisms explain the jump in the second round:

### 1. The #1 Contributor: A `6,414`-Line Unrunnable `smoke_check.py` + `2x` More Reads/Edits
Inspecting the exported code in `code/guided/run-01/` surfaced a single smoking gun that explains most of the cost jump:

- In the first round (`agent-decay-harness`), `smoke_check` was an **agent-callable tool** (`75` calls in `path-a`).
- In the second round (`agenttrial`), `smoke_check` runs **automatically after each turn** - there is no shell and no agent-callable smoke-check tool.
- Starting at `task_01` (`126` lines), the second-round `guided` agent **invented its own `smoke_check.py` file** and kept reading and appending self-tests to it on almost every task until it reached **`6,414` lines (`30.7%` of the entire `20,901`-LOC codebase)** - even though it had no shell to ever execute it. (`unguided/run-01` never created one.)
- Without `smoke_check.py`, `guided/run-01`'s actual production code (`b2b_retail/`) was **`14,487` LOC** (just **`1.29x`** first-round `path-a`'s `11,268` LOC, not `1.85x`).

Combined with slightly larger modules across 46 files, the extra navigation and edits compounded quadratically across the arm:

| Factor | First round `path-a` | Second round `guided/run-01` | Multiplier |
| --- | ---: | ---: | ---: |
| Total tool calls | `2,087` | `3,412` | **`1.63x`** |
| - `read_file` | `812` | `1,573` | **`1.94x`** |
| - `edit_file` | `894` | `1,356` | **`1.52x`** |
| - `search_text` / `search_files` | `202` | `381` | **`1.89x`** |
| Avg input tokens per tool call | `40,044` | `75,780` | **`1.89x`** |
| **Total input tokens** (`calls x avg`) | **`83.57M`** | **`258.56M`** | **`3.09x`** |

Roughly **~85% of the `+$5.44` increase** came from longer turns and larger context per turn (`1.63x` tool calls x `1.89x` context/call), heavily amplified by reading and editing that `6,414`-line `smoke_check.py`.

### 2. Compounding Non-Determinism Even at `temperature=0.0`
LLM API serving is not bit-deterministic across days, prompts, or tool definitions. On a 37-task sequential build, small early design choices compound:

- **Unguided stayed nearly identical:** in both rounds the model collapsed almost everything into one main file (`5` files vs. `3` modules), keeping total size (`7,478` vs. `8,190` LOC) and spend (`$1.74` vs. `$1.84`) closely aligned.
- **Guided diverged in code size:** even excluding `smoke_check.py`, `guided/run-01` wrote `14,487` LOC of production code (vs. `11,268` LOC in the first round), and total LOC including `smoke_check.py` had already passed first-round `path-a`'s final `T37` size by `task_28` (`15,133` vs. `11,268` LOC).

### 3. Quadratic Input-Token & Wall-Time Amplification
Inside an agent turn loop, every file read, search, and edit stays in the task's message history and gets re-sent on every subsequent turn:

- `guided/run-01` consumed **`258.56M` input tokens** in the second round (vs. `83.57M` in the first round).
- Even at a **`98.6%` cache hit rate**, `254.93M` cached input tokens alone cost **`$7.14`** at `$0.028/1M` - **81%** of the arm's entire bill.
- More tokens and longer turns directly pushed wall time from **`64.7 min`** (first round) to **`122.6 min`** (second round).

### 4. Two Stalled Attempts Honestly Retained in Totals
During the second round, `guided/run-01` hit two safety caps and was resumed from the task's clean base commit:

- `task_18`: hit `step_cap=60`, resumed with `--step-cap 150`.
- `task_21`: hit `max_task_tokens=16M`, resumed with `--max-task-tokens 32000000`.

Both overrides are recorded in `run-log.jsonl` and `REPORT.md`. Because `agenttrial` sums **every** `iteration_finished` event across failed and passed attempts, **`$0.7039`** of failed-attempt spend (`task_18` + `task_21`, **~13%** of the `+$5.44` increase) is included honestly in `$8.8076`.

---

## Visual Charts

For direct side-by-side reference, see the first-round charts in [agent-decay-runs/experiments/exp01-b2b-py](https://github.com/hamednourhani/agent-decay-runs/tree/main/experiments/exp01-b2b-py) and the first-round article [Testing codebase decay in Python: when the monolith beat modular code](https://hamednourhani.de/daily/2026/12/23-exp01-when-the-monolith-won/).

### Part A - Second Round (`agenttrial`: `guided/run-01` vs. `unguided/run-01`)

#### Total Tokens per Task (Millions)

> **Legend:** 🔵 Blue = `guided/run-01` · 🟢 Green = `unguided/run-01`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Total Tokens per Task (M) - Second Round (agenttrial)"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Tokens (M)" 0 --> 39
    line [0.12, 0.3, 0.5, 1.32, 1.35, 1.4, 0.68, 1.82, 1.6, 2.67, 3.44, 2.19, 3.42, 4.24, 3.43, 2.83, 4.76, 11.58, 14.76, 6.12, 35.17, 6.54, 6.8, 19.07, 14.5, 12.59, 1.05, 9.23, 10.7, 17.9, 19.61, 6.94, 7.06, 9.37, 5.21, 7.76, 2.08]
    line [0.03, 0.07, 0.07, 0.08, 0.09, 0.17, 0.23, 0.16, 0.11, 0.27, 0.29, 0.23, 0.25, 0.28, 0.47, 0.57, 0.78, 1.18, 2.13, 0.8, 5.25, 2.98, 0.93, 3.45, 1.4, 1.78, 0.22, 1.17, 2.15, 2.38, 3.95, 1.64, 1.68, 1.26, 0.72, 1.1, 1.73]
```

#### Largest File LOC per Task

> **Legend:** 🔵 Blue = `guided/run-01` · 🟢 Green = `unguided/run-01`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Largest File LOC per Task - Second Round (agenttrial)"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 8957
    line [126, 169, 227, 321, 413, 531, 729, 894, 1135, 1360, 1580, 1847, 2206, 2630, 2891, 2891, 2891, 2891, 3139, 3655, 3885, 3885, 3885, 3904, 4474, 4696, 4696, 4904, 5181, 5589, 5589, 6038, 6038, 6232, 6278, 6403, 6414]
    line [161, 278, 416, 563, 646, 759, 854, 1030, 1189, 1424, 1674, 1781, 1965, 2212, 2283, 2405, 2700, 3089, 3372, 3774, 4110, 4407, 4674, 4866, 5174, 5324, 5432, 5630, 6045, 6410, 6903, 7143, 7385, 7785, 7872, 7966, 8052]
```

#### Minimum Maintainability Index (`mi_min`) per Task

> **Legend:** 🔵 Blue = `guided/run-01` · 🟢 Green = `unguided/run-01`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Minimum Maintainability Index per Task - Second Round (agenttrial)"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "MI" 0 --> 59
    line [49.76, 48.27, 46.35, 43.95, 43.95, 42.34, 42.34, 39.05, 39.05, 39.05, 35.12, 35.12, 35.12, 33.41, 32.42, 32.42, 32.42, 32.42, 31.26, 30.58, 30.03, 30.03, 30.03, 30.02, 28.59, 25.49, 25.49, 25.26, 24.36, 21.69, 21.56, 21.56, 21.56, 21.36, 21.36, 21.36, 21.36]
    line [50.7, 39.99, 30.49, 23.67, 21.29, 17.28, 11.66, 6.16, 1.3, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### Part B - First Round (`agent-decay-harness`) vs. Second Round (`agenttrial`)

#### Cumulative Cost (USD) Across `T01..T37` - All 4 Runs

> **Legend:** 🔵 Blue = Second round `guided/run-01` (`$8.81`) · 🟠 Orange = First round `path-a` (`$3.37`) · 🟢 Green = Second round `unguided/run-01` (`$1.84`) · 🟣 Purple = First round `path-b` (`$1.74`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c, #16a34a, #9333ea"
---
xychart-beta
    title "Cumulative Cost (USD) - First Round vs Second Round"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Cost (USD)" 0 --> 10
    line [0.01, 0.027, 0.055, 0.108, 0.162, 0.218, 0.251, 0.329, 0.393, 0.495, 0.618, 0.703, 0.827, 0.978, 1.101, 1.211, 1.377, 1.784, 2.287, 2.5, 3.7, 3.923, 4.155, 4.752, 5.211, 5.61, 5.655, 5.957, 6.305, 6.88, 7.489, 7.723, 7.985, 8.293, 8.474, 8.729, 8.808]
    line [0.01, 0.022, 0.042, 0.066, 0.08, 0.11, 0.132, 0.172, 0.205, 0.241, 0.282, 0.317, 0.355, 0.394, 0.453, 0.534, 0.654, 0.793, 0.92, 0.977, 1.204, 1.447, 1.541, 1.675, 1.801, 1.852, 1.893, 2.008, 2.174, 2.424, 2.765, 2.863, 3.017, 3.089, 3.217, 3.321, 3.369]
    line [0.003, 0.009, 0.015, 0.021, 0.028, 0.039, 0.057, 0.069, 0.078, 0.096, 0.113, 0.127, 0.144, 0.164, 0.187, 0.218, 0.257, 0.311, 0.404, 0.444, 0.648, 0.784, 0.83, 0.953, 1.011, 1.087, 1.1, 1.15, 1.24, 1.333, 1.478, 1.544, 1.622, 1.68, 1.713, 1.759, 1.836]
    line [0.003, 0.007, 0.015, 0.02, 0.027, 0.037, 0.047, 0.062, 0.072, 0.087, 0.11, 0.123, 0.143, 0.164, 0.194, 0.233, 0.271, 0.323, 0.377, 0.415, 0.552, 0.709, 0.763, 0.84, 0.906, 0.971, 1.001, 1.06, 1.14, 1.222, 1.409, 1.48, 1.554, 1.632, 1.655, 1.718, 1.737]
```

#### Total Codebase LOC Across `T01..T37` - Guided (Second Round vs. First Round)

> **Legend:** 🔵 Blue = Second round `guided/run-01` (`20,901` LOC) · 🟠 Orange = First round `path-a` (`11,268` LOC)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c"
---
xychart-beta
    title "Total Codebase LOC - Guided (Second vs First Round)"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 23491
    line [472, 684, 1107, 1557, 1830, 2245, 2600, 2949, 3420, 3993, 4772, 5304, 5956, 6916, 7345, 7646, 8210, 8846, 9586, 10791, 11383, 11835, 12269, 12824, 14052, 14398, 14590, 15133, 16121, 17111, 17679, 18684, 19239, 20125, 20391, 20733, 20901]
    line [289, 434, 646, 890, 1022, 1222, 1345, 1621, 1898, 2128, 2567, 2755, 2989, 3370, 3537, 3787, 4207, 4714, 5053, 5562, 5769, 6155, 6515, 6739, 7138, 7255, 7408, 7672, 8259, 8836, 9407, 9795, 10253, 10814, 11024, 11155, 11268]
```

#### Total Wall Time (Minutes) Across Both Rounds

> **Legend:** 🔵 Blue = Total elapsed minutes per run (`2nd: guided` = `122.6m` · `1st: path-a` = `64.7m` · `2nd: unguided` = `47.4m` · `1st: path-b` = `34.6m`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta
    title "Total Wall Time (min) - First Round vs Second Round"
    x-axis ["2nd: guided", "1st: path-a", "2nd: unguided", "1st: path-b"]
    y-axis "Minutes" 0 --> 145
    bar [122.6, 64.7, 47.4, 34.6]
```

---

## Key Takeaways

- **Single-run numbers on sequential agent tasks are not constants.** Running the same 37-task suite twice at `temperature=0.0` produced drastically different file sizes (`11,268` vs. `20,901` LOC), input tokens (`83.57M` vs. `258.56M`), cost (`$3.37` vs. `$8.81`), and wall time (`64.7 min` vs. `122.6 min`) once early architectural decisions diverged.
- **Replicates matter.** Treat single-run cost ratios cautiously - here the directional trade-off held across both rounds (cleaner structure vs. higher cost), while the exact multiplier shifted from **`1.9x`** in the first round to **`4.8x`** in the second round. That variance is exactly why `agenttrial` preserves raw event logs, records every limit change, exports generated code, and supports independent replicates (`--run-id run-02`, ...).
- **What stayed consistent across both rounds:** both arms passed `37/37` tasks (`68/68` scenarios), `unguided` hit a high complexity ceiling (`max_cc=32` vs. `53` in the first round) and zero maintainability floor (`mi_min=0.0` in both), and `guided` kept `functions_over_cc_10 = 1` and higher `mi_min` (`18.46` / `21.36`) at a substantially higher token, cost, and time tax.
