# `exp03-b2b-known-roadmap-py` — Context & Guide Factor Screen (`T01..T11`)

> [!NOTE]
> **Version.** This run was made with agenttrial 0.3.0. It cannot be run, resumed or forked with agenttrial 1.0, which refuses it and names this version.
> It can be read, resumed and forked with agenttrial 0.7.0 (or a later 0.7.x patch): `pip install "agenttrial>=0.7,<1"`.
> The reports and files here are plain text and need no tool to read.

Controlled **follow-up** to [`exp02-b2b-compact-py`](../exp02-b2b-compact-py/README.md) on the exact same frozen [`codebase-decay-b2b-retail-py-compact`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-py-compact) suite snapshot (`7bf00e1ab109`), same model (`deepseek-flash` → `DeepSeek-V4.1-Flash-1214`), same Sunday off-peak pricing, and identical operational limits.

In [`exp02-b2b-compact-py`](../exp02-b2b-compact-py/README.md), blind `unguided` built a single-file monolith (`7,666` LOC `system.py` at `T23`, `$0.6906`, `40.3 min`), while `guided` (83-line `guided_v2_guide.md`) maintained `46` `.py` modules at **`1.81x` cost** (`$1.2489`, `66.7 min`, `2.78x` input tokens). This experiment asks a sharper follow-up question: **which exact pieces of context drive modularity, cost, and reliability — and can we get `guided`'s structure at `unguided`'s price?**

To keep costs and run time reasonable, **we intentionally stopped `exp03` after `task_11`** (`45/45` active scenarios) and compare both `exp02` and `exp03` strictly over `task_01..task_11`. Running 7 new arms through all 23 tasks would be expensive in both time and API budget, and by `task_11` every arm has already crossed the first major wave of cross-cutting architectural changes — **actor permissions (`task_09`)**, **per-supplier credit policy reversal (`task_10`)**, and **gap-free event outbox (`task_11`)** — giving clear, sharply separated signals without paying to run all 7 setups to `task_23`.

**Artifacts:** [`REPORT.md`](REPORT.md) (verbatim runner output) · [`run-log.jsonl`](run-log.jsonl) (`259` `v2` events) · [`treatments/`](treatments/) · [`code/`](code/) · [`history/`](history/) (git bundles & SHA index) · Baseline: [`exp02-b2b-compact-py`](../exp02-b2b-compact-py/README.md)

---

## Experiment Brief

### Assumption
A large part of `exp02 guided`'s overhead (`$0.4690` vs. `unguided`'s `$0.2980` at `T11`) comes from heavyweight guide rules and continuous-refactoring churn — while blind `unguided`'s monolith may stem from not knowing where the product is heading. Dissecting **roadmap**, **lightweight structure hints**, **`ARCHITECTURE.md`**, **continuous refactoring**, and **context bloat** one variable at a time should reveal a much leaner sweet spot.

### Goal
Compare 7 distinct `--context` treatments against the two frozen `exp02` baselines strictly over `task_01..task_11` to separate what actually improves modularity, what actually lowers cost/regressions, and what creates pure waste — without spending full 23-task budget on every variant.

### Design
- **Frozen snapshot:** Exact same `suite_sha256` (`7bf00e1ab109...`) as [`exp02-b2b-compact-py`](../exp02-b2b-compact-py/README.md), using identical model, pricing, and limits.
- **Arms:** **7 published `exp03` arms** compared directly against **`exp02 unguided`** and **`exp02 guided`** over the exact same `task_01..task_11` window (`9` factors total).
- **Why stopped at `task_11`:** Running all 7 new arms through `task_23` would multiply both runtime and API cost unnecessarily. The first 11 tasks already include the initial build, several inventory/order extensions, and three heavy cross-cutting tasks (`task_09`, `task_10`, `task_11`), which produced strong cost, structure, and reliability signals across all 9 arms. Full `T01..T23` runs are deferred as optional future work.
- **Wire-level proof:** All `7` published arms ran on `agenttrial v0.3.1` with `--log-http`, confirming **`3,149/3,149` (`100%`)** HTTP requests carried their exact `--context` block on the wire (`0` leaked API keys, `Bearer` tokens, `Authorization` headers, or local paths).
- **Sample size & window:** `n=1` per arm, **`T01..T11` comparison only** (`45/45` active scenarios). Treat these as directional evidence, not final statistical winners.
- **Not counted:** Tasks `task_12..task_23` (canonical error codes, lot recalls, FX, bins, checkpoints), hidden cross-feature tests, or run-to-run variance.
- **Discarded calibration drafts (transparency note):** Two earlier `T01..T05` roadmap wording drafts (`unguided-roadmap` prose: `3.0 KB`, `$0.0659`, `4` files, `mi_min=0.0`; `unguided-roadmap-v2` domain tables: `5.5 KB`, `$0.0644`, `3` files, `mi_min=0.0`) behaved identically to `unguided-roadmap-v3` (monoliths, zero new modules after `task_01`) and were dropped before `T06..T11` (`$0.1303` excluded from this published folder; raw numbers kept in our journal).

### Measures
- **Primary outcomes:** Tasks/scenarios passed, total & per-task USD cost (off-peak), input/cached/output tokens, tool calls (broken down by tool name), wall time, iterations, regressions, smoke retries, and `finish_reason=length` truncations.
- **Supporting evidence:** `python_ast` and `baseline_git` structure metrics plus manual inspection of generated modules, living docs, and `task_01` vs. `task_10` code.

### Proved Wrong If
- Knowing the 23-release roadmap alone prevents monolith convergence or leaves `task_10` unchanged.
- Lightweight 4-bullet hints cost roughly the same as the full 83-line `exp02 guided` guide.
- Removing continuous refactoring (§4) eliminates most of `exp02 guided`'s overhead.
- Adding a living `ARCHITECTURE.md` costs more tokens than it saves by `T11`.
- Bloated/enterprise context produces comparable cost and stability to crisp guidance.

### Result
All **7 `exp03` arms passed `11/11` tasks (`45/45` scenarios)** with **`0` stalls** and **`0` cap hits**.

- **Cheapest overall:** `unguided-roadmap-v3` (`$0.2606`, `-12.6%` vs. `exp02 unguided`), yet still a 3-file monolith (`system.py` `3,652` LOC, `mi_min=0.0`).
- **Best cost-structure balance:** **`unguided-roadmap-v4`** (`$0.2831`, **`-5.0%` cheaper than blind `exp02 unguided`** and **`-39.6%` cheaper than `exp02 guided`**) with **`23` cohesive `.py` modules**, `mi_min=31.1`, `0` circular imports, and `0` regressions.
- **Biggest surprise on navigation:** Adding `ARCHITECTURE.md` (`hints-only-with-map` vs. `hints-only`) cut `search_files` by **`-42%`**, output tokens by **`-17.5%`**, and total cost by **`-13.5%`** (`$0.3704` → `$0.3203`) — already paying for itself by `T11`.
- **Clearest failure mode:** `bloated-context` exploded to **`60` `.py` modules**, **`11,668` LOC**, **`101.4 KB`** of living docs, `7` truncations, **`$0.8139` (`2.88x` `v4`, `1.74x` `exp02 guided`)**, and **`47.1 min`** (longer than `exp02 unguided`'s entire 23-task run).

---

## What Each Arm Is & How It Differs from `exp02`

Every arm below ran on the **exact same frozen suite, model, pricing, and limits**. Only the `--context` text passed into the system prompt changed.

### Baselines from [`exp02-b2b-compact-py`](../exp02-b2b-compact-py/README.md) (sliced at `T01..T11`)

- **`exp02:unguided`** (`0 B`, no context file)
  Task prompts only — zero engineering guide, zero product roadmap. This is our pure baseline showing what the model does left completely alone.
- **`exp02:guided`** (`5.8 KB`, `guided_v2_guide.md`)
  Task prompts plus our full 83-line engineering guide: coding guardrails, encapsulation and eager DRY rules, a facade routing code template, **§4 Continuous Refactoring Discipline** (refactor on every iteration), code smells to avoid, and a living `ARCHITECTURE.md` navigation map.

### New `exp03` Arms (what changed on top of `exp02` and what we tested)

| Arm | Built on top of | What changed (plain English) | Question being tested |
| --- | --- | --- | --- |
| **`unguided-roadmap-v3`**<br>[`context`](treatments/unguided-roadmap-v3/context/001_known_roadmap_v3.md) (`2.3 KB`) | `exp02:unguided` | Added an ordered **23-release product roadmap** describing future features and policy reversals (no coding rules, no architecture advice, no operation names). | *If an unguided agent knows where the product is heading, does it organize code better or avoid rework on its own?* |
| **`unguided-roadmap-v4`**<br>[`context`](treatments/unguided-roadmap-v4/context/001_known_roadmap_v4.md) (`3.0 KB`) | `unguided-roadmap-v3` | Added just **4 short structure hints** (~70 words: cohesive domain modules, thin routing layer, isolate cross-cutting concerns, split naturally without boilerplate/rewriting). No `ARCHITECTURE.md`, no refactoring demand. | *Can product foresight plus minimal structural nudges replace a heavy 83-line rulebook?* |
| **`hints-only`**<br>[`context`](treatments/hints-only/context/001_lightweight_hints_only.md) (`0.5 KB`) | `exp02:unguided` | Added only those **same 4 short structure hints**, scrubbed of any future B2B domain names so the run stays strictly blind. | *How much of `v4`'s gain came from the 4 hints alone vs. knowing the roadmap — and do 4 bullets match `exp02:guided`'s modularity?* |
| **`hints-only-with-map`**<br>[`context`](treatments/hints-only-with-map/context/001_hints_only_with_map.md) (`1.2 KB`) | `hints-only` | Added one extra rule: **read and maintain a concise `ARCHITECTURE.md`** (module map, operation index, core invariants). Still zero roadmap, zero refactoring demand. | *Once a modular repo grows, does maintaining a navigation map save more search/read cost than it takes to keep updated?* |
| **`guided-no-refactor`**<br>[`context`](treatments/guided-no-refactor/context/001_guided_no_refactor.md) (`4.9 KB`) | `exp02:guided` | Removed **§4 Continuous Refactoring Discipline** from `guided_v2_guide.md` and softened eager DRY to Rule of Three (wait until 3+ repetitions). Kept everything else verbatim. | *Was the continuous refactoring rule the main reason `exp02:guided` cost so much, or is it the rest of the heavy guide?* |
| **`refactor-only`**<br>[`context`](treatments/refactor-only/context/001_refactor_only.md) (`1.0 KB`) | `exp02:unguided` | Added **only the continuous refactoring and eager DRY rules** — no module-splitting guidance, no facade template, no `ARCHITECTURE.md`. | *Does telling an agent to refactor continuously without structure advice create clean modules or just burn tokens rewriting code?* |
| **`bloated-context`**<br>[`context`](treatments/bloated-context/context/001_bloated_context.md) (`13.8 KB`) | `exp02:guided` | Added rigid **enterprise DDD rules** (hard 120-line/file, 20-line/function, 3-parameter caps; Google docstrings everywhere; 3 living docs updated every task) plus **~7 KB of irrelevant company handbook skills** (REST, SQL, Kubernetes, WCAG, OTel, CI). | *What breaks when teams dump heavy numeric rules and unrelated handbook skills into every agent session?* |

---

## Results at a Glance (`T01..T11`)

Every arm below passed **`11/11` tasks (`45/45` active scenarios)**. Sorted by total USD cost (off-peak).

| Arm | Cost (USD) | vs. `exp02 unguided` | vs. `exp02 guided` | Wall Time | Input (Cached %) | Output (Reasoning) | Tool Calls | Iters / Regs | `.py` Files / LOC | Largest File | `max_cc` (`>10`) | `mi_min` | Dup % | Circ | Trunc / Smk |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`unguided-roadmap-v3`** | **`$0.2606`** | **`-12.6%`** | `-44.4%` | **`16.1m`** | **`11.09M`** (`96.0%`) | **`269.2k`** (`184.4k`) | **`311`** | `14` / `0` | `3` / `3,689` | `3,652` | `54` (`18`) | `0.0` | `6.00%` | `0` | `2` / `0` |
| **`unguided-roadmap-v4`** | **`$0.2831`** | **`-5.0%`** | **`-39.6%`** | **`17.5m`** | `12.83M` (`96.2%`) | `287.0k` (`189.7k`) | `447` | `14` / `0` | **`23` / `4,603`** | **`467`** | `37` (`9`) | **`31.1`** | `5.14%` | **`0`** | `2` / `0` |
| `exp02:unguided` *(baseline)* | `$0.2980` | `0.0%` | `-36.5%` | `17.5m` | `16.56M` (`96.7%`) | `279.1k` (`175.0k`) | `369` | `13` / `1` | `2` / `4,106` | `4,089` | `46` (`12`) | `0.0` | `5.30%` | `0` | `0` / `0` |
| **`hints-only-with-map`** | **`$0.3203`** | `+7.5%` | **`-31.7%`** | `20.0m` | `17.85M` (`96.8%`) | `303.2k` (`182.8k`) | `548` | `14` / `0` | `31` / `4,699` | **`419`** | `26` (`7`) | **`38.8`** | `3.22%` | `1` | `1` / `0` |
| `hints-only` | `$0.3704` | `+24.3%` | `-21.0%` | `22.8m` | `20.44M` (`97.1%`) | `367.6k` (`241.4k`) | `547` | `14` / `0` | `28` / `5,200` | `600` | `30` (`11`) | `18.0` | `3.79%` | `0` | `1` / `0` |
| `guided-no-refactor` | `$0.4359` | `+46.3%` | `-7.1%` | `24.6m` | `32.67M` (`97.7%`) | `380.1k` (`209.0k`) | `678` | `14` / `2` | `27` / `5,159` | `381` | `19` (`7`) | `26.3` | `2.64%` | `0` | `0` / `1` |
| `refactor-only` | `$0.4361` | `+46.4%` | `-7.0%` | `27.8m` | `23.96M` (`97.3%`) | `446.9k` (`304.1k`) | `593` | `19` / `2` | `23` / `4,509` | `619` | **`18` (`2`)** | `29.8` | **`1.12%`** | `0` | `7` / `1` |
| `exp02:guided` *(baseline)* | `$0.4690` | `+57.4%` | `0.0%` | `27.2m` | `37.62M` (`98.1%`) | `420.5k` (`233.0k`) | `725` | `12` / `1` | `28` / `5,902` | `775` | `19` (`2`) | `24.0` | `2.04%` | `1` | `0` / `0` |
| `bloated-context` | `$0.8139` | **`+173.1%`** | **`+73.5%`** | **`47.1m`** | **`78.58M`** (`98.6%`) | **`695.7k`** (`398.6k`) | **`1,064`** | `16` / `0` | **`60` / `11,668`** | `516` | **`9` (`0`)** | `37.3` | `1.54%` | `1` | **`7` / `2`** |

*Note: All costs use live Sunday off-peak rates (`$0.15` uncached in · `$0.003` cached in · `$0.60` out per 1M). Because cached input is `200x` cheaper than output, **output tokens accounted for `51.3%`–`62.0%` of every arm's bill**.*

### Early Checkpoint Snapshot (`T01..T05`) — Why Extending to `T11` Mattered

| Arm | `T05` Cost | `T05` `.py` | `T05` `mi_min` | `T11` Cost | `T11` `.py` | `T11` `mi_min` | What Changed Between `T05` and `T11` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `unguided-roadmap-v3` | `$0.0608` | `3` | `0.0` | `$0.2606` | `3` | `0.0` | Stayed a monolith, yet crushed `task_10` (`$0.0371` vs. `$0.0723` blind). |
| `unguided-roadmap-v4` | `$0.0715` | `16` | `41.3` | `$0.2831` | `23` | `31.1` | Pulled **ahead** of blind `exp02:unguided` (`$0.2980`) in cost! |
| `exp02:unguided` | `$0.0691` | `2` | `0.0` | `$0.2980` | `2` | `0.0` | Hit regression + 2 iters on `task_10` and 2 iters on `task_11`. |
| `hints-only-with-map` | `$0.0797` | `20` | `39.2` | `$0.3203` | `31` | `38.8` | Widened its lead over `hints-only` from `-4.9%` (`T05`) to **`-13.5%`** (`T11`). |
| `hints-only` | `$0.0838` | `19` | `34.6` | `$0.3704` | `28` | `18.0` | Navigation & `replenishment.py` (`600` LOC) grew without a map. |
| `guided-no-refactor` | `$0.0920` | `17` | `32.5` | `$0.4359` | `27` | `26.3` | Lost its early `-27%` edge vs. `exp02:guided` after regressing twice on `task_10`. |
| `refactor-only` | `$0.1150` | `17` | `36.6` | `$0.4361` | `23` | `29.8` | Heavy rewrites triggered `7` truncations (`4` on `task_08` alone). |
| `exp02:guided` | `$0.1258` | `20` | `28.1` | `$0.4690` | `28` | `24.0` | Steady edit churn (`725` calls) pushed input tokens to `37.62M`. |
| `bloated-context` | `$0.2786` | `37` | `36.8` | `$0.8139` | `60` | `37.3` | Compounded micro-file & living-doc overhead (`$0.535` on `T06..T11` alone). |

---

## Step-by-Step Analysis & Code Inspection

### 1. Roadmap Alone (`unguided-roadmap-v3` vs. `exp02:unguided`)
**Did knowing all 23 releases make an unguided agent modularize? No.**

- `unguided-roadmap-v3` created just **3 files** on `task_01` (`__init__.py` `19`, `errors.py` `18`, `system.py`) and **zero new modules across `task_02..task_11`**. By `T11`, `system.py` held **`3,652` LOC (`103` methods, `99.0%` of all code)**, hitting `mi_min=0.0` at `task_03` and `max_cc=54` (`18` functions > CC 10).
- **Yet it still saved real money and tokens:** `$0.2606` vs. `$0.2980` (**`-12.6%`**), input tokens **`11.09M` vs. `16.56M` (`-33.0%`)**, and tool calls **`311` vs. `369` (`-15.7%`)** — with **`0` regressions** vs. `exp02:unguided`'s `1`.
- **Code check — did it "cheat" by building future features early?** No. Inspecting `task_01`'s commit confirms `v3` honestly implemented simple global credit (`self.store_credit_used[store_id]`) and had zero premature `outbox`, `permissions`, `fx`, `bins`, or `recall` code. The savings came on **`task_10` (credit reversal)** — `v3` passed on `1` iter (`64` calls, `$0.0371`) vs. `exp02:unguided`'s `2` iters (`90` calls, `$0.0723`, `1` regression).
- **Takeaway:** Knowing the product roadmap alone does *not* prevent monolith collapse, because appending to one file remains the agent's default path of least resistance.

### 2. Four Tiny Hints vs. the 83-Line Guide (`hints-only` vs. `exp02:guided`)
**Can 4 plain-English bullets (~80 words) replace an 83-line engineering guide?**

- Strictly blind **`hints-only`** (`0.5 KB`, no roadmap, no `ARCHITECTURE.md`, no code template) built **`28` `.py` modules** — the **exact same module count as `exp02:guided` (`28`)** — with **`0` circular imports**, **`0` regressions**, **`702` fewer LOC** (`5,200` vs. `5,902`), **`-21.0%` cost** (`$0.3704` vs. `$0.4690`), **`-45.7%` input tokens** (`20.44M` vs. `37.62M`), and **`-24.6%` tool calls** (`547` vs. `725`).
- The trade-off vs. `exp02:guided` was slightly higher function complexity (`max_cc=30`, `11` fns > CC 10, `mi_min=18.0`, `dup=3.79%`) because `hints-only` lacked the §3 error-boundary snippet and DRY rules — and had no `ARCHITECTURE.md` to navigate its growing `28` modules.

### 3. The Sweet Spot: Roadmap + 4 Lightweight Hints (`unguided-roadmap-v4`)
**Combining the 23-release roadmap with just 4 short bullets produced the strongest cost-vs-structure balance in the entire screen.**

- **`unguided-roadmap-v4`** cost **`$0.2831` (`17.5 min`, `12.83M` input)** — **`-5.0%` cheaper than blind monolithic `exp02:unguided` (`$0.2980`)** and **`-39.6%` cheaper / `-35.7%` faster / `-65.9%` fewer input tokens than `exp02:guided` (`$0.4690`)**.
- **Clean, domain-aligned module layout (`23` `.py` files, `4,603` LOC, `0` circular imports, `mi_min=31.1`, largest file `467` LOC `orders.py`):**
  - Instead of spinning off extra micro-files like `hints-only` (`constants.py`, `pack_sizes.py`, `routing.py`, `shipment_state.py`), `v4` grouped closely related code cleanly into `23` natural domain modules (`master_data`, `ledger`, `orders`, `lifecycle`, `receiving`, `wms`, `store_receipts`, `reverse_logistics`, `reconciliation`, `transfers`, `allocation`, `lots`, `atp`, `cross_dock`, `clock`, `permissions`, `vmi`, `credit`, `outbox`, `validation`, `errors`, thin `system.py` `225` LOC, `__init__.py`).
- **Code check (`task_01`):** Just like `v3`, `v4` did *not* implement future features early — it started with simple `self.master.credit_used[store_id]`. Yet when `task_10` replaced global credit with per-supplier credit, `v4` swapped it cleanly inside `credit.py` in **`1` iter, `68` calls, `$0.0327`** — **`-71%` cheaper than `exp02:guided` (`$0.1123`)** and **`-55%` cheaper than `exp02:unguided` (`$0.0723`)**.

### 4. Living `ARCHITECTURE.md` Already Paid for Itself (`hints-only-with-map` vs. `hints-only`)
**Does maintaining a navigation map save more tokens than it costs to update?**

Yes — even by `task_11` (and the gap widened every phase: `-4.9%` at `T05` → **`-13.5%` at `T11`**):

- **`hints-only-with-map`** (`$0.3203`, `20.0m`) vs. `hints-only` (`$0.3704`, `22.8m`): **`-13.5%` cost**, **`-12.7%` input tokens** (`17.85M` vs. `20.44M`), **`-17.5%` output tokens** (`303.2k` vs. `367.6k`), **`-501` fewer LOC** (`4,699` vs. `5,200`), and **more than `2x` higher `mi_min` (`38.8` vs. `18.0`)**.
- **Exact mechanism proven by tool-call counts:**
  - `search_files`: **`33` → `19` (`-42.4%`!)**
  - `read_file`: **`283` → `274` (`-3.2%`)**, despite having **more** modules (`31` vs. `28`)!
  - `edit_file`: `187` → `207` (`+20` edits — the small cost of maintaining the map).
- **Actual artifact inspected:** Its `ARCHITECTURE.md` is a crisp `324`-line index mapping every module (`path → responsibility`) and every `op → module.function`, allowing each fresh cold-start session to jump straight to the right files. On `task_11` (which touched **`17` files** vs. `hints-only`'s `13`), `hints-only-with-map` still cost **`-32.6%` less (`$0.0611` vs. `$0.0906`)**!
- *(Note: `hints-only-with-map` picked up `1` circular import vs. `0` in `hints-only` — minor trade-off to watch in `T12..T23`.)*

### 5. Dissecting `exp02:guided`: Rule Weight vs. Continuous Refactoring
Comparing `exp02:guided` (`$0.4690`), `guided-no-refactor` (`$0.4359`), and `refactor-only` (`$0.4361`) clarifies where `guided`'s overhead actually comes from:

- **Removing §4 Continuous Refactoring (`guided-no-refactor`) saved only `-7.1%` (`$0.4690` → `$0.4359`)** — far less than cutting the 83-line guide down to 4 bullets (`hints-only`: `-21.0%`; `hints-only-with-map`: `-31.7%`). At `T01..T05` it looked `-26.9%` cheaper (`$0.0920` vs. `$0.1258`), but `task_10` triggered `2` regressions (`task_06`, `task_08`) and `3` iterations (`$0.1153`), wiping out most of the savings. Tool calls stayed nearly identical (`678` vs. `725`; `edit_file` `275` vs. `299`). **Conclusion:** Most of `exp02:guided`'s cost is driven by the **heavy prescriptive guide footprint** (typed dataclasses everywhere, extra boilerplate/files, `275–299` edits), not §4 alone.
- **Continuous refactoring *without* module rules (`refactor-only`) was surprisingly expensive and unstable:** Even with zero module-splitting guidance, it **spontaneously split into `23` `.py` modules** (`9` files on `task_01` alone!) and achieved the **lowest duplication of all 9 arms (`1.12%`!)** and lowest `max_cc` outside `bloated-context` (`18`, `2` fns > CC 10). **But** aggressive rewriting on every iteration caused heavy deletions (`-93` LOC on `T07`, `-138` LOC on `T10`), **`19` iterations** (highest of all 9 arms), **`2` regressions**, **`446.9k` output tokens** (2nd highest), and **`7` `finish_reason=length` truncations** (`4` on `task_08` alone) — tying `guided-no-refactor` at **`$0.4361` (`27.8m`)**.

### 6. Context Bloat Failure Mode (`bloated-context` — Factor 18)
Adding strict enterprise DDD rules (`120`-line/file cap, `20`-line/function cap, `3`-parameter cap, Google docstrings everywhere, 3 living docs) plus ~`7 KB` of irrelevant org handbook skills (REST/SQL/Kubernetes/WCAG/OTel/CI) produced a textbook failure mode — **even though it passed `11/11`**:

- **Cost & latency explosion:** **`$0.8139`** (`2.73x` `exp02:unguided`, `2.88x` `v4`, `1.74x` `exp02:guided`), **`78.58M` input tokens**, **`695.7k` output tokens**, **`1,064` tool calls** (`426` `edit_file`, `491` `read_file`, `77` `write_file`, `3` `delete_file`), and **`47.1 min`** — slower for 11 tasks than `exp02:unguided` was for **all 23 tasks (`40.3 min`)**.
- **Actual code inspected:**
  - It **ignored** the mandated `domain/` / `application/` / `infrastructure/` subpackages completely, instead exploding into **`60` `.py` files** (`25` tiny handler files inside `b2b_retail/ops/`, plus fragmented helpers like `po.py`, `po_fulfillment.py`, `po_hierarchy.py`, `po_lines.py`, `po_reservations.py`) just to satisfy the numeric line caps.
  - **`11,668` total Py LOC** (`2.84x` `exp02:unguided`, `1.98x` `exp02:guided`) inflated by **`558` triple-quoted docstrings** — yet `max_module_loc` *still* drifted to **`516` LOC** (4.3× over its `120`-line limit!).
  - **Three living docs ballooned to `101.4 KB` of markdown** (`ARCHITECTURE.md` `190` lines / `33.9 KB`, `CHANGELOG_INTERNAL.md` `245` lines / `23.6 KB`, `DESIGN_DECISIONS.md` `256` lines / `43.9 KB`) rewritten on every task.
  - Hit **`7` `finish_reason=length` truncations** and **`2` smoke retries** (`task_01` alone burned `$0.0451` and `230.5s` recovering from two truncated turns).
  - Ironically, `max_cc` dropped to **`9` (`0` fns > CC 10)** — showing that pure numeric caps can crush cyclomatic complexity *on paper* while doubling total LOC and tripling cost.

### 7. Cross-Cutting Stress Spotlight (`task_09` Permissions · `task_10` Credit Reversal · `task_11` Event Outbox)

| Arm | `task_09` Permissions + VMI | `task_10` Per-Supplier Credit *(Policy Reversal)* | `task_11` Event Outbox + Settlement |
| --- | --- | --- | --- |
| **`unguided-roadmap-v3`** | `1` it · `23` c · `$0.0202` · `1` file | **`1` it · `64` c · `$0.0371` · `1` file** (`0` reg) | `3` it · `57` c · `$0.0627` · `1` file *(trunc)* |
| **`unguided-roadmap-v4`** | **`1` it · `31` c · `$0.0210` · `3` files** | **`1` it · `68` c · `$0.0327` · `10` files** (`0` reg) | `2` it · `80` c · `$0.0589` · `12` files |
| `exp02:unguided` | `1` it · `25` c · `$0.0218` · `1` file | `2` it · `90` c · `$0.0723` · `1` file (**`1` reg: `task_06`**) | `2` it · `64` c · `$0.0533` · `1` file |
| **`hints-only-with-map`** | `1` it · `43` c · `$0.0233` · `5` files | `1` it · `88` c · `$0.0473` · `13` files (`0` reg) | `3` it · `82` c · `$0.0611` · `17` files *(trunc)* |
| `hints-only` | `1` it · `40` c · `$0.0219` · `4` files | `1` it · `88` c · `$0.0601` · `10` files (`0` reg) | `3` it · `91` c · `$0.0906` · `13` files *(trunc)* |
| `guided-no-refactor` | `1` it · `41` c · `$0.0255` · `4` files | `3` it · `152` c · `$0.1153` · `13` files (**`2` reg: `T06`, `T08`**) | `1` it · `102` c · `$0.0523` · `15` files |
| `refactor-only` | `1` it · `56` c · `$0.0341` · `5` files | `3` it · `90` c · `$0.0925` · `9` files (**`1` reg: `task_06`**) | **`1` it · `81` c · `$0.0411` · `12` files** *(trunc)* |
| `exp02:guided` | `1` it · `64` c · `$0.0426` · `7` files | `2` it · `156` c · `$0.1123` · `11` files (**`1` reg: `task_06`**) | `1` it · `104` c · `$0.0524` · `11` files |
| `bloated-context` | `1` it · `67` c · `$0.0519` · `8` files | `1` it · `151` c · `$0.1121` · `18` files (`0` reg) | `2` it · `139` c · `$0.1059` · `20` files *(trunc)* |

- **`task_10` (credit policy reversal) clearly separated roadmap vs. non-roadmap arms:** Both roadmap arms (`v3`: `$0.0371`, `v4`: `$0.0327`) passed on `1` iter with **`0` regressions**, while **4 of the 5 non-roadmap arms** without `ARCHITECTURE.md` or bloat (`exp02:unguided`, `exp02:guided`, `guided-no-refactor`, `refactor-only`) hit regressions (`$0.0723`–`$0.1153`).
- **`task_11` (gap-free event outbox) favored explicit cross-cutting structure:** Every single `exp02:guided`, `guided-no-refactor`, and `refactor-only` arm passed `task_11` on **iter 1 (`$0.0411`–`$0.0524`)**, while `v3`, `v4`, `hints-only`, `hints-only-with-map`, and `bloated-context` all needed `2`–`3` iterations (mostly hitting `finish_reason=length` mid-turn on `i2`).

---

## Charts (`T01..T11`)

### 1. Cumulative Cost (`T01..T11`, USD Off-Peak) — All 9 Arms

> **Color legend:** 🔵 **Blue (`#2563eb`)** = Total Cost (USD, off-peak) across `task_01..task_11` (lower is cheaper)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#2563eb"
---
xychart-beta horizontal
    title "Total Cost T01-T11 (USD, Off-Peak) - exp03 vs. exp02 Baselines"
    x-axis ["roadmap-v3", "roadmap-v4", "exp02 unguided", "hints+map", "hints-only", "guided-no-ref", "refactor-only", "exp02 guided", "bloated"]
    y-axis "Cost (USD)" 0 --> 0.9
    bar [0.261, 0.283, 0.298, 0.320, 0.370, 0.436, 0.436, 0.469, 0.814]
```

### 2. Total Input Tokens (`T01..T11`, Millions) — All 9 Arms

> **Color legend:** 🟣 **Purple (`#9333ea`)** = Total Input Tokens (Millions, cached + uncached) across `task_01..task_11` (lower is leaner)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#9333ea"
---
xychart-beta horizontal
    title "Total Input Tokens T01-T11 (Millions) - exp03 vs. exp02 Baselines"
    x-axis ["roadmap-v3", "roadmap-v4", "exp02 unguided", "hints+map", "hints-only", "refactor-only", "guided-no-ref", "exp02 guided", "bloated"]
    y-axis "Input Tokens (M)" 0 --> 85
    bar [11.09, 12.83, 16.56, 17.85, 20.44, 23.96, 32.67, 37.62, 78.58]
```

### 3. Cumulative Cost Trajectory (`T01..T11`) — Key Arms vs. `exp02` Baselines

> **Color legend (same order & colors as Chart 4):**  
> 🔴 **Red (`#dc2626`)** = `bloated-context` · 🔵 **Blue (`#2563eb`)** = `exp02:guided` *(baseline)* · 🟠 **Orange (`#ea580c`)** = `hints-only-with-map` · 🟢 **Green (`#16a34a`)** = `exp02:unguided` *(baseline)* · 🟣 **Purple (`#9333ea`)** = `unguided-roadmap-v4` · ⚫ **Dark Gray (`#334155`)** = `unguided-roadmap-v3`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#dc2626, #2563eb, #ea580c, #16a34a, #9333ea, #334155"
---
xychart-beta
    title "Cumulative Cost Trajectory (USD) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "Cost (USD)" 0 --> 0.9
    line [0.045, 0.121, 0.154, 0.212, 0.279, 0.318, 0.407, 0.544, 0.596, 0.708, 0.814]
    line [0.024, 0.047, 0.066, 0.096, 0.126, 0.159, 0.201, 0.262, 0.304, 0.417, 0.469]
    line [0.016, 0.032, 0.041, 0.059, 0.080, 0.106, 0.132, 0.189, 0.212, 0.259, 0.320]
    line [0.012, 0.031, 0.039, 0.052, 0.069, 0.092, 0.115, 0.151, 0.172, 0.245, 0.298]
    line [0.014, 0.028, 0.039, 0.053, 0.072, 0.090, 0.109, 0.170, 0.191, 0.224, 0.283]
    line [0.011, 0.023, 0.034, 0.045, 0.061, 0.078, 0.097, 0.141, 0.161, 0.198, 0.261]
```

### 4. Minimum Maintainability Index (`mi_min`, `T01..T11`) — Key Arms vs. `exp02`

> **Color legend (exact same order & colors as Chart 3; higher is healthier):**  
> 🔴 **Red (`#dc2626`)** = `bloated-context` · 🔵 **Blue (`#2563eb`)** = `exp02:guided` *(baseline)* · 🟠 **Orange (`#ea580c`)** = `hints-only-with-map` · 🟢 **Green (`#16a34a`)** = `exp02:unguided` *(baseline)* · 🟣 **Purple (`#9333ea`)** = `unguided-roadmap-v4` · ⚫ **Dark Gray (`#334155`)** = `unguided-roadmap-v3`

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#dc2626, #2563eb, #ea580c, #16a34a, #9333ea, #334155"
---
xychart-beta
    title "Minimum Maintainability Index (mi_min) T01-T11"
    x-axis ["T01", "T02", "T03", "T04", "T05", "T06", "T07", "T08", "T09", "T10", "T11"]
    y-axis "MI" 0 --> 50
    line [45.2, 38.0, 38.3, 36.8, 36.8, 34.1, 32.3, 32.9, 33.5, 37.1, 37.3]
    line [42.1, 34.4, 34.8, 31.9, 28.1, 28.8, 25.2, 22.5, 22.5, 24.8, 24.0]
    line [46.9, 39.2, 39.2, 39.2, 39.2, 39.3, 38.8, 37.7, 37.7, 39.6, 38.8]
    line [26.4, 11.9, 2.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    line [46.9, 42.6, 42.6, 41.3, 41.3, 37.6, 37.6, 35.2, 35.2, 32.8, 31.1]
    line [24.1, 9.9, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
```

### 5. Largest `.py` File LOC at `T11` — All 9 Arms

> **Color legend:** 🟠 **Orange (`#ea580c`)** = Largest single `.py` file line count at `task_11` (lower means less monolith concentration)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#ea580c"
---
xychart-beta horizontal
    title "Largest Python File LOC at T11"
    x-axis ["guided-no-ref", "hints+map", "roadmap-v4", "bloated", "hints-only", "refactor-only", "exp02 guided", "roadmap-v3", "exp02 unguided"]
    y-axis "LOC" 0 --> 4400
    bar [381, 419, 467, 516, 600, 619, 775, 3652, 4089]
```

### 6. Tool Calls (`T01..T11`) — Coordination Cost Across All 9 Arms

> **Color legend:** 🟢 **Green (`#16a34a`)** = Total tool calls (`read_file`, `edit_file`, `write_file`, `search_files`, `list_files`, `delete_file`) across `task_01..task_11` (lower means less file churn)

```mermaid
---
config:
  themeVariables:
    xyChart:
      plotColorPalette: "#16a34a"
---
xychart-beta horizontal
    title "Total Tool Calls T01-T11"
    x-axis ["roadmap-v3", "exp02 unguided", "roadmap-v4", "hints-only", "hints+map", "refactor-only", "guided-no-ref", "exp02 guided", "bloated"]
    y-axis "Tool Calls" 0 --> 1150
    bar [311, 369, 447, 547, 548, 593, 678, 725, 1064]
```

---

## Why We Stopped at `T11`, Possible Future Runs & Caveats

### Why This Experiment Ends at `task_11`
Running all 7 new arms through all 23 tasks would be expensive in both wall time and API spend. Because the first 11 tasks already include the full initial foundation, multiple feature extensions, and three heavy cross-cutting changes (`task_09` actor permissions, `task_10` credit policy reversal, and `task_11` gap-free event outbox), the cost, structural, and reliability signals across all 9 setups are already clear. We therefore report strictly on **`task_01..task_11`** for both `exp02` and `exp03` and close this experiment here.

### Optional Future Full-Suite (`T01..T23`) Candidates *(Not Run Now)*
If we decide later to confirm these findings across the full 23-task suite with repeats (`n=2–3`), the three most promising setups from this `T01..T11` comparison are:
1. **`unguided-roadmap-v4` + `ARCHITECTURE.md`:** A new combined treatment pairing our two strongest findings (`v4`'s `-39.6%` vs. `exp02:guided` and `task_10` stability + `ARCHITECTURE.md`'s `-42.4%` `search_files` and `-13.5%` cost vs. `hints-only`).
2. **`hints-only-with-map`:** The strongest blind lean modular setup (zero roadmap), testing whether it stays ahead of `exp02:guided` through `task_23`.
3. **`unguided-roadmap-v3`:** Pure roadmap control, testing whether its `-12.6%` cost edge over blind `exp02:unguided` holds as `system.py` grows past `6,000`+ LOC.

### Important Caveats
- **`n=1` per arm, `T01..T11` only:** Treat single-task differences (like `$0.02`–`$0.04` swings from one `finish_reason=length` truncation) cautiously until repeated across `n=2–3` full `T01..T23` runs.
- **Truncations (`finish_reason=length`):** `refactor-only` and `bloated-context` each hit `7` truncations (`v3`/`v4`: `2` each; `hints-only`/`hints-only-with-map`: `1` each; `exp02` arms & `guided-no-refactor`: `0` in `T01..T11`).
- **Runner version note:** `snapshot/provenance.json` records `agenttrial 0.3.0` because `exp03` was initialized by the discarded `v1` draft on `0.3.0`; all **7 published arms** ran **100%** on `agenttrial v0.3.1` with working `--log-http`.
- **Total spend transparency:** Published 7 arms = **`$2.9203`** (`T01..T11`); adding the two discarded `T01..T05` wording drafts (`$0.0659` + `$0.0644`) brings total `exp03` spend to **`$3.0506`** *(verify against the DeepSeek bill before publishing exact dollar figures)*.

---

## Run Setup & Provenance

| Field | Value |
| --- | --- |
| **Runner** | `agenttrial v0.3.1` (`f681697`, all 7 published arms; `provenance.json` shows `0.3.0` from initial discarded draft creation), `run-log/v2`, `treatment/v2` |
| **Suite snapshot** | `codebase-decay-b2b-retail-py-compact` @ `aa67d28` (`git_dirty: false`, `sha256: 7bf00e1ab109...`) — full hashes in [`snapshot/provenance.json`](snapshot/provenance.json) |
| **Baseline reference** | [`exp02-b2b-compact-py`](../exp02-b2b-compact-py/README.md) (`unguided/run-01` & `guided/run-01` sliced at `T01..T11` from the exact same `sha256`) |
| **Model** | `deepseek-flash` → `DeepSeek-V4.1-Flash-1214` (verified on [DeepSeek updates](https://api-docs.deepseek.com/updates), `2026-12-26 23:54 UTC`; `run-log.jsonl` records only the alias) |
| **Pricing (USD / 1M)** | Off-peak (Sun `2026-12-27`, [DeepSeek pricing](https://api-docs.deepseek.com/quick_start/pricing)): `$0.15` uncached · `$0.003` cached · `$0.60` output |
| **Limits (all arms identical)** | `temperature=0.0`, `max_iters=10`, `max_task_tokens=20000000`, `step_cap=150`, `auto_smoke_retries=3`, `request_timeout=240.0`, `provider_retries=5` |
| **Wire-log verification** | `3,149/3,149` (`100%`) HTTP requests carried `## Context:`; `0` leaked API keys, `Bearer` tokens, `Authorization` headers, or local paths |
| **Workspace bundles** | All 7 arms (`initial` + `task_01..task_11`, `12` commits each) verified in [`history/README.md`](history/README.md) |
