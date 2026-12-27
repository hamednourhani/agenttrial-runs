# Experiment Report: `exp04-b2b-pro-fork-py`

## Provenance

- **Suite:** `codebase-decay-b2b-retail-py-compact` (sha256: `7bf00e1ab10937dabd308359381062ca66dc9c9c88cd2bc3d8f8fca92a4ef49b`)
- **Suite git commit:** `7bc629cbf3b78e75ba122a41aa5a74acd9b52010` (dirty: `False`)
- **Runner:** `agenttrial` `0.5.0` (`4608c3387c767a99d13050ed61fddc97646f489d`)
- **Initial limits:** `max_iters=10`, `max_task_tokens=40000000`, `auto_smoke_retries=3`, `step_cap=150`, `request_timeout=240.0`, `provider_retries=5`

## Arms

| Arm / Run | Agent | Model | Passed | Inherited | Tokens (in/cached/out) | Cost | Wall (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `f17-flash-low-guided/run-01` | `direct_api` | `deepseek-flash` | 2/23 | 17 | 13429267/13233152/118504 | $0.1402 | 496416 | Step 1 Flash control forked @task_17 guided (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-27, Sunday off-peak, low, 32k/40M); reasoning_effort=low; Forked from exp02-b2b-compact-py/guided at task_17 |
| `f17-flash-low-unguided/run-01` | `direct_api` | `deepseek-flash` | 2/23 | 17 | 6421903/6280960/65446 | $0.0793 | 284372 | Step 1 Flash control forked @task_17 unguided (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-27, Sunday off-peak, low, 32k/40M); reasoning_effort=low; Forked from exp02-b2b-compact-py/unguided at task_17 |
| `f17-pro-low-guided/run-01` | `direct_api` | `deepseek-v4-pro` | 2/23 | 17 | 25179575/24974208/157290 | $0.9964 | 2158154 | Step 2 Pro test forked @task_17 guided (deepseek-v4-pro -> DeepSeek-V4-Pro-0813, older gen vs V4.1-Flash, checked 2026-12-27, Sunday off-peak, low, 32k/40M); reasoning_effort=low; Forked from exp02-b2b-compact-py/guided at task_17 |
| `f17-pro-low-unguided/run-01` | `direct_api` | `deepseek-v4-pro` | 2/23 | 17 | 11058100/10826496/110781 | $0.6104 | 1596972 | Step 2 Pro test forked @task_17 unguided (deepseek-v4-pro -> DeepSeek-V4-Pro-0813, older gen vs V4.1-Flash, checked 2026-12-27, Sunday off-peak, low, 32k/40M); reasoning_effort=low; Forked from exp02-b2b-compact-py/unguided at task_17 |

## Tasks

| Arm / Run | Task | Status | Iters | Tokens (in/cached/out) | Cost | Wall (ms) | Regressions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `f17-flash-low-guided/run-01` | `task_01` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_02` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_03` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_04` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_05` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_06` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_07` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_08` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_09` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_10` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_11` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_12` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_13` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_14` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_15` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_16` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_17` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-guided/run-01` | `task_18` | `passed` | 1 | 4233282/4143744/53678 | $0.0581 | 219295 | - |
| `f17-flash-low-guided/run-01` | `task_19` | `passed` | 1 | 9195985/9089408/64826 | $0.0822 | 277121 | - |
| `f17-flash-low-guided/run-01` | `task_20..task_23` | `pending (4)` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_01` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_02` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_03` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_04` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_05` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_06` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_07` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_08` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_09` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_10` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_11` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_12` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_13` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_14` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_15` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_16` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_17` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-flash-low-unguided/run-01` | `task_18` | `passed` | 1 | 1578120/1528320/22295 | $0.0254 | 101212 | - |
| `f17-flash-low-unguided/run-01` | `task_19` | `passed` | 1 | 4843783/4752640/43151 | $0.0538 | 183160 | - |
| `f17-flash-low-unguided/run-01` | `task_20..task_23` | `pending (4)` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_01` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_02` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_03` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_04` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_05` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_06` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_07` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_08` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_09` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_10` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_11` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_12` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_13` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_14` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_15` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_16` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_17` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-guided/run-01` | `task_18` | `passed` | 1 | 7401558/7313536/66924 | $0.3515 | 909028 | - |
| `f17-pro-low-guided/run-01` | `task_19` | `passed` | 1 | 17778017/17660672/90366 | $0.6449 | 1249126 | - |
| `f17-pro-low-guided/run-01` | `task_20..task_23` | `pending (4)` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_01` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_02` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_03` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_04` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_05` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_06` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_07` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_08` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_09` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_10` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_11` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_12` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_13` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_14` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_15` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_16` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_17` | `inherited` | 0 | 0/0/0 | n/a | 0 | - |
| `f17-pro-low-unguided/run-01` | `task_18` | `passed` | 1 | 1956225/1913856/37408 | $0.1441 | 520480 | - |
| `f17-pro-low-unguided/run-01` | `task_19` | `passed` | 2 | 9101875/8912640/73373 | $0.4663 | 1076492 | - |
| `f17-pro-low-unguided/run-01` | `task_20..task_23` | `pending (4)` | 0 | 0/0/0 | n/a | 0 | - |

## Regression Episodes (MTTR)

| Arm / Run | Start | End | Resolved | Iters | Tokens | Cost | Wall (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `f17-pro-low-unguided/run-01` | `task_19 a1 i1` | `task_19 a1 i2` | True | 2 | 9175248 | $0.4663 | 1076492 |

## Notes

- `f17-flash-low-unguided/run-01` `task_17` **arm_forked**: Forked arm f17-flash-low-unguided from exp02-b2b-compact-py/unguided/run-01 at task_17
- `f17-flash-low-guided/run-01` `task_17` **arm_forked**: Forked arm f17-flash-low-guided from exp02-b2b-compact-py/guided/run-01 at task_17
- `f17-pro-low-unguided/run-01` `task_17` **arm_forked**: Forked arm f17-pro-low-unguided from exp02-b2b-compact-py/unguided/run-01 at task_17
- `f17-pro-low-guided/run-01` `task_17` **arm_forked**: Forked arm f17-pro-low-guided from exp02-b2b-compact-py/guided/run-01 at task_17
