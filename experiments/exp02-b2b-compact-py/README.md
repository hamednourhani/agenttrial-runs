# `exp02-b2b-compact-py` — Compact B2B Retail Baseline (`unguided` vs. `guided`)

> [!NOTE]
> **Version.** This run was made with agenttrial 0.3.0. It cannot be run, resumed or forked with agenttrial 1.0, which refuses it and names this version.
> It can be read, resumed and forked with agenttrial 0.7.0 (or a later 0.7.x patch): `pip install "agenttrial>=0.7,<1"`.
> The reports and files here are plain text and need no tool to read.

Baseline run on [`codebase-decay-b2b-retail-py-compact`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py-compact) (`23` tasks, `68` active scenarios) using `agenttrial v0.3.0` and `deepseek-flash` (`DeepSeek-V4.1-Flash-1214`, off-peak pricing). Both arms ran sequentially from one frozen snapshot (`7bc629c`), differing only in `guided_v2_guide.md`.

**Artifacts:** [`REPORT.md`](REPORT.md) (verbatim runner output) · [`run-log.jsonl`](run-log.jsonl) (`147` `v2` events) · [`treatments/`](treatments/) · [`code/`](code/) · [`history/`](history/) (git bundles & SHA index)

---

## Experiment Brief

### Assumption
With the same `68` active scenarios packed into `23` tasks instead of `37`, modular engineering guidance (`guided_v2_guide.md`, free of stale tool references) will still keep code complexity healthier than `unguided`, while costing more tokens and wall time due to multi-module coordination.

### Goal
Establish a clean, frozen Step 0 baseline — identical runner version, served model version, live off-peak prices, and default `agenttrial v0.3.0` limits — that future backlog experiments can build on.

### Design
- **Arms:** `unguided/run-01` (task prompts only) vs. `guided/run-01` (`--context treatments/guided_v2_guide.md`).
- **Execution:** Sequential (`unguided` first, then `guided`), with a 3-task smoke checkpoint (`task_01..task_03`) before completing `task_04..task_23`.
- **Sample size:** `n=1` per arm — treat results as a single baseline sample, not a statistical winner.
- **Not counted:** Post-run refactoring/cleanup, hidden cross-feature tests, or run-to-run variance.

### Measures
- **Primary outcomes:** External behavior (tasks and active scenarios passed), cost to extend (USD, tokens, iterations, tool calls, wall time), and reliability (regressions, MTTR, cap hits, truncations).
- **Supporting evidence:** `python_ast` and `baseline_git` structure metrics (module count, LOC, largest file, cyclomatic complexity, Maintainability Index, circular imports, duplication).

### Proved Wrong If
For this baseline step, compaction fails if it loses scenario coverage or complexity, or triggers widespread stalls under default limits. *(Evaluating the broader codebase-decay thesis requires larger suites, cross-cutting edits, hidden tests, and repeated runs.)*

### Result
Both arms passed **`23/23` tasks (`68/68` scenarios)** with **`0` stalls** and **`0` limit escalations**.

- **`unguided/run-01`:** `$0.6906`, `40.3 min`, `1` regression (`task_10`), `2` files (`system.py` `7,666` LOC, `max_cc=68`, `mi_min=0.00`).
- **`guided/run-01`:** `$1.2489` (`1.81x`), `66.7 min` (`1.66x`), `2` regressions (`task_10`, `task_18`), `46` `.py` modules (`11,703` LOC, largest `1,366` LOC, `max_cc=19`, `mi_min=11.61`, `1` circular import, `0` `smoke_check.py`).

---

## Results at a Glance (`T01..T23`)

| Metric | `unguided/run-01` | `guided/run-01` | `guided / unguided` |
| --- | ---: | ---: | ---: |
| Tasks / scenarios passed | `23/23` (`68/68`) | `23/23` (`68/68`) | `1.00x` |
| Iterations (total) | `27` | `28` | `1.04x` |
| Regression episodes (MTTR) | `1` (`task_10`) | `2` (`task_10`, `task_18`) | `2.00x` |
| Stalled / resumed attempts | `0` (`$0.00`) | `0` (`$0.00`) | - |
| Cap hits (`token_cap` / `step_cap`) | `0` / `0` | `1` / `1` | - |
| Tool calls (avg input / call) | `934` (`46,830`) | `1,970` (`61,692`) | `2.11x` (`1.32x`) |
| Input tokens (cached %) | `43.74M` (`96.87%`) | `121.53M` (`98.34%`) | `2.78x` |
| Output tokens (reasoning) | `596,757` (`384,103`) | `979,242` (`570,923`) | `1.64x` |
| **Total cost (USD, off-peak)** | **`$0.6906`** | **`$1.2489`** | **`1.81x`** |
| Wall time | `40.3 min` (`2,417s`) | `66.7 min` (`4,005s`) | `1.66x` |
| Files / `.py` modules (`T23`) | `2` / `2` | `47` / `46` | `23.5x` / `23.0x` |
| Total Python LOC (`T23`) | `7,683` | `11,703` | `1.52x` |
| Largest `.py` file (`T23`) | `7,666` (`system.py`) | `1,366` (`replenishment.py`) | `0.18x` |
| Functions / avg fn LOC (`T23`) | `233` / `29.07` | `735` / `11.21` | `3.15x` / `0.39x` |
| `max_cc` / functions > CC 10 | `68` / `22` | `19` / `6` | `0.28x` / `0.27x` |
| `mi_avg` / `mi_min` (`T23`) | `50.00` / `0.00` | `55.10` / `11.61` | - |
| Circular imports (`T23`) | `0` | `1` | - |
| Duplication ratio (`T23`) | `4.55%` | `3.00%` | `0.66x` |
| `smoke_check.py` present | No (`0` LOC) | No (`0` LOC) | - |
| Smoke / provider retries | `0` / `0` | `0` / `0` | - |
| `finish_reason=length` warnings | `1` (`task_19 i1`) | `2` (`task_19 i1`, `i2`) | - |

*Structural metrics come from `agenttrial`'s `python_ast` collector in `run-log.jsonl`; file counts come from `code/<arm>/run-01/`.*

---

## Comparison with `exp01-b2b-py` (Uncompacted 37-Task Suite)

> **Context only, not a direct A/B comparison:** [`exp01-b2b-py`](../exp01-b2b-py/) used a different frozen snapshot (`37` tasks vs. `23`, same `68` active scenarios) and logged costs under older prices (`$0.28` / `$0.028` / `$0.42` per 1M). For an apples-to-apples dollar column below, `exp01` token counts are repriced at `exp02`'s live off-peak rates (`$0.15` / `$0.003` / `$0.60`).

| Comparison | Tasks | Wall Time | Input Tokens | Output Tokens | Stalls | Cost (off-peak)* | Py LOC | `max_cc` / `mi_min` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `exp01 unguided/run-01` | `37` | `47.4 min` | `41.40M` | `662,380` | `0` | `$0.7539` | `8,190` | `32` / `0.00` |
| **`exp02 unguided/run-01`** | `23` | **`40.3 min`** (`-15%`) | `43.74M` (`+6%`) | `596,757` (`-10%`) | `0` | **`$0.6906`** (`-8%`) | `7,683` | `68` / `0.00` |
| `exp01 guided-v2/run-01`† | `37` | `94.3 min` | `202.95M` | `1,330,968` | `2` | `$1.8423` | `14,857` | `13` / `15.81` |
| **`exp02 guided/run-01`**† | `23` | **`66.7 min`** (`-29%`) | **`121.53M`** (`-40%`) | `979,242` (`-26%`) | **`0`** | **`$1.2489`** (`-32%`) | `11,703` | `19` / `11.61` |

*\*`exp01`'s originally recorded totals under old rates were `$1.8355` (`unguided`) and `$6.9871` (`guided-v2`).*  
*†Both `exp01 guided-v2` and `exp02 guided` used the same cleaned `guided_v2_guide.md`.*

- **Meaningfully faster and cheaper for `guided`:** Wall time fell `-29%`, input tokens `-40%`, and off-peak cost `-32%` — with `0` stalls (vs. `2` stalls on `task_31` in `exp01`).
- **Modest savings for `unguided`:** Wall time fell `-15%` and output tokens `-10%`, while total input tokens edged up `+6%` because each compacted task is denser.
- **Complexity stayed high:** Final code reached `7,683` / `11,703` LOC with higher peak complexity (`max_cc` `68` vs. `32` unguided, `19` vs. `13` guided), confirming compaction did not trivialize the suite.

---

## Phase-by-Phase Scaling

| Phase | Arm | Iters / Tool Calls | Input (Cached %) | Output | Cost | Wall Time | Regressions | End Py LOC |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`T01..T08`** | `unguided` | `8` / `190` | `5.69M` (`96.01%`) | `166,966` | `$0.1507` | `9.8m` | `0` | `3,043` |
| | `guided` | `8` / `401` | `14.64M` (`97.66%`) | `279,217` | `$0.2617` | `16.7m` | `0` | `4,641` |
| **`T09..T16`** | `unguided` | `10` / `412` | `20.26M` (`97.00%`) | `232,058` | `$0.2894` | `16.2m` | `1` | `5,271` |
| | `guided` | `9` / `836` | `44.66M` (`98.30%`) | `334,749` | `$0.4465` | `23.4m` | `1` | `7,674` |
| **`T17..T23`** | `unguided` | `9` / `332` | `17.79M` (`97.00%`) | `197,733` | `$0.2506` | `14.3m` | `0` | `7,683` |
| | `guided` | `11` / `733` | `62.24M` (`98.53%`) | `365,276` | `$0.5407` | `26.6m` | `1` | `11,703` |

---

## Key Findings

### 1. Caching Makes Output Tokens the Main Cost Driver

At DeepSeek's live off-peak rates, cached input (`$0.003`/1M) is `50x` cheaper than uncached input (`$0.15`/1M) and `200x` cheaper than output (`$0.60`/1M). Output tokens therefore drove roughly half of each arm's bill — compressing a **`2.78x`** input-token gap down to a **`1.81x`** cost gap.

| Arm | Input Tokens | Cached % | Cached Cost | Uncached Cost | Output Cost | Total Cost | Input Cost *Without* Caching |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `unguided/run-01` | `43.74M` | `96.87%` | `$0.1271` | `$0.2054` | `$0.3581` (`51.9%`) | `$0.6906` | `$6.56` |
| `guided/run-01` | `121.53M` | `98.34%` | `$0.3585` | `$0.3028` | `$0.5875` (`47.0%`) | `$1.2489` | `$18.23` |

### 2. Modularity vs. Coordination Overhead

- **`unguided/run-01`** put `99.8%` of code in one file (`b2b_retail/system.py`, `7,666` LOC). It hit `mi_min=0.00` by `task_04` and peaked at `max_cc=68` (`22` functions > CC 10, longest `470` LOC), with `0` circular imports and `4.55%` duplication. On `task_23`, it touched just **`1` file** (`+117/-0` LOC, `$0.0116`, `50s`).
- **`guided/run-01`** split code across **`46` `.py` modules** plus `ARCHITECTURE.md`, with **zero `smoke_check.py`** (top files: `replenishment.py` `1,366`, `lots.py` `894`, `master_data.py` `486`, `allocation.py` `443`, `po_lifecycle.py` `440`). It held `max_cc=19` (`6` functions > CC 10), `mi_min=11.61`, and `3.00%` duplication, while introducing `1` circular import. On `task_23`, it edited **`32` files** (`+684/-0` LOC, `$0.0947`, `270s`).

### 3. Regressions, Truncations & Soft Cap Hits

- **Regressions (MTTR):** `unguided` hit `1` (`task_10` regressed `task_06`, recovered `i2`, `$0.0723`). `guided` hit `2` (`task_10` regressed `task_06`, `$0.1123`; `task_18` regressed `task_04` & `task_06`, `$0.1031`; both recovered `i2`).
- **Semantic retries:** Both arms retried `task_19` and `task_21`; `unguided` also retried `task_11`.
- **Mid-turn truncations (telemetry gap):** Both arms logged `WARN ... finish_reason=length` on `task_19` (`unguided` `i1`; `guided` `i1` and `i2`, where `i2` emitted `16,384` output tokens and `0` tool calls). Each retried cleanly and passed `60/60`, though `run-log.jsonl` recorded `agent_stop_reason: "completed"` for those turns.
- **Soft cap hits on passing iterations (`guided` only):** `task_19 i3` stopped at `token_cap` (`20.09M` total tokens) and `task_23 i1` stopped at `step_cap` (`190` tool calls), both after completing edits that passed the gate (`60/60` and `68/68`). `task_15 i1` executed `227` tool calls in fewer than `150` turns via parallel tool calls.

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

---

## Run Setup & Provenance

| Field | Value |
| --- | --- |
| **Runner** | `agenttrial v0.3.0` (`9af7c02`), `run-log/v2`, `treatment/v2` |
| **Suite snapshot** | `codebase-decay-b2b-retail-py-compact` @ `7bc629c` (`git_dirty: false`, `sha256: 7bf00e1ab109...`) — full hashes in [`snapshot/provenance.json`](snapshot/provenance.json) |
| **Guided context** | [`treatments/guided/context/001_guided_v2_guide.md`](treatments/guided/context/001_guided_v2_guide.md) (`sha256: 40df1a4a8d70...`) |
| **Model** | `deepseek-flash` → `DeepSeek-V4.1-Flash-1214` (verified on [DeepSeek updates](https://api-docs.deepseek.com/updates), `2026-12-26`; `run-log.jsonl` records only the alias) |
| **Pricing (USD / 1M)** | Off-peak (Sat `2026-12-26`, [DeepSeek pricing](https://api-docs.deepseek.com/quick_start/pricing)): `$0.15` uncached · `$0.003` cached · `$0.60` output *(verify against the DeepSeek bill before publishing exact dollar figures)* |
| **Limits (both arms)** | `temperature=0.0`, `max_iters=10`, `max_task_tokens=20000000`, `step_cap=150`, `auto_smoke_retries=3`, `request_timeout=240.0`, `provider_retries=5` |
| **Cap hits** | `unguided`: none · `guided`: `task_19 i3` (`token_cap`, passed `60/60`), `task_23 i1` (`step_cap`, passed `68/68`) |
