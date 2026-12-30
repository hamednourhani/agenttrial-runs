# `exp06-b2b-compact-ts` - TypeScript Compact B2B Retail: `unguided` vs. `guided` (`T01..T11`)

> [!NOTE]
> **Version.** This run was made with agenttrial 1.0.0. It can be read, resumed and forked with agenttrial 1.0.x.
> The reports and files here are plain text and need no tool to read.

Controlled **cross-language replication** of the Python `hints-only-with-map` finding from [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md) in **TypeScript (Node.js 24, erasable types, no build step)** using the [`codebase-decay-b2b-retail-ts-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-ts-compact-v1) suite ([PR #12](https://github.com/hamednourhani/agenttrial-suites/pull/12), `suite_sha256`: `dc2b7df640d4`) on the [`typescript-dev-one-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/typescript-dev-one-gate) blueprint.

In [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md), adding 4 lightweight structure hints plus a living `ARCHITECTURE.md` (`hints-only-with-map`) produced `31` cohesive Python modules at `+7.5%` cost vs. blind `exp02:unguided` (`$0.3203` vs. `$0.2980` off-peak) and `-31.7%` vs. the heavy 83-line `exp02:guided` guide. This experiment tests whether that **same minimal guide** delivers modular structure at near-baseline cost in **TypeScript** speaking JSON lines over stdin/stdout.

To keep costs and run time reasonable, **we stopped `exp06` after `task_11`** (`45/45` active scenarios), matching the `exp03` window across the first major wave of cross-cutting changes: **actor permissions (`task_09`)**, **per-supplier credit policy reversal (`task_10`)**, and **gap-free event outbox (`task_11`)**.

**Artifacts:** [`runs/unguided/run-01/REPORT.md`](runs/unguided/run-01/REPORT.md) (verbatim runner output) · [`runs/guided/run-01/REPORT.md`](runs/guided/run-01/REPORT.md) (verbatim runner output) · [`arms/`](arms/) · [`code/`](code/) · [`history/`](history/) (git bundles & SHA index) · [`provenance.yaml`](provenance.yaml) · Reference: [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md)

---

## Experiment Brief

### Assumption
Left alone, TypeScript will likely concentrate request handling into one or two large `.ts` files, while `guided` (`hints_only_with_map.md`) should keep domain modules small, lower `search_files` via `ARCHITECTURE.md`, and stay within ~`10-15%` of `unguided` cost by `task_11`.

### Goal
Compare `unguided` vs. `guided` (`hints_only_with_map.md`) on the exact same frozen TypeScript suite snapshot (`T01..T11`) and compare directional patterns against Python (`exp02:unguided`, `exp03:hints-only-with-map`).

### Design
- **Frozen snapshot:** `codebase-decay-b2b-retail-ts-compact-v1` (`suite_sha256`: `dc2b7df640d4`) built on `typescript-dev-one-gate` (`agenttrial==1.0.0`).
- **Arms:** Both arms live in this single experiment and share the exact frozen suite, blueprint, model, pricing table, and operational limits. Only the context file copied to `prompts/context/` differs.
- **Why stopped at `task_11`:** Matches `exp03-b2b-known-roadmap-py`'s `T01..T11` window (`45/45` active scenarios), covering initial construction plus three heavy cross-cutting tasks (`task_09`, `task_10`, `task_11`).
- **Sample size & window:** `n=1` per arm, `T01..T11` only. Treat these as directional evidence, not statistical proof.
- **Not counted:** Tasks `task_12..task_23`, Python-only `hooks.py` (`INVARIANT_HOOK` / `run_hook` is not executed by `check.py`), AST complexity metrics (`metrics.py` emits file/line counts only), or run-to-run variance.

### Measures
- **Primary outcomes:** Tasks/scenarios passed, total & per-task USD cost (uniform peak table + off-peak equivalent), input/cached/output/reasoning tokens, tool calls by tool name, agent wall time, gate tries, smoke checks, regressions, and output truncations.
- **Supporting evidence:** Final `.ts` file counts, LOC distribution, largest-file concentration, `ARCHITECTURE.md` reads/edits, and git bundle snapshots (`history/`).

### Proved Wrong If
- `unguided` produces well-factored domain modules on its own.
- `guided` costs dramatically more (e.g. `>1.5x`) or suffers more regressions than `unguided`.
- `ARCHITECTURE.md` fails to cut `search_files` calls relative to `unguided`.

### Result
Both arms passed **`11/11` tasks (`45/45` active scenarios)** with **`0` stalls**.

- **Nearly matches Python's `+7.5%` delta:** **`guided` `$0.7213` vs. `unguided` `$0.6723` (`+7.3%` peak table; `$0.3607` vs. `$0.3362` off-peak equivalent)** - almost identical to Python `exp03:hints-only-with-map`'s `+7.5%` vs. `exp02:unguided`, with `guided` slightly faster (`21.5m` vs. `21.9m`, **`-1.8%`**).
- **6x more files, 6.5x smaller max file:** `guided` produced **`36` `.ts` files** (`6,098` LOC, largest `532` LOC `src/domain/replenishment.ts`) vs. `unguided`'s **`6` `.ts` files** (`5,228` LOC, largest `3,455` LOC `src/handlers.ts` = `66.1%` of all code).
- **Higher first-pass reliability:** `guided` passed **`10/11`** on try 1 (`12` total tries, `12` smoke checks) vs. `unguided`'s **`9/11`** (`13` tries, `13` smoke checks).
- **Nearly identical input tokens:** `guided` used only **`+5.7%`** more input tokens (`22.86M` vs. `21.63M`, both ~`97.2%` cached) and cut `search_files` by **`-23.9%`** (`46` -> `35`) with a `131`-line `ARCHITECTURE.md` (`16` reads, `46` edits).
- **Shared `task_10` regression:** Both arms hit the exact same `task_10` regression (`task_06:vendor_specific_packs_across_uom_spo_lot_and_submit_po`) and took `2` tries (`guided` `$0.1823` vs. `unguided` `$0.1927`).

---

## What Each Arm Is & How They Differ

Both arms ran on the **exact same frozen snapshot, blueprint, model, pricing table, and limits**.

| Arm | Context | What changed (plain English) | Question being tested |
| --- | --- | --- | --- |
| **`unguided`** | none (`0 B`) | Task prompts + TypeScript standing brief (including Node 24 `context.source` strict-int JSON parsing note). No structure hints, no `ARCHITECTURE.md`. | *What structure, cost, and reliability does TypeScript produce by default?* |
| **`guided`** | [`001_hints_only_with_map.md`](arms/guided/context/001_hints_only_with_map.md) (`1.2 KB`) | Exact same `hints_only_with_map.md` used in `exp03`: 4 lightweight structure hints (cohesive domain modules, thin entry point, isolate cross-cutting concerns, split naturally without unnecessary boilerplate) plus a living `ARCHITECTURE.md` navigation map. | *Does minimal modular guidance + a living map keep TypeScript clean without raising cost?* |

---

## Results at a Glance (`T01..T11`)

Both TypeScript arms passed **`11/11` tasks (`45/45` active scenarios)**. Python rows from `exp02`/`exp03` are included as reference context only (note different runner version `0.3.x`, off-peak billing rates, and Python's `run_hook` ledger checks).

| Arm | Cost (peak table) | Off-peak equiv | vs. `unguided` | Wall Time | Input (Cached %) | Output (Reasoning) | Tool Steps | Tries / Smoke | First Pass | Regr. | `.ts`/`.py` Files / LOC | Largest File | Trunc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ts:unguided` | **`$0.6723`** | **`$0.3362`** | `0.0%` | `21.9m` | **`21.63M`** (`97.2%`) | **`302.9k`** (`184.3k`) | **`456`** | `13` / `13` | `9/11` | `1` | `6` / `5,228` | `3,455` | `1` |
| **`ts:guided`** | `$0.7213` | `$0.3607` | **`+7.3%`** | **`21.5m`** | `22.86M` (`97.3%`) | `333.0k` (`186.5k`) | `654` | **`12` / `12`** | **`10/11`** | `1` | **`36` / `6,098`** | **`532`** | `1` |
| *`py:exp02:unguided` (ref)* | *`$0.5960`* | *`$0.2980`* | - | *`17.5m`* | *`16.56M` (`96.7%`)* | *`279.1k` (`175.0k`)* | *`369`* | *`13` / `0`* | *`9/11`* | *`1`* | *`2` / `4,106`* | *`4,089`* | *`0`* |
| *`py:exp03:hints+map` (ref)* | *`$0.6406`* | *`$0.3203`* | *`+7.5%`* | *`20.0m`* | *`17.85M` (`96.8%`)* | *`303.2k` (`182.8k`)* | *`548`* | *`14` / `0`* | - | *`0`* | *`31` / `4,699`* | *`419`* | *`1`* |

*Note: TypeScript costs use a single uniform Wednesday peak rate table (`$0.30` uncached in · `$0.006` cached in · `$1.20` out per 1M). Despite `+43.4%` more tool steps (`654` vs. `456`), `guided` only grew input tokens by `+5.7%` because `unguided` spent `10.75M` input tokens debugging `task_10` across `133` steps in its `3,455`-line `src/handlers.ts`.*

### Early Checkpoint Snapshot (`T01..T05` vs. `T01..T11`)

| Arm | `T05` Cost (peak) | `T05` Off-peak | `T05` `.ts` | `T11` Cost (peak) | `T11` Off-peak | `T11` `.ts` | What Changed Between `T05` and `T11` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `ts:unguided` | `$0.1690` | `$0.0845` | `3` | `$0.6723` | `$0.3362` | `6` | Concentrated `66.1%` of all code into `src/handlers.ts`; needed `2` tries on `task_10` (`$0.1927`) and `2` tries on `task_11` (`$0.0833`). |
| `ts:guided` | `$0.1891` | `$0.0946` | `24` | `$0.7213` | `$0.3607` | `36` | Paid `+$0.0201` upfront (`+11.9%` at `T05`), then narrowed the relative gap to **`+7.3%` by `T11`** while passing `task_11` on try 1. |

---

## Step-by-Step Analysis & Code Inspection

### 1. Code Structure: `handlers.ts` Monolith vs. `src/domain/` Modules
TypeScript `unguided` built a classic central-handler monolith (`src/handlers.ts` = `3,455` LOC, **`66.1%`** of the codebase), while `guided` split cleanly into `36` cohesive files under `src/domain/`:

- **`unguided` top 5 `.ts` files (`6` files, `5,228` LOC):** `src/handlers.ts` (`3,455`), `src/core.ts` (`961`), `src/vmi.ts` (`271`), `src/auth.ts` (`207`), `src/main.ts` (`199`).
- **`guided` top 5 `.ts` files (`36` files, `6,098` LOC + `131`-line `ARCHITECTURE.md`):** `src/domain/replenishment.ts` (`532`), `src/domain/po_lifecycle.ts` (`351`), `src/domain/allocation.ts` (`318`), `src/domain/lots.ts` (`301`), `src/strict_json.ts` (`263`). Largest file is **`6.5x` smaller** (`532` vs. `3,455` LOC).

### 2. Navigation & Tool-Call Breakdown (`direct_api` Telemetry)

| Arm | `read_file` | `edit_file` | `write_file` | `search_files` | `list_files` | Total | `ARCH.md` reads / edits | Missing paths | Failed tool calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `ts:unguided` | `212` | `180` | `7` | `46` | `11` | `456` | `0` / `0` | `0` | `search_files: 12, edit_file: 1, write_file: 1` |
| `ts:guided` | `323` | `241` | `43` | **`35` (`-23.9%`)** | `12` | `654` | `16` / `46` | `1` | `search_files: 4, read_file: 1, write_file: 1` |

`guided` kept `ARCHITECTURE.md` concise (`131` lines) and consulted it `16` times (`46` edits), reducing `search_files` by **`-23.9%`** (`46` -> `35`) and cutting failed `search_files` calls from **`12` -> `4`**.

### 3. Cross-Cutting Stress Spotlight (`task_09` · `task_10` · `task_11`)

| Arm | `task_09` Permissions + VMI | `task_10` Per-Supplier Credit *(Policy Reversal)* | `task_11` Event Outbox + Settlement |
| --- | --- | --- | --- |
| `ts:unguided` | `1` try · `30` steps · `$0.0487` · `0` reg | `2` tries · `133` steps · `$0.1927` · `1` reg | `2` tries · `60` steps · `$0.0833` · `0` reg |
| `ts:guided` | `1` try · `44` steps · `$0.0571` · `0` reg | **`2` tries · `135` steps · `$0.1823` · `1` reg** | **`1` try · `97` steps · `$0.0883` · `0` reg** |

- **`task_10` (credit reversal) hit both arms identically:** Both regressed on `task_06:vendor_specific_packs_across_uom_spo_lot_and_submit_po` and took `2` tries, with `guided` actually using **`-32.5%` fewer input tokens** (`7.25M` vs. `10.75M`) and costing slightly less (`$0.1823` vs. `$0.1927`).
- **`task_11` (event outbox):** `guided` passed on try 1 (`$0.0883`, `97` steps); `unguided` needed `2` tries (`$0.0833`, `60` steps).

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
    title "TypeScript Cumulative Cost Trajectory (USD, Peak Table) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Cost (USD)" 0 --> 0.80
    line [0.042, 0.081, 0.109, 0.134, 0.169, 0.221, 0.263, 0.348, 0.396, 0.589, 0.672]
    line [0.054, 0.091, 0.117, 0.148, 0.189, 0.246, 0.302, 0.394, 0.451, 0.633, 0.721]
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
    title "TypeScript Cumulative Input Tokens (Millions) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Input Tokens (M)" 0 --> 26
    line [0.40, 0.75, 1.15, 1.62, 2.27, 3.83, 5.06, 7.38, 8.56, 19.30, 21.63]
    line [0.77, 1.20, 1.53, 2.18, 3.20, 4.36, 6.59, 9.45, 10.34, 17.59, 22.86]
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
    title "TypeScript Tool Steps per Task T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Steps" 0 --> 150
    line [13, 23, 21, 21, 24, 49, 35, 47, 30, 133, 60]
    line [29, 38, 30, 35, 41, 60, 64, 81, 44, 135, 97]
```

### 4. Largest `.ts` File LOC at `T11` (With Python Reference)

> **Color legend:** 🔵 **Blue (`#2563eb`)** = Largest single source file LOC at `task_11` (lower means less monolith concentration)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta horizontal
    title "Largest Source File LOC at T11 (TypeScript vs. Python Ref)"
    x-axis ["py:hints+map", "ts:guided", "ts:unguided", "py:unguided"]
    y-axis "LOC" 0 --> 4400
    bar [419, 532, 3455, 4089]
```

---

## Why We Stopped at `T11` & Important Caveats

- **Window matches `exp03`:** Stopping at `task_11` (`45/45` active scenarios) keeps spend bounded while testing the initial foundation plus three cross-cutting tasks (`task_09`..`task_11`).
- **`n=1` per arm:** Treat small cost/step differences cautiously until repeated across `n=2-3` runs.
- **Peak vs. off-peak billing:** Runs used a uniform Wednesday peak rate table (`$0.30 / $0.006 / $1.20` per 1M) across peak and off-peak hours (`04:00-06:00` UTC). Compare across arms and experiments primarily on tokens (`tokens_in`, `cached_tokens`, `tokens_out`, `reasoning_tokens`).
- **Blueprint parity vs. Python:**
  - `typescript-dev-one-gate`'s `check.py` does **not** run Python's `hooks.py` (`INVARIANT_HOOK` / `run_hook: true` ledger invariant checks).
  - `metrics.py` emits file/line counts only (no AST cyclomatic complexity or Maintainability Index).
  - The default TypeScript smoke build runs `stripTypeScriptTypes` on `src/main.ts` only; imported files are checked when the gate executes `node src/main.ts`.

---

## Run Setup & Provenance

| Field | Value |
| --- | --- |
| **Runner** | `agenttrial==1.0.0` |
| **Suite snapshot** | [`codebase-decay-b2b-retail-ts-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-ts-compact-v1) ([PR #12](https://github.com/hamednourhani/agenttrial-suites/pull/12), `suite_sha256: dc2b7df640d4`) - full hashes in [`provenance.yaml`](provenance.yaml) |
| **Blueprint** | [`typescript-dev-one-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/typescript-dev-one-gate) |
| **Model** | `deepseek-flash` -> `DeepSeek-V4.1-Flash-1214` (checked `2026-12-30 UTC`) |
| **Pricing table (USD / 1M)** | Uniform Wednesday peak table: `$0.30` uncached · `$0.006` cached · `$1.20` output (off-peak equiv = `peak / 2`) |
| **Limits (both arms identical)** | `TEMPERATURE=0.0`, `MAX_RESPONSE_TOKENS=16384`, `MAX_TASK_TOKENS=20000000`, `STEP_CAP=150`, `REQUEST_TIMEOUT=240`, `PROVIDER_RETRIES=5` |
| **Workspace bundles** | Verified `unguided` and `guided` bundles (`task_01..task_11`) in [`history/README.md`](history/README.md) |
