# `exp01-b2b-py` - 3-Arm Analysis (`unguided`, `guided`, `guided-v2`)

> [!NOTE]
> **Version.** This run was made with agenttrial 0.1.0. It cannot be run, resumed or forked with agenttrial 1.0, which refuses it and names this version.
> It can be read, resumed and forked with agenttrial 0.7.0 (or a later 0.7.x patch): `pip install "agenttrial>=0.7,<1"`.
> The reports and files here are plain text and need no tool to read.

## Overview & Arms

This directory holds the full 37-task (`68/68` active black-box scenarios) `exp01-b2b-py` experiment of [`codebase-decay-b2b-retail-py`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py), run with **`agenttrial`** against `deepseek-flash` (`temperature=0.0`, pricing `$0.28` uncached input / `$0.028` cached input / `$0.42` output per 1M tokens).

All three arms live together under the same frozen suite snapshot (`sha256: 73d034f721ab66528e4fb3edf97e9c070e645ea7656b06d511f4253f526feba1`, commit `c219352719b7d6474f7ae28432d79c45a985b493`):

| Arm | Treatment / Guide | Schema / Runner | Frozen Description |
| --- | --- | --- | --- |
| **`unguided/run-01`** | No `--context` guide | `v1` (`agenttrial 0.1.0`) | Baseline with task prompts only. |
| **`guided/run-01`** | `path_a_guide.md` (original guide) | `v1` (`agenttrial 0.1.0`) | Original engineering guide (contained legacy `smoke_check` and `search_text` references). |
| **`guided-v2/run-01`** | `guided_v2_guide.md` (cleaned guide) | `v2` (`agenttrial 0.3.0`) | Guided with stale `smoke_check` and `search_text` references removed from guide. |

- **Machine-generated summary (verbatim):** [`REPORT.md`](REPORT.md)
- **Raw event stream & metrics:** [`run-log.jsonl`](run-log.jsonl) (mixed `v1` + `v2` lines, read natively by `agenttrial >= 0.3.0`)
- **Frozen treatments:** [`treatments/`](treatments/) (`unguided/`, `guided/`, `guided-v2/`)
- **Exported final codebases:** [`code/unguided/run-01/`](code/unguided/run-01/) · [`code/guided/run-01/`](code/guided/run-01/) · [`code/guided-v2/run-01/`](code/guided-v2/run-01/)

> **Why this README is separate from `REPORT.md`:** `agenttrial report` generates `REPORT.md` deterministically with raw counts and recorded notes only. Cross-arm analysis, charts, and reasoning live here in `README.md`, which `agenttrial report` never overwrites.

---

## 3-Arm Summary Comparison (`T01..T37`)

| Metric | `unguided/run-01` | `guided/run-01` | `guided-v2/run-01` |
| --- | ---: | ---: | ---: |
| Passed | `37/37` (`68/68`) | `37/37` (`68/68`) | `37/37` (`68/68`) |
| Iterations (all attempts) | `43` | `44` | `42` |
| Regression episodes (MTTR) | `1` (`task_21`) | `3` (`task_08`, `task_18`, `task_21`) | `2` (`task_21`, `task_31`) |
| Stalled / resumed attempts | `0` (`$0.0000`) | `2` (`task_18` a1 + `task_21` a1, `$0.7039`) | `2` (`task_31` a1+a2, `$1.1904`) |
| Tool calls (total) | `1,196` | `3,412` | `2,986` |
| Avg input tokens / tool call | `34,613` | `75,780` | `67,968` |
| Input tokens (cached %) | `41.40M` (`96.18%`) | `258.56M` (`98.59%`) | `202.95M` (`98.54%`) |
| Output tokens (reasoning) | `662,380` (`421,497`) | `1,553,158` (`817,664`) | `1,330,968` (`687,153`) |
| **Total cost (USD)** | **`$1.8355`** | **`$8.8076`** | **`$6.9871`** |
| Cost excluding failed attempts | `$1.8355` | `$8.1037` | `$5.7967` |
| Wall time | `47.4 min` (`2,844s`) | `122.6 min` (`7,358s`) | `94.3 min` (`5,660s`) |
| Total files / `.py` modules (T37) | `3` / `3` | `47` / `46` | `49` / `48` |
| Total Python LOC (T37) | `8,190` | `20,901` (`14,487` excl. `smoke_check.py`) | `14,857` |
| Largest `.py` file (T37) | `8,052` (`system.py`) | `6,414` (`smoke_check.py`) | `1,461` (`purchase_orders.py`) |
| Functions / avg fn LOC (T37) | `241` / `30.91` | `872` / `12.01` | `860` / `11.16` |
| `max_cc` / functions > CC 10 | `32` / `31` | `14` / `1` | `13` / `2` |
| `mi_avg` / `mi_min` (T37) | `54.58` / `0.00` | `58.03` / `21.36` | `57.26` / `15.81` |
| Circular imports (T37) | `0` | `1` | `1` |
| Duplication ratio (T37) | `7.80%` | `3.32%` | `1.89%` |
| Truncations / provider retries | `0` / `0` | `0` / `0` | `0` / `0` |

*(All `T37` structural numbers come from `agenttrial`'s `python_ast` collector in `run-log.jsonl`; total files come from `code/<arm>/run-01/`.)*

---

## Phase-by-Phase Scaling (`T01..T15` -> `T16..T26` -> `T27..T37`)

| Phase | Metric | `unguided/run-01` | `guided/run-01` | `guided-v2/run-01` |
| --- | --- | ---: | ---: | ---: |
| **`T01..T15`** | Iters / Tool calls | `16` / `210` | `16` / `804` | `15` / `560` |
| | Input tokens / Cost / Wall | `2.71M` / `$0.1874` / `7.2m` | `28.13M` / `$1.1006` / `24.6m` | `11.26M` / `$0.5313` / `15.5m` |
| | Regressions / End Py LOC | `0` / `2,405` | `1` / `7,345` | `0` / `4,621` |
| **`T16..T26`** | Iters / Tool calls | `14` / `515` | `16` / `1,501` | `13` / `1,223` |
| | Input tokens / Cost / Wall | `20.95M` / `$0.8991` / `21.2m` | `134.01M` / `$4.5090` / `56.6m` | `85.45M` / `$2.9038` / `38.1m` |
| | Regressions / End Py LOC | `1` / `5,446` | `4` / `14,398` | `2` / `9,914` |
| **`T27..T37`** | Iters / Tool calls | `13` / `471` | `12` / `1,107` | `14` / `1,203` |
| | Input tokens / Cost / Wall | `17.74M` / `$0.7490` / `19.0m` | `96.42M` / `$3.1981` / `41.5m` | `106.24M` / `$3.5520` / `40.8m` |
| | Regressions / End Py LOC | `0` / `8,190` | `0` / `20,901` | `2` / `14,857` |

Throughout `T01..T26`, `guided-v2` ran **36%-52% cheaper than `guided`** (`$3.44` vs. `$5.61` cumulative at `T26`, and `$4.31` vs. `$6.88` at `T30`). Its `T27..T37` spike came almost entirely from **`task_31`** (`$1.7480` across 3 attempts - 25% of `guided-v2`'s total bill).

---

## Analysis: Diffs, Trends & Evidence

### 1. `guided` vs. `unguided` (Modular Guidance vs. Monolith)

**Rationale:** The first two arms test the core hypothesis directly - does giving an AI coding agent a concise engineering guide (`path_a_guide.md`: shallow modules, single error boundary, DRY, living `ARCHITECTURE.md`) pay off over a 37-task sequential build compared to task prompts alone?

- **External behavior:** Both arms passed `37/37` tasks (`68/68` scenarios) with `0` truncations and `0` provider retries.
- **Cost & speed gap:** `guided/run-01` cost **`4.80x`** as much as `unguided/run-01` (`$8.8076` vs. `$1.8355`; `4.41x` excluding failed attempts), consumed **`6.25x`** as many input tokens (`258.56M` vs. `41.40M`), made **`2.85x`** as many tool calls (`3,412` vs. `1,196`), sent **`2.19x`** as many input tokens per call (`75,780` vs. `34,613`), and ran **`2.59x`** longer (`122.6 min` vs. `47.4 min`).
- **Structural trade-off at `T37`:**
  - **`unguided/run-01`** collapsed **`98.3%`** of code into a single file (`b2b_retail/system.py`, `8,052` LOC out of `8,190`), hitting **`max_cc=32`**, **`31` functions > CC 10**, **`mi_min=0.00`** (reached zero as early as `task_10`), and **`7.80%` duplication**, with **`0` circular imports**.
  - **`guided/run-01`** spread production code across `45` modules inside `b2b_retail/` (top production files: `handlers.py` `1,698`, `ledger.py` `1,154`, `lots.py` `1,052`, `replenishment.py` `953`), keeping **`max_cc=14`**, **`1` function > CC 10**, **`mi_min=21.36`**, and **`3.32%` duplication**, while introducing **`1` circular import**.
- **The surprise artifact that prompted `guided-v2`:** Inspecting `code/guided/run-01/` revealed that `guided` had created a **`6,414`-line `smoke_check.py`** (`30.7%` of its `20,901` total LOC) starting on `task_01` (`126` LOC) and kept reading and appending to it on nearly every task - even though `agenttrial`'s `direct_api` environment has no shell to ever execute it. `unguided/run-01` never created one.

### 2. `guided` vs. `guided-v2` (Isolating Stale Guide Tooling)

**Rationale:** `path_a_guide.md` still contained two stale tool references from an earlier runner (`smoke_check` and `search_text`) that do not exist in `agenttrial`'s `direct_api` tool set. To separate the `smoke_check.py` confounder from the *true* cost of modular guidance, we added a controlled third arm (`guided-v2/run-01`) changing **only 2 lines** in `guided_v2_guide.md`:

- **Line 10:** removed ``check wiring with `smoke_check` `` -> `keeping constructors and operation registration consistent when modifying imports or handlers.`
- **Line 68:** replaced ``trace all callers via `search_text` `` -> `trace all callers across the codebase`

The behavioral effect was immediate and complete:
- **`guided/run-01`** grew `smoke_check.py` from `126` LOC (`task_01`) to **`6,414` LOC (`task_37`)**.
- **`guided-v2/run-01`** created **zero** `smoke_check.py` (or any standalone test/verification script) across all `37` tasks. (`b2b_retail/checkpoint.py` is the legitimate B2B state-checkpoint domain module.)

| Factor | `guided/run-01` | `guided-v2/run-01` | Delta (`guided-v2` vs. `guided`) |
| --- | ---: | ---: | ---: |
| Production `.py` LOC (excl. `smoke_check.py`) | `14,487` | `14,857` | `+2.6%` (`+370` LOC) |
| Non-production `smoke_check.py` LOC | `6,414` | `0` | **`-100%`** |
| Largest `.py` file (T37) | `6,414` (`smoke_check.py`) | `1,461` (`purchase_orders.py`) | **`-77.2%`** |
| Total tool calls | `3,412` | `2,986` | **`-12.5%`** |
| - `read_file` | `1,573` | `1,396` | `-11.3%` |
| - `edit_file` | `1,356` | `1,223` | `-9.8%` |
| - `search_files` | `381` | `262` | **`-31.2%`** |
| - `write_file` | `61` | `63` | `+3.3%` |
| - `list_files` | `41` | `42` | `+2.4%` |
| Avg input tokens / tool call | `75,780` | `67,968` | **`-10.3%`** |
| Total input tokens | `258.56M` | `202.95M` | **`-21.5%`** |
| Total cost (incl. failed attempts) | `$8.8076` | `$6.9871` | **`-20.7%` (`-$1.82`)** |
| Cost (passed attempts only) | `$8.1037` | `$5.7967` | **`-28.5%` (`-$2.31`)** |
| Wall time | `122.6 min` | `94.3 min` | **`-23.1%` (`-28.3 min`)** |

**What this proves about the true trade-off:** Removing two stale tool names cleanly eliminated the dead `6,414`-line script while keeping production code size virtually identical (`14,487` vs. `14,857` LOC), `max_cc` comparable (`14` vs. `13`), duplication lower (`3.32%` vs. `1.89%`), and `circular_imports` identical (`1` vs. `1`). Even after removing that confounder, **`guided-v2` still cost `3.81x` as much as `unguided` (`$6.99` vs. `$1.84`; `3.16x` excl. failed attempts), used `4.90x` more input tokens, and took `1.99x` as long** - showing that most of the gap is genuine multi-module coordination overhead across `48` files (top 5: `purchase_orders.py` `1,461`, `handlers.py` `886`, `lots.py` `874`, `read_models.py` `683`, `system.py` `595`).

### 3. Prompt Caching, Quadratic Context Growth & Reliability (MTTR & Stalls)

**Prompt caching verified active across all 3 arms:**

| Arm | Total Input | Cached Input (Hit %) | Cached Cost | Uncached Cost | Output Cost | Total Cost | Input Cost *Without* Caching |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `unguided/run-01` | `41,396,659` | `39,816,446` (`96.18%`) | `$1.11` | `$0.44` | `$0.28` | `$1.8355` | `$11.59` |
| `guided/run-01` | `258,560,557` | `254,927,232` (`98.59%`) | `$7.14` | `$1.02` | `$0.65` | `$8.8076` | `$72.40` |
| `guided-v2/run-01` | `202,953,297` | `199,995,392` (`98.54%`) | `$5.60` | `$0.83` | `$0.56` | `$6.9871` | `$56.83` |

Even at **`98.5%` cache hit rate**, cached input tokens alone accounted for **`81%`** of `guided`'s bill (`$7.14`) and **`80%`** of `guided-v2`'s bill (`$5.60`). Inside a sequential agent loop, every file read and search stays in message history and gets re-billed on every remaining step of that turn.

**Regression episodes (MTTR) and stalled attempts (all retained honestly in totals):**

| Arm | Episode | Start -> End | Iters | Tokens | Cost | Cause / Resume Limit Change |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `unguided/run-01` | `task_21` | `a1 i1` -> `a1 i2` | `2` | `5.25M` | `$0.2039` | Regression fixed in iter 2. |
| `guided/run-01` | `task_08` | `a1 i1` -> `a1 i2` | `2` | `1.82M` | `$0.0781` | Regression fixed in iter 2. |
| `guided/run-01` | `task_18` | `a1 i1` -> `a2 i1` | `2` | `11.58M` | `$0.4066` | `a1` hit `step_cap=60` (`$0.1599`); resumed `step_cap=150`. *(Legacy `v1` log also recorded a phantom HTTP-limit diff on resume; fixed in `v2`.)* |
| `guided/run-01` | `task_21` | `a1 i1` -> `a2 i2` | `4` | `35.17M` | `$1.1996` | `a1` hit `max_task_tokens=16M` (`$0.5440`); resumed `32M`. |
| `guided-v2/run-01` | `task_21` | `a1 i1` -> `a1 i3` | `3` | `16.07M` | `$0.5434` | Regressions on `i1` (`43/44`) & `i2` (`41/44`); resolved `i3` (`44/44`). |
| `guided-v2/run-01` | `task_31` | `a1 i1` -> `a3 i1` | `3` | `55.58M` | `$1.7480` | `a1` hit `max_task_tokens=16M` (`59/60`, `$0.5059`); resumed `32M`. `a2` hit `step_cap=150` (`57/60`, `$0.6845`); resumed `48M` & `step_cap=250`. `a3` passed `60/60` (`$0.5576`). *(Clean `v2` resume diffs only.)* |

In this single replicate per arm, **neither guided arm reduced regression episodes or MTTR cost**: `unguided` had `1` episode (`$0.20`, `0` stalls), `guided` had `3` (`$1.68`, `2` stalled attempts), and `guided-v2` had `2` (`$2.29`, `2` stalled attempts). Both guided arms needed higher caps on late cross-cutting tasks (`task_18`/`task_21`/`task_31`), whereas `unguided` stayed within initial defaults throughout.

---

## Visual Diagrams (All 3 Arms)

> **Consistent line palette:** 🔵 Blue = `guided/run-01` · 🟠 Orange = `guided-v2/run-01` · 🟢 Green = `unguided/run-01`

### 1. Cumulative Cost (USD) Across `T01..T37`

> **Legend:** 🔵 Blue = `guided/run-01` (`$8.81`) · 🟠 Orange = `guided-v2/run-01` (`$6.99`) · 🟢 Green = `unguided/run-01` (`$1.84`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c, #16a34a"
---
xychart-beta
    title "Cumulative Cost (USD) - All 3 Arms"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Cost (USD)" 0 --> 10
    line [0.01, 0.027, 0.055, 0.108, 0.162, 0.218, 0.251, 0.329, 0.393, 0.495, 0.618, 0.703, 0.827, 0.978, 1.101, 1.211, 1.377, 1.784, 2.287, 2.5, 3.7, 3.923, 4.155, 4.752, 5.211, 5.61, 5.655, 5.957, 6.305, 6.88, 7.489, 7.723, 7.985, 8.293, 8.474, 8.729, 8.808]
    line [0.008, 0.019, 0.034, 0.056, 0.077, 0.109, 0.146, 0.177, 0.197, 0.225, 0.285, 0.347, 0.426, 0.479, 0.531, 0.645, 0.779, 0.968, 1.243, 1.37, 1.914, 2.282, 2.431, 2.934, 3.203, 3.435, 3.475, 3.649, 3.929, 4.306, 6.054, 6.15, 6.319, 6.49, 6.661, 6.913, 6.987]
    line [0.003, 0.009, 0.015, 0.021, 0.028, 0.039, 0.057, 0.069, 0.078, 0.096, 0.113, 0.127, 0.144, 0.164, 0.187, 0.218, 0.257, 0.311, 0.404, 0.444, 0.648, 0.784, 0.83, 0.953, 1.011, 1.087, 1.1, 1.15, 1.24, 1.333, 1.478, 1.544, 1.622, 1.68, 1.713, 1.759, 1.836]
```

### 2. Total Tokens per Task (Millions)

> **Legend:** 🔵 Blue = `guided/run-01` · 🟠 Orange = `guided-v2/run-01` · 🟢 Green = `unguided/run-01`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c, #16a34a"
---
xychart-beta
    title "Total Tokens per Task (M) - All 3 Arms"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "Tokens (M)" 0 --> 60
    line [0.12, 0.3, 0.5, 1.32, 1.35, 1.4, 0.68, 1.82, 1.6, 2.67, 3.44, 2.19, 3.42, 4.24, 3.43, 2.83, 4.76, 11.58, 14.76, 6.12, 35.17, 6.54, 6.8, 19.07, 14.5, 12.59, 1.05, 9.23, 10.7, 17.9, 19.61, 6.94, 7.06, 9.37, 5.21, 7.76, 2.08]
    line [0.09, 0.16, 0.19, 0.43, 0.4, 0.76, 0.85, 0.6, 0.36, 0.5, 1.45, 1.6, 1.89, 1.04, 1.2, 3.2, 3.31, 5.13, 8.35, 3.3, 16.07, 11.45, 4.19, 16.1, 8.15, 6.71, 0.87, 4.99, 8.37, 11.57, 55.58, 2.5, 4.04, 4.61, 4.8, 7.64, 1.82]
    line [0.03, 0.07, 0.07, 0.08, 0.09, 0.17, 0.23, 0.16, 0.11, 0.27, 0.29, 0.23, 0.25, 0.28, 0.47, 0.57, 0.78, 1.18, 2.13, 0.8, 5.25, 2.98, 0.93, 3.45, 1.4, 1.78, 0.22, 1.17, 2.15, 2.38, 3.95, 1.64, 1.68, 1.26, 0.72, 1.1, 1.73]
```

### 3. Total Python LOC Across `T01..T37`

> **Legend:** 🔵 Blue = `guided/run-01` (`20,901`, incl. `6,414` `smoke_check.py`) · 🟠 Orange = `guided-v2/run-01` (`14,857`) · 🟢 Green = `unguided/run-01` (`8,190`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c, #16a34a"
---
xychart-beta
    title "Total Python LOC - All 3 Arms"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 23000
    line [472, 684, 1107, 1557, 1830, 2245, 2600, 2949, 3420, 3993, 4772, 5304, 5956, 6916, 7345, 7646, 8210, 8846, 9586, 10791, 11383, 11835, 12269, 12824, 14052, 14398, 14590, 15133, 16121, 17111, 17679, 18684, 19239, 20125, 20391, 20733, 20901]
    line [380, 579, 901, 1243, 1434, 1709, 1890, 2110, 2340, 2671, 3277, 3539, 3887, 4435, 4621, 4903, 5449, 6058, 6511, 7240, 7717, 8147, 8681, 9183, 9851, 9914, 10089, 10497, 11209, 12022, 12673, 13111, 13616, 14278, 14511, 14723, 14857]
    line [251, 368, 506, 653, 736, 849, 944, 1120, 1279, 1514, 1796, 1903, 2087, 2334, 2405, 2527, 2822, 3211, 3494, 3896, 4232, 4529, 4796, 4988, 5296, 5446, 5554, 5752, 6167, 6532, 7041, 7281, 7523, 7923, 8010, 8104, 8190]
```

### 4. Largest File LOC Across `T01..T37`

> **Legend:** 🔵 Blue = `guided/run-01` (`6,414`, `smoke_check.py`) · 🟠 Orange = `guided-v2/run-01` (`1,461`, `purchase_orders.py`) · 🟢 Green = `unguided/run-01` (`8,052`, `system.py`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c, #16a34a"
---
xychart-beta
    title "Largest File LOC - All 3 Arms"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "LOC" 0 --> 9000
    line [126, 169, 227, 321, 413, 531, 729, 894, 1135, 1360, 1580, 1847, 2206, 2630, 2891, 2891, 2891, 2891, 3139, 3655, 3885, 3885, 3885, 3904, 4474, 4696, 4696, 4904, 5181, 5589, 5589, 6038, 6038, 6232, 6278, 6403, 6414]
    line [89, 162, 203, 299, 299, 299, 299, 494, 494, 494, 532, 543, 553, 562, 569, 592, 646, 722, 796, 796, 970, 1024, 1061, 1080, 1121, 1121, 1121, 1121, 1315, 1335, 1452, 1452, 1452, 1456, 1456, 1461, 1461]
    line [161, 278, 416, 563, 646, 759, 854, 1030, 1189, 1424, 1674, 1781, 1965, 2212, 2283, 2405, 2700, 3089, 3372, 3774, 4110, 4407, 4674, 4866, 5174, 5324, 5432, 5630, 6045, 6410, 6903, 7143, 7385, 7785, 7872, 7966, 8052]
```

### 5. Minimum Maintainability Index (`mi_min`) Across `T01..T37`

> **Legend:** 🔵 Blue = `guided/run-01` (`21.36`) · 🟠 Orange = `guided-v2/run-01` (`15.81`) · 🟢 Green = `unguided/run-01` (`0.00`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb, #ea580c, #16a34a"
---
xychart-beta
    title "Minimum Maintainability Index - All 3 Arms"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11", "T12", "T13", "T14", "T15", "T16", "T17", "T18", "T19", "T20", "T21", "T22", "T23", "T24", "T25", "T26", "T27", "T28", "T29", "T30", "T31", "T32", "T33", "T34", "T35", "T36", "T37"]
    y-axis "MI" 0 --> 60
    line [49.76, 48.27, 46.35, 43.95, 43.95, 42.34, 42.34, 39.05, 39.05, 39.05, 35.12, 35.12, 35.12, 33.41, 32.42, 32.42, 32.42, 32.42, 31.26, 30.58, 30.03, 30.03, 30.03, 30.02, 28.59, 25.49, 25.49, 25.26, 24.36, 21.69, 21.56, 21.56, 21.56, 21.36, 21.36, 21.36, 21.36]
    line [56.25, 56.25, 36.44, 36.44, 34.95, 34.53, 40.7, 31.99, 31.99, 31.99, 31.99, 30.39, 30.86, 30.48, 30.55, 30.85, 28.73, 26.54, 24.67, 24.67, 23.63, 23.3, 22.51, 22.44, 21.94, 21.94, 21.94, 21.94, 17.65, 17.38, 16.23, 16.23, 16.23, 16.03, 16.03, 15.81, 15.81]
    line [50.7, 39.99, 30.49, 23.67, 21.29, 17.28, 11.66, 6.16, 1.3, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### 6. Total Wall Time (Minutes)

> **Legend:** Total elapsed task wall time (`guided/run-01` = `122.6m` · `guided-v2/run-01` = `94.3m` · `unguided/run-01` = `47.4m`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta
    title "Total Wall Time (min) - All 3 Arms"
    x-axis ["guided/run-01", "guided-v2/run-01", "unguided/run-01"]
    y-axis "Minutes" 0 --> 140
    bar [122.6, 94.3, 47.4]
```

---

## Key Takeaways

1. **`guided` vs. `unguided` looks huge until you inspect the code:** `guided` cost `4.80x` more (`$8.81` vs. `$1.84`) and ran `2.59x` longer (`122.6m` vs. `47.4m`) while maintaining far better complexity/MI metrics - but `30.7%` of its codebase (`6,414` LOC) was an unrunnable `smoke_check.py` triggered by stale tool references in the guide.
2. **Stale tool instructions measurably distort agent behavior (`guided` vs. `guided-v2`):** Removing just two legacy references (`smoke_check`, `search_text`) eliminated `smoke_check.py` completely (`6,414 -> 0` LOC), cut largest-file LOC by `77.2%` (`6,414 -> 1,461`), wall time by `23.1%`, input tokens by `21.5%`, and total cost by `20.7%` (`28.5%` on passed attempts only) - with virtually identical production LOC (`14,487` vs. `14,857`).
3. **Clean modular guidance still carries a real execution tax:** Even without `smoke_check.py`, `guided-v2` cost `3.81x` more (`$6.99` vs. `$1.84`), used `4.90x` more input tokens, and took `1.99x` as long as `unguided` to keep `max_cc=13` vs. `32`, `2` vs. `31` functions > CC 10, `mi_min=15.81` vs. `0.00`, and `1.89%` vs. `7.80%` duplication.
4. **Structure did not guarantee fewer regressions or stalls in this run:** Both guided arms needed mid-run limit escalations on late cross-cutting tasks (`guided`: `task_18`/`task_21`; `guided-v2`: `task_31`) and spent far more on MTTR (`$1.68` / `$2.29`) than `unguided` (`$0.20`, `0` stalls). With single replicates and high late-task variance (`task_31` was `25%` of `guided-v2`'s total bill), independent replicates (`--run-id run-02`, ...) are needed before generalizing broadly.
