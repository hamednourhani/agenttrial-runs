# exp07-b2b-compact-java (Java, tasks 01-11, unguided vs guided)

## Setup

- **Suite:** [`codebase-decay-b2b-retail-java-compact-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/codebase-decay-b2b-retail-java-compact-v1) (in `agenttrial-suites`, added by its PR #12)
- **Blueprint:** `java-dev-one-gate`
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
| First-pass tasks | `9` | `11` |
| Gate tries | `13` | `11` |
| Smoke checks | `13` | `11` |
| Regressions | `0` | `0` |
| Tool steps | `332` | `577` |
| Tokens in | `12,684,446` (cached `95.6%`) | `24,838,665` (cached `97.8%`) |
| Tokens out | `300,845` (reasoning `202,778`) | `319,471` (reasoning `173,245`) |
| Cost at uniform peak table | `$0.6020` | `$0.6940` |
| Off-peak equivalent (peak / 2) | `$0.3010` | `$0.3470` |
| Agent wall time | `19.8 min` | `20.3 min` |
| Final files / lines | `4` / `4055` | `32` / `5843` |

Verbatim per-task runner reports live at `runs/unguided/run-01/REPORT.md` and `runs/guided/run-01/REPORT.md`.
