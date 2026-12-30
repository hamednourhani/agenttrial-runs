# `exp05-b2b-compact-go` - Go Compact B2B Retail: `unguided` vs. `guided` (`T01..T11`)

> [!NOTE]
> **Version.** This run was made with agenttrial 1.0.0. It can be read, resumed and forked with agenttrial 1.0.x.
> The reports and files here are plain text and need no tool to read.

Controlled **cross-language replication** of the Python `hints-only-with-map` finding from [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md) in **Go 1.22** using the [`codebase-decay-b2b-retail-go-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-go-compact-v1) suite ([PR #12](https://github.com/hamednourhani/agenttrial-suites/pull/12), `suite_sha256`: `6e6b2a403617`) on the [`go-dev-one-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/go-dev-one-gate) blueprint.

In [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md), adding 4 lightweight structure hints plus a living `ARCHITECTURE.md` (`hints-only-with-map`) produced `31` cohesive Python modules at `+7.5%` cost vs. blind `exp02:unguided` (`$0.3203` vs. `$0.2980` off-peak) and `-31.7%` vs. the heavy 83-line `exp02:guided` guide. This experiment tests whether that **same minimal guide** delivers modular structure at near-baseline cost in **Go**, a compiled, statically typed language speaking JSON lines over stdin/stdout.

To keep costs and run time reasonable, **we stopped `exp05` after `task_11`** (`45/45` active scenarios), matching the `exp03` window across the first major wave of cross-cutting changes: **actor permissions (`task_09`)**, **per-supplier credit policy reversal (`task_10`)**, and **gap-free event outbox (`task_11`)**.

**Artifacts:** [`runs/unguided/run-01/REPORT.md`](runs/unguided/run-01/REPORT.md) (verbatim runner output) · [`runs/guided/run-01/REPORT.md`](runs/guided/run-01/REPORT.md) (verbatim runner output) · [`arms/`](arms/) · [`code/`](code/) · [`history/`](history/) (git bundles & SHA index) · [`provenance.yaml`](provenance.yaml) · Reference: [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md)

---

## Experiment Brief

### Assumption
In Go, compiler-enforced typing and package conventions might push even `unguided` away from a single-file monolith, while `guided` (`hints_only_with_map.md`) should keep files cohesive, reduce search overhead via `ARCHITECTURE.md`, and keep cost close to `unguided` by `task_11`.

### Goal
Compare `unguided` vs. `guided` (`hints_only_with_map.md`) on the exact same frozen Go suite snapshot (`T01..T11`) and compare directional patterns against Python (`exp02:unguided`, `exp03:hints-only-with-map`).

### Design
- **Frozen snapshot:** `codebase-decay-b2b-retail-go-compact-v1` (`suite_sha256`: `6e6b2a403617`) built on `go-dev-one-gate` (`agenttrial==1.0.0`).
- **Arms:** Both arms live in this single experiment and share the exact frozen suite, blueprint, model, pricing table, and operational limits. Only the context file copied to `prompts/context/` differs.
- **Why stopped at `task_11`:** Matches `exp03-b2b-known-roadmap-py`'s `T01..T11` window (`45/45` active scenarios), covering initial construction plus three heavy cross-cutting tasks (`task_09`, `task_10`, `task_11`).
- **Sample size & window:** `n=1` per arm, `T01..T11` only. Treat these as directional evidence, not statistical proof.
- **Not counted:** Tasks `task_12..task_23`, Python-only `hooks.py` (`INVARIANT_HOOK` / `run_hook` is not executed by `check.py`), AST complexity metrics (`metrics.py` emits file/line counts only), or run-to-run variance.

### Measures
- **Primary outcomes:** Tasks/scenarios passed, total & per-task USD cost (uniform peak table + off-peak equivalent), input/cached/output/reasoning tokens, tool calls by tool name, agent wall time, gate tries, smoke checks, regressions, and output truncations.
- **Supporting evidence:** Final `.go` file counts, LOC distribution, largest-file concentration, `ARCHITECTURE.md` reads/edits, and git bundle snapshots (`history/`).

### Proved Wrong If
- `unguided` already produces cohesive, well-split domain files without guidance.
- `guided` costs dramatically more (e.g. `>1.5x`) or suffers more stalls/truncations than `unguided`.
- `ARCHITECTURE.md` fails to cut `search_files` calls relative to `unguided`.

### Result
Both arms passed **`11/11` tasks (`45/45` active scenarios)** with **`0` stalls**.

- **Virtually identical cost:** **`guided` `$0.7571` vs. `unguided` `$0.7611` (`-0.5%` peak table; `$0.3786` vs. `$0.3805` off-peak equivalent)** - and `guided` finished **`-12.4%` faster** (`22.6m` vs. `25.8m`).
- **Sharply better modularity:** `guided` produced **`27` `.go` files** (`6,030` LOC, largest `523` LOC `domain_po.go`) vs. `unguided`'s **`9` `.go` files** (`5,767` LOC, largest `2,430` LOC `main.go`, `42.1%` of all Go code).
- **Fewer retries & zero truncations:** `guided` needed **`13` tries** (`0` truncations) vs. `unguided`'s **`15` tries** (`2` truncations on `task_11`), and used **`-36.1%` fewer reasoning tokens** (`170.6k` vs. `267.0k`).
- **Clear navigation effect:** `guided` cut `search_files` by **`-28.2%`** (`39` -> `28`) while maintaining a concise `129`-line `ARCHITECTURE.md` (`13` reads, `45` edits).
- **Trade-off on `task_10`:** `guided` hit `1` regression on `task_10` (`task_06:vendor_specific_packs_across_uom_spo_lot_and_submit_po`) and took `2` tries (`$0.2257`), whereas `unguided` passed `task_10` on try 1 (`$0.1153`).

---

## What Each Arm Is & How They Differ

Both arms ran on the **exact same frozen snapshot, blueprint, model, pricing table, and limits**.

| Arm | Context | What changed (plain English) | Question being tested |
| --- | --- | --- | --- |
| **`unguided`** | none (`0 B`) | Task prompts + Go standing brief only. No structure hints, no `ARCHITECTURE.md`. | *What structure, cost, and reliability does Go produce by default?* |
| **`guided`** | [`001_hints_only_with_map.md`](arms/guided/context/001_hints_only_with_map.md) (`1.2 KB`) | Exact same `hints_only_with_map.md` used in `exp03`: 4 lightweight structure hints (cohesive domain modules, thin entry point, isolate cross-cutting concerns, split naturally without unnecessary boilerplate) plus a living `ARCHITECTURE.md` navigation map. | *Does minimal modular guidance + a living map keep Go clean without raising cost?* |

---

## Results at a Glance (`T01..T11`)

Both Go arms passed **`11/11` tasks (`45/45` active scenarios)**. Python rows from `exp02`/`exp03` are included as reference context only (note different runner version `0.3.x`, off-peak billing rates, and Python's `run_hook` ledger checks).

| Arm | Cost (peak table) | Off-peak equiv | vs. `unguided` | Wall Time | Input (Cached %) | Output (Reasoning) | Tool Steps | Tries / Smoke | First Pass | Regr. | `.go`/`.py` Files / LOC | Largest File | Trunc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`go:guided`** | **`$0.7571`** | **`$0.3786`** | **`-0.5%`** | **`22.6m`** | `28.68M` (`97.7%`) | **`326.5k`** (`170.6k`) | `590` | **`13` / `13`** | `9/11` | `1` | **`27` / `6,030`** | **`523`** | **`0`** |
| `go:unguided` | `$0.7611` | `$0.3805` | `0.0%` | `25.8m` | **`19.03M`** (`96.5%`) | `376.4k` (`267.0k`) | **`412`** | `15` / `15` | `9/11` | **`0`** | `9` / `5,767` | `2,430` | `2` |
| *`py:exp02:unguided` (ref)* | *`$0.5960`* | *`$0.2980`* | - | *`17.5m`* | *`16.56M` (`96.7%`)* | *`279.1k` (`175.0k`)* | *`369`* | *`13` / `0`* | *`9/11`* | *`1`* | *`2` / `4,106`* | *`4,089`* | *`0`* |
| *`py:exp03:hints+map` (ref)* | *`$0.6406`* | *`$0.3203`* | *`+7.5%`* | *`20.0m`* | *`17.85M` (`96.8%`)* | *`303.2k` (`182.8k`)* | *`548`* | *`14` / `0`* | - | *`0`* | *`31` / `4,699`* | *`419`* | *`1`* |

*Note: Go costs use a single uniform Wednesday peak rate table (`$0.30` uncached in · `$0.006` cached in · `$1.20` out per 1M). Because cached input is `200x` cheaper than output, `guided` absorbed `+50.7%` more input tokens while actually costing `$0.0040` less overall thanks to `-13.3%` fewer output tokens (`-36.1%` fewer reasoning tokens).*

### Early Checkpoint Snapshot (`T01..T05` vs. `T01..T11`)

| Arm | `T05` Cost (peak) | `T05` Off-peak | `T05` `.go` | `T11` Cost (peak) | `T11` Off-peak | `T11` `.go` | What Changed Between `T05` and `T11` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `go:unguided` | `$0.1859` | `$0.0929` | `3` | `$0.7611` | `$0.3805` | `9` | Split out a few task-named files (`task05.go`, `task08.go`, `task09.go`), left `2,430` LOC in `main.go`; hit `2` truncations and `4` tries on `task_11` (`$0.1838`). |
| `go:guided` | `$0.2040` | `$0.1020` | `18` | `$0.7571` | `$0.3786` | `27` | Paid `+$0.0181` upfront by `T05`, regressed once on `task_10` (`$0.2257`), then passed `task_11` on try 1 (`$0.0677`) to finish slightly cheaper overall. |

---

## Step-by-Step Analysis & Code Inspection

### 1. Code Structure: Partial Splitting vs. Domain Modules
Unlike Python `exp02:unguided` (which packed `4,089` LOC into 1 file), Go `unguided` partially split by task number (`9` `.go` files + `go.mod`, `5,767` Go LOC) yet still concentrated **`42.1%` of all code inside `main.go`**:

- **`unguided` top 5 `.go` files (`9` files, `5,767` LOC):** `main.go` (`2,430`), `task08.go` (`725`), `lots.go` (`567`), `task09.go` (`498`), `task05.go` (`480`).
- **`guided` top 5 `.go` files (`27` files, `6,030` LOC + `129`-line `ARCHITECTURE.md`):** `domain_po.go` (`523`), `domain_lots.go` (`393`), `app.go` (`374`), `domain_po_lifecycle.go` (`370`), `domain_allocation.go` (`364`). Largest file is **`4.6x` smaller** (`523` vs. `2,430` LOC).

### 2. Navigation & Tool-Call Breakdown (`direct_api` Telemetry)

| Arm | `read_file` | `edit_file` | `write_file` | `search_files` | `list_files` | Total | `ARCH.md` reads / edits | Missing paths | Failed tool calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `go:unguided` | `217` | `134` | `10` | `39` | `12` | `412` | `0` / `0` | `0` | `search_files: 3` |
| `go:guided` | `300` | `217` | `31` | **`28` (`-28.2%`)** | `14` | `590` | `13` / `45` | `0` | `edit_file: 3, search_files: 1` |

`guided` kept `ARCHITECTURE.md` concise (`129` lines) and read it `13` times (`45` edits), cutting `search_files` from `39` to `28` (`-28.2%`) while adding `+83` reads and `+83` edits to coordinate `27` cohesive files.

### 3. Cross-Cutting Stress Spotlight (`task_09` · `task_10` · `task_11`)

| Arm | `task_09` Permissions + VMI | `task_10` Per-Supplier Credit *(Policy Reversal)* | `task_11` Event Outbox + Settlement |
| --- | --- | --- | --- |
| `go:unguided` | `1` try · `29` steps · `$0.0499` · `0` reg | **`1` try · `75` steps · `$0.1153` · `0` reg** | `4` tries · `80` steps · `$0.1838` · `0` reg *(`2` trunc)* |
| `go:guided` | `1` try · `49` steps · `$0.0628` · `0` reg | `2` tries · `138` steps · `$0.2257` · `1` reg | **`1` try · `70` steps · `$0.0677` · `0` reg** |

- **`task_10` (credit reversal) cost `guided` heavily:** `guided` hit `1` regression (`task_06:vendor_specific_packs_across_uom_spo_lot_and_submit_po`) and spiked to `138` steps / `12.68M` input tokens (`$0.2257`), nearly double `unguided` (`$0.1153`).
- **`task_11` (event outbox) reversed the result:** `unguided` hit **`2` output truncations** (`16,384` tokens, `steps: 0` on tries 2 and 3) before passing on try 4 (`$0.1838`), while `guided` passed on **try 1 (`$0.0677`, `-63.2%`)**.

---

## Charts (`T01..T11`)

### 1. Cumulative Cost Trajectory (`T01..T11`, USD Peak Table)

> **Color legend:** 🟢 **Green (`#16a34a`)** = `unguided` · 🟠 **Orange (`#ea580c`)** = `guided` (`hints_only_with_map.md`)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#16a34a, #ea580c"
---
xychart-beta
    title "Go Cumulative Cost Trajectory (USD, Peak Table) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Cost (USD)" 0 --> 0.85
    line [0.045, 0.087, 0.116, 0.149, 0.186, 0.245, 0.303, 0.412, 0.462, 0.577, 0.761]
    line [0.040, 0.082, 0.112, 0.150, 0.204, 0.248, 0.303, 0.401, 0.464, 0.689, 0.757]
```

### 2. Cumulative Input Tokens (`T01..T11`, Millions)

> **Color legend:** 🟢 **Green (`#16a34a`)** = `unguided` · 🟠 **Orange (`#ea580c`)** = `guided`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#16a34a, #ea580c"
---
xychart-beta
    title "Go Cumulative Input Tokens (Millions) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Input Tokens (M)" 0 --> 32
    line [0.50, 0.93, 1.24, 1.57, 2.04, 3.63, 5.37, 9.52, 10.41, 14.96, 19.03]
    line [0.33, 1.04, 1.40, 2.45, 3.75, 5.15, 7.13, 10.99, 13.15, 25.83, 28.68]
```

### 3. Per-Task Tool Steps (`T01..T11`)

> **Color legend:** 🟢 **Green (`#16a34a`)** = `unguided` · 🟠 **Orange (`#ea580c`)** = `guided`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#16a34a, #ea580c"
---
xychart-beta
    title "Go Tool Steps per Task T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Steps" 0 --> 150
    line [14, 20, 20, 16, 19, 40, 36, 63, 29, 75, 80]
    line [22, 30, 28, 38, 41, 50, 54, 70, 49, 138, 70]
```

### 4. Largest `.go` File LOC at `T11` (With Python Reference)

> **Color legend:** 🔵 **Blue (`#2563eb`)** = Largest single source file LOC at `task_11` (lower means less monolith concentration)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta horizontal
    title "Largest Source File LOC at T11 (Go vs. Python Ref)"
    x-axis ["py:hints+map", "go:guided", "go:unguided", "py:unguided"]
    y-axis "LOC" 0 --> 4400
    bar [419, 523, 2430, 4089]
```

---

## Why We Stopped at `T11` & Important Caveats

- **Window matches `exp03`:** Stopping at `task_11` (`45/45` active scenarios) keeps spend bounded while testing the initial foundation plus three cross-cutting tasks (`task_09`..`task_11`).
- **`n=1` per arm:** Single-task swings (like Go `unguided`'s `2` truncations on `task_11` vs. Go `guided`'s `task_10` regression) dominate total deltas at this sample size.
- **Peak vs. off-peak billing:** Runs used a uniform Wednesday peak rate table (`$0.30 / $0.006 / $1.20` per 1M) even where wall clock crossed into off-peak hours (`04:00-06:00` UTC). Compare across arms and experiments primarily on tokens (`tokens_in`, `cached_tokens`, `tokens_out`, `reasoning_tokens`).
- **Blueprint parity vs. Python:**
  - `go-dev-one-gate`'s `check.py` does **not** run Python's `hooks.py` (`INVARIANT_HOOK` / `run_hook: true` ledger invariant checks).
  - `metrics.py` emits file/line counts only (no AST cyclomatic complexity or Maintainability Index).

---

## Run Setup & Provenance

| Field | Value |
| --- | --- |
| **Runner** | `agenttrial==1.0.0` |
| **Suite snapshot** | [`codebase-decay-b2b-retail-go-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-go-compact-v1) ([PR #12](https://github.com/hamednourhani/agenttrial-suites/pull/12), `suite_sha256: 6e6b2a403617`) - full hashes in [`provenance.yaml`](provenance.yaml) |
| **Blueprint** | [`go-dev-one-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/go-dev-one-gate) |
| **Model** | `deepseek-flash` -> `DeepSeek-V4.1-Flash-1214` (checked `2026-12-30 UTC`) |
| **Pricing table (USD / 1M)** | Uniform Wednesday peak table: `$0.30` uncached · `$0.006` cached · `$1.20` output (off-peak equiv = `peak / 2`) |
| **Limits (both arms identical)** | `TEMPERATURE=0.0`, `MAX_RESPONSE_TOKENS=16384`, `MAX_TASK_TOKENS=20000000`, `STEP_CAP=150`, `REQUEST_TIMEOUT=240`, `PROVIDER_RETRIES=5` |
| **Workspace bundles** | Verified `unguided` and `guided` bundles (`task_01..task_11`) in [`history/README.md`](history/README.md) |
