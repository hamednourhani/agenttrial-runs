# exp05-b2b-compact-go (Go, tasks 01-11, unguided vs guided)

## Setup

- **Suite:** [`codebase-decay-b2b-retail-go-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-go-compact-v1) (in `agenttrial-suites`, added by its PR #12)
- **Blueprint:** `go-dev-one-gate`
- **Runner:** `agenttrial==1.0.0`
- **Model alias:** `deepseek-flash` (served version `DeepSeek-V4.1-Flash-1214`, checked 2026-12-30 UTC)
- **Arms:**
  - `unguided`: baseline (no guide)
  - `guided`: 4 lightweight structure hints + living `ARCHITECTURE.md` (`hints_only_with_map.md`)
- **Pricing table used (uniform across arms):** Wednesday peak tier (`$0.30` uncached / `$0.006` cached / `$1.20` output per 1M tokens). Because DeepSeek rates halve during off-peak hours (`04:00-06:00` and `10:00-01:00` UTC), always compare arms on tokens and note the off-peak equivalent (`peak / 2`).
- **Limits (identical across arms):** `TEMPERATURE=0.0`, `MAX_RESPONSE_TOKENS=16384`, `MAX_TASK_TOKENS=20000000`, `STEP_CAP=150`, `REQUEST_TIMEOUT=240`, `PROVIDER_RETRIES=5`.
- **Comparability caveats:**
  - Single run per arm (`n=1`); do not treat differences as statistically conclusive.
  - Non-Python blueprint `check.py` does not execute `hooks.py` (`run_hook: true` ledger invariant checks are Python-only).
  - Non-Python blueprint `metrics.py` emits file/line counts only (no AST complexity metrics).
  - TypeScript default smoke build checks `stripTypeScriptTypes` on `src/main.ts` only.

## Results Summary

| Metric | `unguided` | `guided` |
| --- | ---: | ---: |
| Runner exit code | `0` | `0` |
| Tasks finished | `11/11` (last: `task_11`) | `11/11` (last: `task_11`) |
| Stalled | `False` (`-`) | `False` (`-`) |
| First-pass tasks | `9` | `9` |
| Gate tries | `15` | `13` |
| Smoke checks | `15` | `13` |
| Regressions | `0` | `1` |
| Tool steps | `412` | `590` |
| Tokens in | `19,033,456` (cached `96.5%`) | `28,675,028` (cached `97.7%`) |
| Tokens out | `376,446` (reasoning `267,035`) | `326,496` (reasoning `170,569`) |
| Cost at uniform peak table | `$0.7611` | `$0.7571` |
| Off-peak equivalent (peak / 2) | `$0.3805` | `$0.3786` |
| Agent wall time | `25.8 min` | `22.6 min` |
| Final files / lines | `10` / `5770` | `29` / `6162` |

Verbatim per-task runner reports live at `runs/unguided/run-01/REPORT.md` and `runs/guided/run-01/REPORT.md`.
