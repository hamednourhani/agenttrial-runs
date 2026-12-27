# `exp02-b2b-compact-py` — Compact B2B Retail Baseline (`unguided` vs. `guided`)

Baseline run on [`codebase-decay-b2b-retail-py-compact`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py-compact) (`23` tasks, `68` active scenarios) using `agenttrial v0.3.0` and `deepseek-flash` (`DeepSeek-V4.1-Flash-1214`, off-peak pricing). Both arms ran sequentially from one frozen snapshot (`7bc629c`), differing only in `guided_v2_guide.md`.

**Artifacts:** [`REPORT.md`](REPORT.md) (verbatim runner output) · [`run-log.jsonl`](run-log.jsonl) (`176` `v2` events) · [`treatments/`](treatments/) · [`code/`](code/) · [`history/`](history/) (git bundles & SHA index)

> **Follow-up added (`2026-12-27`):** See [Late-Decay Model Scaling Study (`@task_17` Fork, `T18..T19`)](#late-decay-model-scaling-study-task_17-fork-t18t19) below for 4 new forked arms comparing `deepseek-flash` (`DeepSeek-V4.1-Flash-1214`) vs. `deepseek-v4-pro` (`DeepSeek-V4-Pro-0813`) under identical `agenttrial v0.4.0` settings (`reasoning_effort=low`, `32k` response cap, `40M` task token cap). Those arms ran **only `task_18..task_19`** (inheriting `task_01..task_17` from the baseline above) and are kept strictly separate from the `T01..T23` baseline tables and charts.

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

---

## Late-Decay Model Scaling Study (`@task_17` Fork, `T18..T19`)

### Why We Ran This
In both `exp01` and `exp02`, the unguided single-file monolith was cheaper and faster than the guided modular codebase — even late in the run when `system.py` passed `5,600+` lines. Every baseline run used one inexpensive model (`deepseek-flash`).

The natural question (**Backlog #6**) is: **does a bigger reasoning model flip that trade-off once the codebase is already large and messy?**

Instead of paying a slow, expensive model to rebuild `task_01..task_17` from scratch, we **forked both existing `exp02` codebases at `task_17`** (monolith `5,665` LOC / `2` files vs. modular `8,220` LOC / `37` files) and ran the hardest cross-cutting wave:
- **`task_18` (Lot Recall):** cuts across orders, lots, dispatch, RMA, receipts, authz, outbox, and replenishment.
- **`task_19` (Multi-Currency FX):** cuts across pricing, orders, credit, POs, receipts, validation, and legacy JSON response shapes.

*(This fork is cryptographically traceable: every new arm's `treatment.json` records `"forked_from"` with the exact `task_17` commit SHA, `run-log.jsonl` records `arm_forked` followed only by `task_18` and `task_19`, and `history/<arm>/run-01.bundle` shares the exact parent commits up to `task_17`. `snapshot/` stays unchanged with all 23 tasks so the gate still checks `task_01..task_17` for regressions.)*

### Experiment Definition

| Field | Value |
| --- | --- |
| **Assumption** | On an already-grown codebase (`task_17`), a larger reasoning model (`deepseek-v4-pro`) might navigate 37+ modules more efficiently than `deepseek-flash` (narrowing or flipping the `guided` penalty) — or handle the 5.6k-LOC monolith even better (widening it). |
| **Goal** | Measure whether switching **only `--model`** changes cost, speed, reliability, or code structure/fitness metrics between `unguided` and `guided` on `T18..T19`. |
| **Design** | **Step 1 (matched Flash controls):** re-run `T18..T19` on `deepseek-flash` with the exact same `agenttrial v0.4.0`, `reasoning_effort=low`, `32k` response cap, and `40M` task token cap we use for Pro. **Step 2 (Pro test):** run the exact same two forks on `deepseek-v4-pro`. All 4 arms ran sequentially (`n=1` each) on Sunday off-peak pricing (`2026-12-27`). |
| **Single variable (Step 1 vs. Step 2)** | `--model` only (`deepseek-flash` → `DeepSeek-V4.1-Flash-1214` vs. `deepseek-v4-pro` → `DeepSeek-V4-Pro-0813`). **Important generation caveat:** `V4-Pro-0813` is an *older* model generation (Aug 2026) than `V4.1-Flash-1214` (Dec 2026). No `V4.1-Pro` was live on run day. |
| **Why Step 1 mattered** | Comparing new Pro arms directly against original `exp02` Flash would have mixed 4 changes at once (model + `reasoning_effort=low` + `v0.4.0` + `32k` cap vs. `16k`). Step 1 isolates the model and gives a **2-sample Flash noise band** (`exp02` original vs. Step 1 re-fork). |
| **What is not counted** | The cost of building `T01..T17` (inherited from `exp02` Flash), hidden cross-feature tests, run-to-run variance on Pro (`n=1`), or future `T20..T23` tasks. |
| **Pre-registered flip rule** | Avoids price-table bias (Pro's cached input is `7.3×` Flash while output is `3.3×`). A flip counts **only** if Pro's `guided / unguided` ratio on **both** input tokens **and** cost repriced on a single price table (Pro off-peak rates for all arms) lands **≥25% outside** the 2-sample Flash band in the same direction. |
| **Result** | **No flip.** All 4 arms passed `60/60` scenarios with `0` stalls, `0` cap hits, `0` truncations, and `0` provider retries (`$1.8263` total off-peak spend). Pro's input ratio (`2.28×`) stayed **inside** the Flash band (`[2.09×, 3.06×]`), and its repriced cost ratio (`1.63×`) fell only **`-10.1%`** below Step 1 Flash (`1.82×`). |

### Arms in Plain English

| Arm | Model (Served Version) | Starting Base (`@task_17`) | Runner / Effort / Response Cap / Task Cap | Role |
| --- | --- | --- | --- | --- |
| `unguided` *(ref)* | `deepseek-flash` (`V4.1-Flash-1214`) | `unguided` (`5,665` LOC, `2` files) | `v0.3.0` / default / `16k` / `20M` | Original `exp02` monolith baseline (`T18..T19` slice) |
| `guided` *(ref)* | `deepseek-flash` (`V4.1-Flash-1214`) | `guided` (`8,220` LOC, `37` files) | `v0.3.0` / default / `16k` / `20M` | Original `exp02` modular baseline (`T18..T19` slice) |
| `f17-flash-low-unguided` | `deepseek-flash` (`V4.1-Flash-1214`) | `unguided` (`4afac0d`) | `v0.4.0` / `low` / `32k` / `40M` | **Step 1a** — matched Flash monolith control |
| `f17-flash-low-guided` | `deepseek-flash` (`V4.1-Flash-1214`) | `guided` (`ad1c18f`) + `guided_v2_guide.md` | `v0.4.0` / `low` / `32k` / `40M` | **Step 1b** — matched Flash modular control |
| `f17-pro-low-unguided` | `deepseek-v4-pro` (`V4-Pro-0813`) | `unguided` (`4afac0d`) | `v0.4.0` / `low` / `32k` / `40M` | **Step 2a** — Pro on the monolith |
| `f17-pro-low-guided` | `deepseek-v4-pro` (`V4-Pro-0813`) | `guided` (`ad1c18f`) + `guided_v2_guide.md` | `v0.4.0` / `low` / `32k` / `40M` | **Step 2b** — Pro on the modular codebase |

### Primary Results (`T18..T19` Only — Not Full 23-Task Totals)

| Arm | Iters (`T18/T19`) | Regs | Truncs | Input (Cached %) | Output (Reason %) | Raw USD | Repriced @ Pro $* | Wall Time | Calls (`R / S / E / W`)† |
| --- | :---: | :---: | :---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `exp02:unguided` *(ref)* | `1 / 2` | `0` | `1` | `9.98M` (`97.8%`) | `87.1k` (`65.4%`) | `$0.1149` | `$0.5340` | `6.43m` | `139` (`63 / 20 / 54 / 0`) |
| `exp02:guided` *(ref)* | `2 / 3` | `1` | `2` | `30.55M` (`98.6%`) | `173.8k` (`65.9%`) | `$0.2593` | `$1.2913` | `12.30m` | `265` (`119 / 25 / 116 / 3`) |
| **`f17-flash-low-unguided`** | **`1 / 1`** | `0` | **`0`** | **`6.42M`** (`97.8%`) | **`65.4k`** (`55.9%`) | **`$0.0793`** | **`$0.3608`** | **`4.74m`** | **`129`** (`57 / 22 / 48 / 0`) |
| **`f17-flash-low-guided`** | **`1 / 1`** | `0` | **`0`** | `13.43M` (`98.5%`) | `118.5k` (`59.8%`) | `$0.1402` | `$0.6552` | `8.27m` | `204` (`82 / 22 / 96 / 2`) |
| **`f17-pro-low-unguided`** | `1 / 2` | **`1`** | `0` | `11.06M` (`97.9%`) | `110.8k` (`69.7%`) | `$0.6104` | `$0.6104` | `26.62m` | `152` (`73 / 25 / 52 / 0`) |
| **`f17-pro-low-guided`** | **`1 / 1`** | `0` | `0` | `25.18M` (`99.2%`) | `157.3k` (`65.4%`) | `$0.9964` | `$0.9964` | `35.97m` | `226` (`100 / 29 / 93 / 2`) |

*\*Single-price-table column applies Pro off-peak rates (`$0.66` uncached / `$0.022` cached / `$1.98` out per 1M) to every arm so cost ratios measure token behavior rather than pricing differences.*  
*†Tool call breakdown: `R` = `read_file`, `S` = `search_files`, `E` = `edit_file`, `W` = `write_file` (remaining calls are `list_files`).*

#### Per-Task Breakdown (`T18` Lot Recall vs. `T19` Multi-Currency FX)

| Arm | `T18` Iters / Reg / Trunc | `T18` In / Out | `T18` Raw USD / Wall | `T19` Iters / Reg / Trunc | `T19` In / Out | `T19` Raw USD / Wall |
| --- | :---: | ---: | ---: | :---: | ---: | ---: |
| `exp02:unguided` *(ref)* | `1 / 0 / 0` | `2.26M / 28.2k` | `$0.0323 / 2.0m` | `2 / 0 / 1` | `7.71M / 58.9k` | `$0.0826 / 4.4m` |
| `exp02:guided` *(ref)* | `2 / 1 / 0` | `10.57M / 62.8k` | `$0.1031 / 4.4m` | `3 / 0 / 2` | `19.98M / 111.0k` | `$0.1562 / 7.9m` |
| `f17-flash-low-unguided` | `1 / 0 / 0` | `1.58M / 22.3k` | `$0.0254 / 1.7m` | `1 / 0 / 0` | `4.84M / 43.2k` | `$0.0538 / 3.1m` |
| `f17-flash-low-guided` | `1 / 0 / 0` | `4.23M / 53.7k` | `$0.0581 / 3.7m` | `1 / 0 / 0` | `9.20M / 64.8k` | `$0.0822 / 4.6m` |
| `f17-pro-low-unguided` | `1 / 0 / 0` | `1.96M / 37.4k` | `$0.1441 / 8.7m` | `2 / 1 / 0` | `9.10M / 73.4k` | `$0.4663 / 17.9m` |
| `f17-pro-low-guided` | `1 / 0 / 0` | `7.40M / 66.9k` | `$0.3515 / 15.2m` | `1 / 0 / 0` | `17.78M / 90.4k` | `$0.6449 / 20.8m` |

### `guided / unguided` Ratios & Pre-Registered Flip Check

| Pair | Input Tokens (`G/U`) | Output Tokens (`G/U`) | Repriced Pro $ (`G/U`) | Raw USD (`G/U`) | Wall (`G/U`) | Calls (`G/U`) | Iters (`G` vs `U`) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `exp02` original Flash *(v0.3.0, def, 16k)* | **`3.06×`** | `2.00×` | **`2.42×`** | `2.26×` | `1.91×` | `1.91×` | `5` vs `3` |
| **Step 1 Flash controls *(v0.4.0, low, 32k)*** | **`2.09×`** | `1.81×` | **`1.82×`** | `1.77×` | `1.75×` | `1.58×` | `2` vs `2` |
| **Step 2 Pro test *(v0.4.0, low, 32k)*** | **`2.28×`** | **`1.42×`** | **`1.63×`** | `1.63×` | **`1.35×`** | `1.49×` | `2` vs `3` |

- **Input-token ratio band (Flash):** `[2.09×, 3.06×]` → **Pro = `2.28×`** *(**inside** the band; `+8.9%` above Step 1 Flash).*
- **Repriced Pro $ ratio band (Flash):** `[1.82×, 2.42×]` → **Pro = `1.63×`** *(only `-10.1%` below Step 1 Flash — short of the `≥25%` flip threshold).*
- **Clean first-try `T18` check:** With `0` regressions on both models, Pro `guided` still paid **`2.44×`** (`$0.3515` vs `$0.1441`) and read **`3.78×`** input tokens — *higher* than Step 1 Flash's **`2.29×`** cost and **`2.68×`** input tokens. The smaller overall `T18..T19` gap (`1.63×` cost, `1.35×` wall) came mostly from Pro `unguided` needing a retry on `T19`.

### Visual Comparison (`@task_17` Fork, `T18..T19`)

> **Reading the charts:** All four charts are horizontal bar charts with exact arm labels on every row (no overlapping x-axis names). Colors distinguish metrics (Blue = repriced USD, Teal = input tokens, Amber = wall time, Purple = net new LOC).

#### Chart A — Repriced `T18..T19` Cost at Pro Off-Peak Rates (USD, Single Price Table)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta horizontal
    title "T18..T19 Cost Repriced at Pro Off-Peak Rates (USD)"
    x-axis ["flash-low unguided", "exp02 unguided", "pro-low unguided", "flash-low guided", "pro-low guided", "exp02 guided"]
    y-axis "USD (at Pro off-peak rates)" 0 --> 1.4
    bar [0.361, 0.534, 0.610, 0.655, 0.996, 1.291]
```

#### Chart B — `T18..T19` Total Input Tokens (Millions)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#0f766e"
---
xychart-beta horizontal
    title "T18..T19 Input Tokens (Millions)"
    x-axis ["flash-low unguided", "exp02 unguided", "pro-low unguided", "flash-low guided", "pro-low guided", "exp02 guided"]
    y-axis "Input Tokens (M)" 0 --> 34
    bar [6.42, 9.98, 11.06, 13.43, 25.18, 30.55]
```

#### Chart C — `T18..T19` Wall Time (Minutes)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#b45309"
---
xychart-beta horizontal
    title "T18..T19 Wall Time (Minutes)"
    x-axis ["flash-low unguided", "exp02 unguided", "flash-low guided", "exp02 guided", "pro-low unguided", "pro-low guided"]
    y-axis "Minutes" 0 --> 40
    bar [4.74, 6.43, 8.27, 12.30, 26.62, 35.97]
```

#### Chart D — Net New Python LOC Added (`T17 → T19`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#6d28d9"
---
xychart-beta horizontal
    title "Net New Python LOC Added During T18..T19"
    x-axis ["pro-low unguided", "flash-low unguided", "exp02 unguided", "pro-low guided", "flash-low guided", "exp02 guided"]
    y-axis "Net LOC Added" 0 --> 1500
    bar [686, 859, 901, 948, 1253, 1351]
```

---

### Full Structural, Fitness & Code-Level Analysis (`T17 → T19`)

This is the core architectural comparison across **all `python_ast` and `baseline_git` fitness metrics** — showing how the bigger model actually shapes code both **without** a guide and **with** a guide, starting from the exact same `task_17` commit.

| Metric | `U` Base (`T17`) | `exp02:U` (`T19`) | `flash-low:U` (`T19`) | **`pro-low:U` (`T19`)** | `G` Base (`T17`) | `exp02:G` (`T19`) | `flash-low:G` (`T19`) | **`pro-low:G` (`T19`)** |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Modules (`.py`)** | `2` | `2` | `2` | **`2`** | `37` | `40` | `39` | **`38`** |
| **Total LOC** | `5,665` | `6,566` | `6,524` | **`6,351`** | `8,220` | `9,571` | `9,473` | **`9,168`** |
| **Net new LOC (`T17→T19`)** | — | `+901` | `+859` | **`+686`** | — | `+1,351` | `+1,253` | **`+948`** |
| **Largest module (LOC)** | `5,648` | `6,549` | `6,507` | **`6,334`** | `1,134` | `1,346` | `1,391` | **`1,313`** |
| **Functions** | `165` | `194` | `191` | **`186`** | `480` | `557` | `552` | **`522`** |
| **Avg / Max function LOC** | `— / 388` | `29.9 / 470` | `30.2 / 434` | **`30.4 / 453`** | `— / 180` | `12.2 / 205` | `12.2 / 204` | **`12.6 / 193`** |
| **`max_cc` / `avg_cc`** | `63 / 5.17` | `68 / 5.12` | `63 / 5.27` | **`64 / 5.24`** | `19 / 2.11` | `19 / 2.13` | `24 / 2.12` | **`23 / 2.15`** |
| **Functions > CC 10** | `16` | `18` | `19` | **`18`** | `3` | `3` | `5` | **`4`** |
| **`mi_avg` / `mi_min`** | `50.0 / 0.0` | `50.0 / 0.0` | `50.0 / 0.0` | **`50.0 / 0.0`** | `55.1 / 16.4` | `55.2 / 12.4` | `54.0 / 11.1` | **`54.8 / 11.2`** |
| **Circular imports** | `0` | `0` | `0` | **`0`** | `1` | `1` | `1` | **`1`** |
| **Duplication ratio** | `5.87%` | `5.00%` | `4.73%` | **`5.15%`** | `3.36%` | `3.33%` | `3.38%` | **`3.36%`** |
| **Max fan-in / fan-out** | `1 / 1` | `1 / 1` | `1 / 1` | **`1 / 1`** | `34 / 33` | `37 / 35` | `36 / 35` | **`35 / 34`** |
| **New files added (`T18–T19`)** | — | none | none | **none** | — | `lot_recall`, `fx`, `money` | `recall`, `pricing` | **`pricing`** |

#### What Changed in the Actual Code — Plain English

1. **Without a guide, the bigger model wrote tighter code — but did *zero* structural cleanup.**
   - `f17-pro-low-unguided` wrote **`-20.1%` less new code** than Step 1 Flash (`+686` vs. `+859` LOC; `-23.9%` vs. original Flash `+901`), keeping `system.py` at `6,334` LOC instead of `6,507`–`6,549`.
   - It still left the codebase in **`2` files** (`system.py` = `99.7%` of all code), never split a single module, kept `mi_min=0.00`, nudged `max_cc` up (`63 → 64`), and had slightly *higher* duplication (`5.15%` vs. `4.73%` Flash-low).
2. **With a guide, the bigger model was the most concise and conservative modularizer.**
   - `f17-pro-low-guided` wrote **`-24.3%` less new code** than Step 1 Flash (`+948` vs. `+1,253` LOC; `-29.8%` vs. original Flash `+1,351`), creating **only `1` new module** (`pricing.py`, `158` LOC, placing recall directly inside `lots.py`), compared with Flash-low's `2` new modules (`recall.py` `292` LOC + `pricing.py` `364` LOC) and original Flash's `3` (`lot_recall.py`, `fx.py`, `money.py`).
   - It still followed the guide cleanly — touching **`9` files on `T18`** and **`12` files on `T19`** plus updating `ARCHITECTURE.md` on both tasks — and ended with the **smallest largest-file (`1,313` LOC)** and **smallest longest-function (`193` LOC)** of any guided arm.
   - It did **not** fix the pre-existing `1` circular import inherited from `task_17`, and duplication stayed flat at `3.36%`.
3. **Why did `max_cc` jump from `19 → 23/24` on *both* `low`-effort guided arms?**
   - Original `exp02:guided` (provider default effort, `5` iters) held `max_cc=19` and only `3` functions over CC 10.
   - Both **`f17-flash-low-guided` (`max_cc=24`, `5` > CC 10)** and **`f17-pro-low-guided` (`max_cc=23`, `4` > CC 10)** drifted slightly up in branching complexity and dropped `mi_min` to `11.1–11.2`.
   - That pattern tracks **`reasoning_effort=low`** (and single-shot edits without retry cleanup), **not** model size — another reason Step 1 matched controls were essential.

### Reliability, Root-Cause & Wire-Log Verification

- **What actually caused `f17-pro-low-unguided`'s `T19 i1` regression (`42/60`, 10 earlier tasks)?**
  - It was a **backward-compatibility schema leak**, *not* corrupted business logic inside the 6.3k-LOC monolith: on `get_po`, Pro added 5 new FX fields (`currency`, `original_total_cost`, `base_currency`, `base_total_cost`, `fx_rate_ppm`) to legacy USD responses, breaking strict dict-equality checks across `task_01..task_18`. It fixed all 18 failures in one retry (`i2: 60/60`).
  - For comparison, `exp02:guided` made the exact same class of mistake on `T18 i1` (`'status': 'ACTIVE'` leaked onto legacy lot dicts, failing `56/58`), while both Flash arms on `T19` failed `FORBIDDEN` vs. `VALIDATION` permission error codes.
- **Wire-log verification (`agenttrial v0.4.0` `--log-http`):**
  - `f17-flash-low-unguided`: `101/101` HTTP `200`, `reasoning_effort="low"`, `max_tokens=32768`, `0` leaks.
  - `f17-flash-low-guided`: `132/132` HTTP `200`, `reasoning_effort="low"`, `max_tokens=32768`, `0` leaks.
  - `f17-pro-low-unguided`: `145/145` HTTP `200`, `reasoning_effort="low"`, `max_tokens=32768`, `0` leaks.
  - `f17-pro-low-guided`: `221/221` HTTP `200`, `reasoning_effort="low"`, `max_tokens=32768`, `0` leaks.
  - Total: **`599/599` verified exchanges**, `0` leaked API keys, `Bearer` tokens, or local paths.

### Key Takeaways (Plain English)
1. **Raising the response cap (`16k → 32k`) + `reasoning_effort=low` was huge for Flash:** It eliminated every truncation (`3 → 0`) and retry (`8 → 4` total iters across `U+G`), cutting Flash cost `-31%` (`unguided`) / `-46%` (`guided`) and compressing `G/U` from `2.42×` to `1.82×` before Pro ever ran.
2. **Older `DeepSeek-V4-Pro-0813` did not flip the monolith win — and lost outright to newer `V4.1-Flash-1214`:** Under identical settings, Pro cost **`7.1×–7.7×` more**, ran **`4.4×–5.6×` slower**, read **`1.7×–1.9×` more input tokens**, and was the only `low`-effort arm to regress.
3. **Bigger model = less code, not better architecture by itself:** Pro wrote **`20%–24%` less new LOC** than Flash on *both* monolith and modular codebases, yet still kept the monolith completely unsplit (`2` files, `mi_min=0.00`) without a guide and left the inherited circular import untouched with a guide.
4. **Even on a larger model, modularity still pays its coordination tax:** Every task touched `9–12` guided files vs. `1` monolith file, driving `2.28×` input tokens, `1.63×` cost, and `1.35×` wall time.

### Provenance & Limits (`@task_17` Fork Arms)

| Field | Value |
| --- | --- |
| **Runner** | `agenttrial v0.4.0` (`9be138a`), `run-log/v2`, `treatment/v3` (`--log-http` enabled) |
| **Fork sources** | `unguided:run-01@task_17` (`4afac0d`) · `guided:run-01@task_17` (`ad1c18f`) |
| **Models (verified `2026-12-27`)** | `deepseek-flash` → `DeepSeek-V4.1-Flash-1214` · `deepseek-v4-pro` → `DeepSeek-V4-Pro-0813` *(older generation)* |
| **Pricing (Sunday off-peak, USD / 1M)** | Flash: `$0.15 / $0.003 / $0.60` · Pro: `$0.66 / $0.022 / $1.98` *(verify against DeepSeek invoice before blog publication)* |
| **Identical limits (all 4 arms)** | `temperature=0.0`, `reasoning_effort=low`, `max_iters=10`, `max_task_tokens=40000000`, `max_response_tokens=32768`, `step_cap=150`, `auto_smoke_retries=3`, `request_timeout=240.0`, `provider_retries=5` |
| **Total spend (`T18..T19`, 4 arms)** | **`$1.8263`** (`$0.2195` Step 1 Flash + `$1.6068` Step 2 Pro), **`1h 16m`** total wall time, `0` stalls, `0` cap hits |
| **Limits** | `n=1` per arm; `V4-Pro-0813` is an older generation than `V4.1-Flash-1214`; `T18..T19` tests late-decay extension only (not greenfield design or `T20..T23`). |
| **Next / Closing** | Closed for `deepseek-v4-pro` (no flip triggered, so we did **not** extend to `T20..T23`). Future frontier-model tests (e.g., Claude Sonnet via OpenRouter) wait on adding explicit `cache_control` / cache-write pricing support in `agenttrial` first so repeated prefixes don't burn uncached input pricing. |
