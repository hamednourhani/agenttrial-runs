# `exp02-b2b-compact-py` - Step 0 Compact-Suite Baseline (`unguided` vs. `guided`)

## Experiment Brief (Backlog Template)

- **Assumption:** On the compacted 23-task B2B retail suite (`codebase-decay-b2b-retail-py-compact`, preserving all 68 active scenarios), modular engineering guidance (`guided_v2_guide.md`, clean of stale tool references) will still keep complexity/maintainability healthier than `unguided`, while costing more tokens and wall time due to multi-module coordination across files.
- **Goal:** Establish the frozen Step 0 baseline on the compact 23-task suite with identical runner version, served model version, official live pricing, and default `agenttrial v0.3.0` limits across both arms so later backlog experiments can build on this baseline.
- **Design:** Two arms under one frozen suite snapshot (`codebase-decay-b2b-retail-py-compact` @ `7bc629cbf3b78e75ba122a41aa5a74acd9b52010`, `git_dirty: false`). Single variable changed: `--context treatments/guided_v2_guide.md` (`sha256: 40df1a4a8d70d6dd9a879a14009b4b4d91265b176ebb455b0a55293c73ccc1c5`, clean of stale `smoke_check` and `search_text` references). Both arms ran sequentially (`unguided/run-01`, then `guided/run-01`) with a 3-task smoke checkpoint (`task_01..task_03`) before completing `task_04..task_23`. Not counted: any post-run cleanup/refactoring, hidden cross-feature tests, or multi-run variance (`n=1` per arm).
- **Measures:** Primary outcomes are external behavior (tasks/scenarios passed), cost to extend (`cost_usd`, tokens, iterations, tool calls, wall time), and reliability (`regression_events`, MTTR, cap hits, truncations). Supporting structural evidence comes from `python_ast` and `baseline_git` (`module_count`, LOC, largest file, `max_cc`, functions > CC 10, `mi_avg`, `mi_min`, `circular_imports`, `duplication_ratio`).
- **Proved wrong if:** (For the underlying decay thesis, see backlog: a small 23-task suite alone does not prove or disprove decay at large scale; that requires larger/longer suites, cross-cutting changes, hidden tests, and repeated runs.) Within this baseline check, the compact suite fails if it loses complexity/scenario coverage or hits widespread stalls under default limits.
- **Result (`n=1` per arm):** Both arms passed `23/23` tasks (`68/68` active scenarios) with `0` stalled/aborted runs and `0` limit escalations. **`unguided/run-01`** cost `$0.6906` (`40.3 min`, `43.74M` input / `596,757` output tokens, `1` regression episode, `0` cap hits) and collapsed into `2` files (`system.py` `7,666` LOC, `max_cc=68`, `mi_min=0.00`). **`guided/run-01`** cost `$1.2489` (`1.81x`, `66.7 min`, `121.53M` input / `979,242` output tokens, `2` regression episodes, `2` soft cap hits on passing final iterations) and split across `46` `.py` modules (`11,703` py LOC, largest `replenishment.py` `1,366` LOC, `max_cc=19`, `mi_min=11.61`, `1` circular import, `0` `smoke_check.py`). Because `n=1` per arm, treat these numbers as a single baseline sample rather than a statistical winner.

---

## Provenance, Pricing & Limits

| Field | Value |
| --- | --- |
| **Experiment ID** | `exp02-b2b-compact-py` |
| **Suite & commit** | `codebase-decay-b2b-retail-py-compact` @ `7bc629cbf3b78e75ba122a41aa5a74acd9b52010` (`git_dirty: false`, `sha256: 7bf00e1ab10937dabd308359381062ca66dc9c9c88cd2bc3d8f8fca92a4ef49b`) |
| **Runner** | `agenttrial v0.3.0` (`9af7c02`), `run-log` schema `2`, `treatment` schema `2` |
| **Model alias -> served version** | `deepseek-flash` -> `DeepSeek-V4.1-Flash-1214` (verified on `https://api-docs.deepseek.com/updates`, checked `2026-12-26`; `run-log.jsonl` records only the alias) |
| **Pricing tier & rates (USD / 1M tokens)** | Off-peak (Saturday `2026-12-26`, verified on `https://api-docs.deepseek.com/quick_start/pricing`): uncached input `$0.15`, cached input `$0.003`, output `$0.60` |
| **Bill check note** | Token-estimated costs below must be compared against the DeepSeek platform bill before citing exact dollar figures publicly. |
| **Limits (identical across both arms)** | `temperature=0.0`, `max_iters=10`, `max_task_tokens=20000000`, `step_cap=150`, `auto_smoke_retries=3`, `request_timeout=240.0`, `provider_retries=5` |
| **Limit hits** | `unguided/run-01`: `0` `token_cap`, `0` `step_cap`. `guided/run-01`: `1` `token_cap` (`task_19 a1 i3`, passed `60/60`), `1` `step_cap` (`task_23 a1 i1`, passed `68/68`). Neither arm stalled or required limit increases. |

> **Non-comparability note vs. `exp01-b2b-py`:** `exp02-b2b-compact-py` (`23` tasks, `68` active scenarios) is a new frozen suite snapshot and is **not directly comparable** to `exp01-b2b-py` (`37` tasks, `68` active scenarios), which also recorded costs under earlier pricing (`$0.28` uncached / `$0.028` cached / `$0.42` output per 1M). For rough context on the Step 0 compaction goal: wall time dropped from `47.4 min` -> `40.3 min` (`-15.0%`) on `unguided` and from `94.3 min` (`guided-v2`) -> `66.7 min` (`-29.3%`) on `guided`; input tokens moved from `41.40M` -> `43.74M` (`+5.7%`) on `unguided` and dropped from `202.95M` -> `121.53M` (`-40.1%`) on `guided`.

- **Machine-generated summary (verbatim):** [`REPORT.md`](REPORT.md)
- **Raw event stream & metrics:** [`run-log.jsonl`](run-log.jsonl) (`147` `run-log/v2` events)
- **Frozen treatments:** [`treatments/`](treatments/) (`unguided/`, `guided/`)
- **Exported final codebases:** [`code/unguided/run-01/`](code/unguided/run-01/) · [`code/guided/run-01/`](code/guided/run-01/)
- **Per-task git history (bundles + SHA index):** [`history/`](history/) ([`unguided/run-01.bundle`](history/unguided/run-01.bundle) · [`guided/run-01.bundle`](history/guided/run-01.bundle) · [`history/README.md`](history/README.md))

---

## Summary Comparison (`T01..T23`)

| Metric | `unguided/run-01` | `guided/run-01` | Ratio (`guided / unguided`) |
| --- | ---: | ---: | ---: |
| Tasks / scenarios passed | `23/23` (`68/68`) | `23/23` (`68/68`) | `1.00x` |
| Iterations (total) | `27` | `28` | `1.04x` |
| Regression episodes (MTTR) | `1` (`task_10`) | `2` (`task_10`, `task_18`) | `2.00x` |
| Stalled / resumed attempts | `0` (`$0.0000`) | `0` (`$0.0000`) | - |
| Cap hits (`token_cap` / `step_cap`) | `0` / `0` | `1` / `1` | - |
| Tool calls (total) | `934` | `1,970` | `2.11x` |
| Avg input tokens / tool call | `46,830` | `61,692` | `1.32x` |
| Input tokens (cached %) | `43.74M` (`96.87%`) | `121.53M` (`98.34%`) | `2.78x` |
| Output tokens (reasoning) | `596,757` (`384,103`) | `979,242` (`570,923`) | `1.64x` |
| **Total cost (USD, off-peak)** | **`$0.6906`** | **`$1.2489`** | **`1.81x`** |
| Wall time | `40.3 min` (`2,417s`) | `66.7 min` (`4,005s`) | `1.66x` |
| Total files / `.py` modules (`T23`) | `2` / `2` | `47` / `46` | `23.5x` / `23.0x` |
| Total Python LOC (`T23`) | `7,683` | `11,703` | `1.52x` |
| Largest `.py` file (`T23`) | `7,666` (`system.py`) | `1,366` (`replenishment.py`) | `0.18x` |
| Functions / avg fn LOC (`T23`) | `233` / `29.07` | `735` / `11.21` | `3.15x` / `0.39x` |
| `max_cc` / functions > CC 10 | `68` / `22` | `19` / `6` | `0.28x` / `0.27x` |
| `mi_avg` / `mi_min` (`T23`) | `50.00` / `0.00` | `55.10` / `11.61` | - |
| Circular imports (`T23`) | `0` | `1` | - |
| Duplication ratio (`T23`) | `4.55%` | `3.00%` | `0.66x` |
| `smoke_check.py` present | No (`0` LOC) | No (`0` LOC) | - |
| Smoke retries / provider retries | `0` / `0` | `0` / `0` | - |
| `finish_reason=length` log warnings | `1` (`task_19 i1`) | `2` (`task_19 i1`, `i2`) | - |

*(All `T23` structural metrics come from `agenttrial`'s `python_ast` collector in `run-log.jsonl`; file counts come from `code/<arm>/run-01/`.)*

---

## Phase-by-Phase Scaling (`T01..T08` -> `T09..T16` -> `T17..T23`)

| Phase | Metric | `unguided/run-01` | `guided/run-01` |
| --- | --- | ---: | ---: |
| **`T01..T08`** | Iters / Tool calls | `8` / `190` | `8` / `401` |
| | Input tokens (cached %) | `5.69M` (`96.01%`) | `14.64M` (`97.66%`) |
| | Output tokens / Cost / Wall | `166,966` / `$0.1507` / `9.8m` | `279,217` / `$0.2617` / `16.7m` |
| | Regressions / End Py LOC | `0` / `3,043` | `0` / `4,641` |
| **`T09..T16`** | Iters / Tool calls | `10` / `412` | `9` / `836` |
| | Input tokens (cached %) | `20.26M` (`97.00%`) | `44.66M` (`98.30%`) |
| | Output tokens / Cost / Wall | `232,058` / `$0.2894` / `16.2m` | `334,749` / `$0.4465` / `23.4m` |
| | Regressions / End Py LOC | `1` / `5,271` | `1` / `7,674` |
| **`T17..T23`** | Iters / Tool calls | `9` / `332` | `11` / `733` |
| | Input tokens (cached %) | `17.79M` (`97.00%`) | `62.24M` (`98.53%`) |
| | Output tokens / Cost / Wall | `197,733` / `$0.2506` / `14.3m` | `365,276` / `$0.5407` / `26.6m` |
| | Regressions / End Py LOC | `0` / `7,683` | `1` / `11,703` |

---

## Key Observations & Anomalies

### 1. Caching Makes Output Tokens the Dominant Cost Driver
Under DeepSeek's live off-peak rates (`$0.15` uncached / `$0.003` cached / `$0.60` output per 1M), cached input is `50x` cheaper than uncached input and `200x` cheaper than output:

| Arm | Total Input | Cached % | Cached Cost | Uncached Cost | Output Cost | Total Cost | Input Cost *Without* Caching |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `unguided/run-01` | `43,739,005` | `96.87%` | `$0.1271` | `$0.2054` | `$0.3581` | `$0.6906` | `$6.56` |
| `guided/run-01` | `121,532,603` | `98.34%` | `$0.3585` | `$0.3028` | `$0.5875` | `$1.2489` | `$18.23` |

Output tokens account for **`51.9%`** of `unguided`'s total bill and **`47.0%`** of `guided`'s total bill. That is why a `2.78x` gap in input tokens translates into only a **`1.81x`** gap in total USD cost (`$1.2489` vs. `$0.6906`).

### 2. Structure vs. Coordination Overhead
- **`unguided/run-01`** placed `99.8%` of code in a single file (`b2b_retail/system.py`, `7,666` of `7,683` LOC; `__init__.py` `17` LOC). It reached `mi_min=0.00` as early as **`task_04`** (compared to `task_10` in the 37-task suite) and climbed to **`max_cc=68`** (`22` functions > CC 10, `max_function_loc=470`), with `0` circular imports and `4.55%` duplication. On `task_23` (the final task), `unguided` touched **`1` file** (`+117 / -0` LOC, `$0.0116`, `50.0s`).
- **`guided/run-01`** created **`46` `.py` modules** plus `ARCHITECTURE.md` (zero `smoke_check.py`; top 5 files: `replenishment.py` `1,366`, `lots.py` `894`, `master_data.py` `486`, `allocation.py` `443`, `po_lifecycle.py` `440`). It kept `max_cc=19`, `6` functions > CC 10, `mi_min=11.61`, and `3.00%` duplication, while introducing **`1` circular import**. On `task_23`, `guided` modified **`32` files** (`+684 / -0` LOC, `$0.0947`, `269.6s`, `190` tool calls, hitting `step_cap`).

### 3. Regressions, Truncations & Soft Cap Hits
- **Regressions (MTTR):**
  - `unguided/run-01`: `task_10` regressed `task_06` (`43/44` -> `44/44` on `i2`, `$0.0723`, `209.9s`).
  - `guided/run-01`: `task_10` regressed `task_06` (`43/44` -> `44/44` on `i2`, `$0.1123`, `319.3s`) and `task_18` regressed `task_04` & `task_06` (`56/58` -> `58/58` on `i2`, `$0.1031`, `261.1s`).
- **Semantic retries:** Both arms retried `task_19` and `task_21`; `unguided` also retried `task_11`.
- **Mid-turn `finish_reason=length` warnings (subtle telemetry gap):** Both arms logged `WARN ... model response truncated (finish_reason=length)` on `task_19` (`unguided`: `i1`; `guided`: `i1` and `i2`, where `i2` emitted `16,384` output tokens and `0` tool calls). Each triggered a `semantic` retry (`58/60`), and both arms subsequently passed `60/60`. Note that `run-log.jsonl` recorded `agent_stop_reason: "completed"` on those truncated turns (the `WARN` appeared only in the CLI log).
- **Soft cap hits on passing iterations (`guided/run-01` only):** `task_19 i3` stopped with `agent_stop_reason="token_cap"` (`20,089,168` total tokens) and `task_23 i1` stopped with `agent_stop_reason="step_cap"` (`190` tool calls, `16.22M` tokens), yet both had completed edits that passed the gate (`60/60` and `68/68`). Also note `task_15 i1` executed `227` tool calls within fewer than `150` model turns (batched tool calls).

---

## Charts (`T01..T23`)

> **Legend (all charts):** 🔵 Blue = `guided/run-01` · 🟢 Green = `unguided/run-01`

### 1. Cumulative Cost (USD, Off-Peak Rates)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Cumulative Cost (USD) - guided vs. unguided"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23"]
    y-axis "Cost (USD)" 0 --> 1.4
    line [0.024, 0.047, 0.066, 0.096, 0.126, 0.159, 0.201, 0.262, 0.304, 0.417, 0.469, 0.502, 0.549, 0.587, 0.654, 0.708, 0.758, 0.862, 1.018, 1.055, 1.095, 1.154, 1.249]
    line [0.012, 0.031, 0.039, 0.052, 0.069, 0.092, 0.115, 0.151, 0.172, 0.245, 0.298, 0.318, 0.355, 0.379, 0.413, 0.44, 0.472, 0.504, 0.587, 0.617, 0.645, 0.679, 0.691]
```

### 2. Total Tokens per Task (Millions, Input + Output)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Total Tokens per Task (M) - guided vs. unguided"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23"]
    y-axis "Tokens (M)" 0 --> 22
    line [0.46, 0.89, 0.93, 2.05, 1.25, 2.04, 3.47, 3.82, 3.26, 13.53, 6.33, 2.54, 5.22, 3.6, 5.91, 4.6, 4.13, 10.63, 20.09, 3.3, 2.44, 5.79, 16.22]
    line [0.12, 0.47, 0.17, 0.36, 0.52, 1.03, 0.88, 2.3, 1.03, 6.76, 3.2, 0.9, 3.64, 1.66, 2.09, 1.22, 1.86, 2.29, 7.77, 1.69, 1.03, 2.65, 0.7]
```

### 3. Total Python LOC Across `T01..T23`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Total Python LOC - guided vs. unguided"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23"]
    y-axis "LOC" 0 --> 13000
    line [1086, 1565, 1997, 2605, 3221, 3518, 3873, 4641, 5166, 5486, 5902, 6291, 6522, 6944, 7223, 7674, 8220, 8972, 9571, 9976, 10373, 11026, 11703]
    line [650, 990, 1265, 1595, 1971, 2218, 2495, 3043, 3413, 3809, 4106, 4342, 4545, 4824, 4987, 5271, 5665, 6077, 6566, 6859, 7064, 7566, 7683]
```

### 4. Largest `.py` File LOC Across `T01..T23`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Largest Python File LOC - guided vs. unguided"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23"]
    y-axis "LOC" 0 --> 8500
    line [241, 387, 380, 420, 496, 512, 614, 670, 670, 752, 775, 843, 844, 871, 884, 899, 1134, 1142, 1346, 1346, 1346, 1355, 1366]
    line [633, 973, 1248, 1578, 1954, 2201, 2478, 3026, 3396, 3792, 4089, 4325, 4528, 4807, 4970, 5254, 5648, 6060, 6549, 6842, 7047, 7549, 7666]
```

### 5. Minimum Maintainability Index (`mi_min`) Across `T01..T23`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Minimum Maintainability Index - guided vs. unguided"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23"]
    y-axis "MI" 0 --> 50
    line [42.1, 34.36, 34.83, 31.88, 28.07, 28.83, 25.24, 22.5, 22.5, 24.81, 23.99, 21.11, 21.09, 21.28, 21.14, 21.49, 16.36, 16.1, 12.41, 12.41, 12.41, 11.98, 11.61]
    line [26.45, 11.95, 2.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### 6. Maximum Cyclomatic Complexity (`max_cc`) Across `T01..T23`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #16a34a"
---
xychart-beta
    title "Maximum Cyclomatic Complexity - guided vs. unguided"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23"]
    y-axis "CC" 0 --> 75
    line [7, 9, 15, 15, 15, 15, 15, 17, 17, 19, 19, 19, 19, 19, 19, 19, 19, 19, 19, 19, 19, 19, 19]
    line [11, 34, 34, 34, 34, 37, 37, 40, 40, 45, 46, 46, 46, 56, 56, 56, 63, 63, 68, 68, 68, 68, 68]
```
