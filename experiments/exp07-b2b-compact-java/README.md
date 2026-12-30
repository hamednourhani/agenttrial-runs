# `exp07-b2b-compact-java` - Java Compact B2B Retail: `unguided` vs. `guided` (`T01..T11`)

> [!NOTE]
> **Version.** This run was made with agenttrial 1.0.0. It can be read, resumed and forked with agenttrial 1.0.x.
> The reports and files here are plain text and need no tool to read.

Controlled **cross-language replication** of the Python `hints-only-with-map` finding from [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md) in **Java 21 (Gradle 8, stdlib only)** using the [`codebase-decay-b2b-retail-java-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-java-compact-v1) suite ([PR #12](https://github.com/hamednourhani/agenttrial-suites/pull/12), `suite_sha256`: `76dfe9ffcb7e`) on the [`java-dev-one-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/java-dev-one-gate) blueprint.

In [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md), adding 4 lightweight structure hints plus a living `ARCHITECTURE.md` (`hints-only-with-map`) produced `31` cohesive Python modules at `+7.5%` cost vs. blind `exp02:unguided` (`$0.3203` vs. `$0.2980` off-peak) and `-31.7%` vs. the heavy 83-line `exp02:guided` guide. This experiment tests whether that **same minimal guide** delivers modular structure at modest overhead in **Java**, where verbose boilerplate and static typing can amplify file-splitting costs.

To keep costs and run time reasonable, **we stopped `exp07` after `task_11`** (`45/45` active scenarios), matching the `exp03` window across the first major wave of cross-cutting changes: **actor permissions (`task_09`)**, **per-supplier credit policy reversal (`task_10`)**, and **gap-free event outbox (`task_11`)**.

**Artifacts:** [`runs/unguided/run-01/REPORT.md`](runs/unguided/run-01/REPORT.md) (verbatim runner output) · [`runs/guided/run-01/REPORT.md`](runs/guided/run-01/REPORT.md) (verbatim runner output) · [`arms/`](arms/) · [`code/`](code/) · [`history/`](history/) (git bundles & SHA index) · [`provenance.yaml`](provenance.yaml) · Reference: [`exp03-b2b-known-roadmap-py`](../exp03-b2b-known-roadmap-py/README.md)

---

## Experiment Brief

### Assumption
Left alone, Java will likely put almost all domain logic inside `Main.java` (with small JSON helpers), while `guided` (`hints_only_with_map.md`) should organize classes into focused domain modules, cut `search_files` via `ARCHITECTURE.md`, and improve first-pass reliability at modest extra cost.

### Goal
Compare `unguided` vs. `guided` (`hints_only_with_map.md`) on the exact same frozen Java suite snapshot (`T01..T11`) and compare directional patterns against Python (`exp02:unguided`, `exp03:hints-only-with-map`).

### Design
- **Frozen snapshot:** `codebase-decay-b2b-retail-java-compact-v1` (`suite_sha256`: `76dfe9ffcb7e`) built on `java-dev-one-gate` (`agenttrial==1.0.0`).
- **Arms:** Both arms live in this single experiment and share the exact frozen suite, blueprint, model, pricing table, and operational limits. Only the context file copied to `prompts/context/` differs.
- **Why stopped at `task_11`:** Matches `exp03-b2b-known-roadmap-py`'s `T01..T11` window (`45/45` active scenarios), covering initial construction plus three heavy cross-cutting tasks (`task_09`, `task_10`, `task_11`).
- **Sample size & window:** `n=1` per arm, `T01..T11` only. Treat these as directional evidence, not statistical proof.
- **Not counted:** Tasks `task_12..task_23`, Python-only `hooks.py` (`INVARIANT_HOOK` / `run_hook` is not executed by `check.py`), AST complexity metrics (`metrics.py` emits file/line counts only), or run-to-run variance.

### Measures
- **Primary outcomes:** Tasks/scenarios passed, total & per-task USD cost (uniform peak table + off-peak equivalent), input/cached/output/reasoning tokens, tool calls by tool name, agent wall time, gate tries, smoke checks, regressions, and output truncations.
- **Supporting evidence:** Final `.java` file counts, LOC distribution, largest-file concentration, `ARCHITECTURE.md` reads/edits, and git bundle snapshots (`history/`).

### Proved Wrong If
- `unguided` splits into cohesive domain classes without guidance.
- `guided` costs dramatically more (e.g. `>1.5x`) or suffers more retries/regressions than `unguided`.
- `ARCHITECTURE.md` fails to cut `search_files` calls relative to `unguided`.

### Result
Both arms passed **`11/11` tasks (`45/45` active scenarios)** with **`0` regressions** and **`0` stalls**.

- **11/11 first-pass in `guided`:** `guided` passed **every single task on try 1** (`11` tries, `11` smoke checks, **`0` truncations**) vs. `unguided`'s `9/11` first-pass (`13` tries, `1` truncation).
- **Lowest absolute cost in `unguided`, modest `+15.3%` gap for `guided`:** `unguided` `$0.6020` peak (`$0.3010` off-peak equiv) was the **cheapest arm across all 3 new languages**, while `guided` cost `$0.6940` peak (`$0.3470` off-peak equiv, `+15.3%`, with nearly identical wall time `20.3m` vs. `19.8m`).
- **10x more `.java` files, 5.6x smaller max file:** `guided` produced **`30` `.java` files** (`5,690` LOC, largest `650` LOC `PurchasingModule.java`) vs. `unguided`'s **`3` `.java` files** (`4,052` LOC, largest `3,663` LOC `Main.java` = **`90.4%`** of all Java code).
- **Strong caching & leaner reasoning:** Despite `+95.8%` more input tokens (`24.84M` vs. `12.68M`), `guided` hit **`97.8%` cache rate** and cut reasoning tokens by **`-14.6%`** (`173.2k` vs. `202.8k`) and `search_files` by **`-21.6%`** (`37` -> `29`).

---

## What Each Arm Is & How They Differ

Both arms ran on the **exact same frozen snapshot, blueprint, model, pricing table, and limits**.

| Arm | Context | What changed (plain English) | Question being tested |
| --- | --- | --- | --- |
| **`unguided`** | none (`0 B`) | Task prompts + Java standing brief (self-contained JSON parser with strict integer literal check, stdlib only). No structure hints, no `ARCHITECTURE.md`. | *What structure, cost, and reliability does Java produce by default?* |
| **`guided`** | [`001_hints_only_with_map.md`](arms/guided/context/001_hints_only_with_map.md) (`1.2 KB`) | Exact same `hints_only_with_map.md` used in `exp03`: 4 lightweight structure hints (cohesive domain modules, thin entry point, isolate cross-cutting concerns, split naturally without unnecessary boilerplate) plus a living `ARCHITECTURE.md` navigation map. | *Does minimal modular guidance + a living map keep Java clean without heavy cost?* |

---

## Results at a Glance (`T01..T11`)

Both Java arms passed **`11/11` tasks (`45/45` active scenarios)** with **`0` regressions**. Python rows from `exp02`/`exp03` are included as reference context only (note different runner version `0.3.x`, off-peak billing rates, and Python's `run_hook` ledger checks).

| Arm | Cost (peak table) | Off-peak equiv | vs. `unguided` | Wall Time | Input (Cached %) | Output (Reasoning) | Tool Steps | Tries / Smoke | First Pass | Regr. | `.java`/`.py` Files / LOC | Largest File | Trunc |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `java:unguided` | **`$0.6020`** | **`$0.3010`** | `0.0%` | **`19.8m`** | **`12.68M`** (`95.6%`) | **`300.8k`** (`202.8k`) | **`332`** | `13` / `13` | `9/11` | `0` | `3` / `4,052` | `3,663` | `1` |
| **`java:guided`** | `$0.6940` | `$0.3470` | **`+15.3%`** | `20.3m` | `24.84M` (`97.8%`) | `319.5k` (**`173.2k`**) | `577` | **`11` / `11`** | **`11/11`** | `0` | **`30` / `5,690`** | **`650`** | **`0`** |
| *`py:exp02:unguided` (ref)* | *`$0.5960`* | *`$0.2980`* | - | *`17.5m`* | *`16.56M` (`96.7%`)* | *`279.1k` (`175.0k`)* | *`369`* | *`13` / `0`* | *`9/11`* | *`1`* | *`2` / `4,106`* | *`4,089`* | *`0`* |
| *`py:exp03:hints+map` (ref)* | *`$0.6406`* | *`$0.3203`* | *`+7.5%`* | *`20.0m`* | *`17.85M` (`96.8%`)* | *`303.2k` (`182.8k`)* | *`548`* | *`14` / `0`* | - | *`0`* | *`31` / `4,699`* | *`419`* | *`1`* |

*Note: Java costs use a single uniform Wednesday peak rate table (`$0.30` uncached in · `$0.006` cached in · `$1.20` out per 1M). Remarkably, `java:unguided` (`$0.3010` off-peak equiv) came within `$0.003` of `py:exp02:unguided` (`$0.2980`) despite writing its own JSON parser from scratch in stdlib Java.*

### Early Checkpoint Snapshot (`T01..T05` vs. `T01..T11`)

| Arm | `T05` Cost (peak) | `T05` Off-peak | `T05` `.java` | `T11` Cost (peak) | `T11` Off-peak | `T11` `.java` | What Changed Between `T05` and `T11` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `java:unguided` | `$0.1635` | `$0.0817` | `3` | `$0.6020` | `$0.3010` | `3` | Zero new classes created after `task_01`; `Main.java` absorbed every feature up to `3,663` LOC and needed `2` tries on `task_08` and `task_11`. |
| `java:guided` | `$0.2072` | `$0.1036` | `22` | `$0.6940` | `$0.3470` | `30` | Paid `+26.7%` upfront by `T05`, then narrowed the relative gap to **`+15.3%` by `T11`** while passing every remaining task on try 1. |

---

## Step-by-Step Analysis & Code Inspection

### 1. Code Structure: `Main.java` Monolith vs. `30` Domain Classes
Java showed the **sharpest monolith-vs-modular contrast** of all three new languages:

- **`unguided` (all `3` `.java` files, `4,052` LOC + `build.gradle`):** `src/main/java/Main.java` (`3,663` = **`90.4%`** of all code), `src/main/java/JsonParser.java` (`196`), `src/main/java/Json.java` (`193`). Zero new source files were added from `task_02` through `task_11`.
- **`guided` top 5 `.java` files (`30` files, `5,690` LOC + `150`-line `ARCHITECTURE.md` + `build.gradle`):** `src/main/java/PurchasingModule.java` (`650`), `src/main/java/PoLifecycleModule.java` (`501`), `src/main/java/Json.java` (`420`), `src/main/java/CatalogModule.java` (`378`), `src/main/java/FairShareModule.java` (`312`). Largest file is **`5.6x` smaller** (`650` vs. `3,663` LOC).

### 2. Navigation & Tool-Call Breakdown (`direct_api` Telemetry)

| Arm | `read_file` | `edit_file` | `write_file` | `search_files` | `list_files` | Total | `ARCH.md` reads / edits | Missing paths | Failed tool calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `java:unguided` | `148` | `131` | `4` | `37` | `12` | `332` | `0` / `0` | `0` | `search_files: 7` |
| `java:guided` | `298` | `204` | `34` | **`29` (`-21.6%`)** | `12` | `577` | `14` / `41` | `0` | `search_files: 5, edit_file: 1` |

`guided` kept `ARCHITECTURE.md` concise (`150` lines) and read it `14` times (`41` edits), lowering `search_files` from `37` to `29` (`-21.6%`).

### 3. Cross-Cutting Stress Spotlight (`task_09` · `task_10` · `task_11`)

| Arm | `task_09` Permissions + VMI | `task_10` Per-Supplier Credit *(Policy Reversal)* | `task_11` Event Outbox + Settlement |
| --- | --- | --- | --- |
| `java:unguided` | `1` try · `24` steps · `$0.0424` · `0` reg | **`1` try · `51` steps · `$0.0910` · `0` reg** | `2` tries · `54` steps · `$0.0999` · `0` reg |
| `java:guided` | `1` try · `51` steps · `$0.0588` · `0` reg | `1` try · `87` steps · `$0.1218` · `0` reg | **`1` try · `87` steps · `$0.0996` · `0` reg** |

- **Zero regressions in either Java arm** across all 11 tasks (the only language where *both* arms stayed regression-free).
- **`task_11` (event outbox) cost virtually the same** (`$0.0996` on try 1 for `guided` vs. `$0.0999` across `2` tries for `unguided`).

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
    title "Java Cumulative Cost Trajectory (USD, Peak Table) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Cost (USD)" 0 --> 0.75
    line [0.040, 0.074, 0.100, 0.128, 0.163, 0.220, 0.269, 0.369, 0.411, 0.502, 0.602]
    line [0.043, 0.085, 0.112, 0.162, 0.207, 0.263, 0.323, 0.414, 0.473, 0.594, 0.694]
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
    title "Java Cumulative Input Tokens (Millions) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Input Tokens (M)" 0 --> 28
    line [0.38, 0.74, 1.04, 1.47, 2.00, 3.24, 4.26, 6.48, 7.41, 10.62, 12.68]
    line [0.36, 1.10, 1.34, 2.96, 4.05, 5.43, 7.56, 11.37, 12.72, 19.29, 24.84]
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
    title "Java Tool Steps per Task T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Steps" 0 --> 100
    line [18, 17, 16, 22, 21, 32, 32, 45, 24, 51, 54]
    line [26, 32, 30, 48, 40, 48, 55, 73, 51, 87, 87]
```

### 4. Largest `.java` File LOC at `T11` (With Python Reference)

> **Color legend:** 🔵 **Blue (`#2563eb`)** = Largest single source file LOC at `task_11` (lower means less monolith concentration)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta horizontal
    title "Largest Source File LOC at T11 (Java vs. Python Ref)"
    x-axis ["py:hints+map", "java:guided", "java:unguided", "py:unguided"]
    y-axis "LOC" 0 --> 4400
    bar [419, 650, 3663, 4089]
```

---

## Why We Stopped at `T11` & Important Caveats

- **Window matches `exp03`:** Stopping at `task_11` (`45/45` active scenarios) keeps spend bounded while testing the initial foundation plus three cross-cutting tasks (`task_09`..`task_11`).
- **`n=1` per arm:** Treat cost and first-pass differences cautiously until repeated across `n=2-3` runs.
- **Peak vs. off-peak billing:** Runs used a uniform Wednesday peak rate table (`$0.30 / $0.006 / $1.20` per 1M) across peak and off-peak hours (`04:00-06:00` UTC). Compare across arms and experiments primarily on tokens (`tokens_in`, `cached_tokens`, `tokens_out`, `reasoning_tokens`).
- **Blueprint parity vs. Python:**
  - `java-dev-one-gate`'s `check.py` does **not** run Python's `hooks.py` (`INVARIANT_HOOK` / `run_hook: true` ledger invariant checks).
  - `metrics.py` emits file/line counts only (no AST cyclomatic complexity or Maintainability Index).

---

## Run Setup & Provenance

| Field | Value |
| --- | --- |
| **Runner** | `agenttrial==1.0.0` |
| **Suite snapshot** | [`codebase-decay-b2b-retail-java-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-java-compact-v1) ([PR #12](https://github.com/hamednourhani/agenttrial-suites/pull/12), `suite_sha256: 76dfe9ffcb7e`) - full hashes in [`provenance.yaml`](provenance.yaml) |
| **Blueprint** | [`java-dev-one-gate`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/longitudinal/java-dev-one-gate) |
| **Model** | `deepseek-flash` -> `DeepSeek-V4.1-Flash-1214` (checked `2026-12-30 UTC`) |
| **Pricing table (USD / 1M)** | Uniform Wednesday peak table: `$0.30` uncached · `$0.006` cached · `$1.20` output (off-peak equiv = `peak / 2`) |
| **Limits (both arms identical)** | `TEMPERATURE=0.0`, `MAX_RESPONSE_TOKENS=16384`, `MAX_TASK_TOKENS=20000000`, `STEP_CAP=150`, `REQUEST_TIMEOUT=240`, `PROVIDER_RETRIES=5` |
| **Workspace bundles** | Verified `unguided` and `guided` bundles (`task_01..task_11`) in [`history/README.md`](history/README.md) |
