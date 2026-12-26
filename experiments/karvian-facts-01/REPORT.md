# Experiment Report: `karvian-facts-01`

## Provenance

- **Suite:** `karvian-facts` (sha256: `101d3056776b45b2dc3338ace7556d5fa7563f0e4dc76bca0ef913504daa087a`)
- **Suite git commit:** `7bc629cbf3b78e75ba122a41aa5a74acd9b52010` (dirty: `False`)
- **Runner:** `agenttrial` `0.3.0` (`9af7c02bdb9af944c8c7b661ffdce312e3014866`)
- **Initial limits:** `max_iters=1`, `max_task_tokens=20000000`, `auto_smoke_retries=3`, `step_cap=150`, `request_timeout=240.0`, `provider_retries=5`

## Arms

| Arm / Run | Agent | Model | Passed | Inherited | Tokens (in/cached/out) | Cost | Wall (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `control/run-01` | `direct_api` | `deepseek-flash` | 0/1 | 0 | 5445/3712/1301 | $0.0011 | 6373 | No fact sheet (control) |
| `with-fact/run-01` | `direct_api` | `deepseek-flash` | 1/1 | 0 | 10621/7808/1986 | $0.0016 | 8510 | Karvian Postal Convention fact sheet |

## Tasks

| Arm / Run | Task | Status | Iters | Tokens (in/cached/out) | Cost | Wall (ms) | Regressions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `control/run-01` | `task_01` | `max_iters` | 1 | 5445/3712/1301 | $0.0011 | 6373 | - |
| `with-fact/run-01` | `task_01` | `passed` | 1 | 10621/7808/1986 | $0.0016 | 8510 | - |
