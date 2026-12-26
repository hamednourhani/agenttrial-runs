# Experiment Report: `exp02-b2b-compact-py`

## Provenance

- **Suite:** `codebase-decay-b2b-retail-py-compact` (sha256: `7bf00e1ab10937dabd308359381062ca66dc9c9c88cd2bc3d8f8fca92a4ef49b`)
- **Suite git commit:** `7bc629cbf3b78e75ba122a41aa5a74acd9b52010` (dirty: `False`)
- **Runner:** `agenttrial` `0.3.0` (`None`)
- **Initial limits:** `max_iters=10`, `max_task_tokens=20000000`, `auto_smoke_retries=3`, `step_cap=150`, `request_timeout=240.0`, `provider_retries=5`

## Arms

| Arm / Run | Agent | Model | Passed | Inherited | Tokens (in/cached/out) | Cost | Wall (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `guided/run-01` | `direct_api` | `deepseek-flash` | 23/23 | 0 | 121532603/119514112/979242 | $1.2489 | 4004504 | Guided baseline with guided_v2_guide.md (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26, off-peak) |
| `unguided/run-01` | `direct_api` | `deepseek-flash` | 23/23 | 0 | 43739005/42369408/596757 | $0.6906 | 2416931 | Unguided baseline (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26, off-peak) |

## Tasks

| Arm / Run | Task | Status | Iters | Tokens (in/cached/out) | Cost | Wall (ms) | Regressions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `guided/run-01` | `task_01` | `passed` | 1 | 430697/410368/32697 | $0.0239 | 97596 | - |
| `guided/run-01` | `task_02` | `passed` | 1 | 860986/835200/28056 | $0.0232 | 97614 | - |
| `guided/run-01` | `task_03` | `passed` | 1 | 910014/879360/19773 | $0.0191 | 78544 | - |
| `guided/run-01` | `task_04` | `passed` | 1 | 2025377/1981952/29086 | $0.0299 | 112944 | - |
| `guided/run-01` | `task_05` | `passed` | 1 | 1217572/1174528/32889 | $0.0297 | 116937 | - |
| `guided/run-01` | `task_06` | `passed` | 1 | 2009207/1962496/34198 | $0.0334 | 125748 | - |
| `guided/run-01` | `task_07` | `passed` | 1 | 3433277/3372928/37229 | $0.0415 | 152200 | - |
| `guided/run-01` | `task_08` | `passed` | 1 | 3750677/3678848/65289 | $0.0610 | 221929 | - |
| `guided/run-01` | `task_09` | `passed` | 1 | 3225513/3150976/36547 | $0.0426 | 140873 | - |
| `guided/run-01` | `task_10` | `passed` | 2 | 13465068/13256320/68698 | $0.1123 | 319258 | - |
| `guided/run-01` | `task_11` | `passed` | 1 | 6288947/6208128/36059 | $0.0524 | 167839 | - |
| `guided/run-01` | `task_12` | `passed` | 1 | 2513824/2450176/26611 | $0.0329 | 113647 | - |
| `guided/run-01` | `task_13` | `passed` | 1 | 5183953/5109376/34925 | $0.0475 | 160694 | - |
| `guided/run-01` | `task_14` | `passed` | 1 | 3568696/3500160/28656 | $0.0380 | 120569 | - |
| `guided/run-01` | `task_15` | `passed` | 1 | 5858378/5755136/55831 | $0.0663 | 195026 | - |
| `guided/run-01` | `task_16` | `passed` | 1 | 4550857/4465536/47422 | $0.0546 | 185083 | - |
| `guided/run-01` | `task_17` | `passed` | 1 | 4086324/4007808/44039 | $0.0502 | 169100 | - |
| `guided/run-01` | `task_18` | `passed` | 2 | 10570540/10341120/62794 | $0.1031 | 261095 | - |
| `guided/run-01` | `task_19` | `passed` | 3 | 19978191/19776256/110977 | $0.1562 | 476835 | - |
| `guided/run-01` | `task_20` | `passed` | 1 | 3272661/3208448/29335 | $0.0369 | 129280 | - |
| `guided/run-01` | `task_21` | `passed` | 2 | 2414455/2291712/24441 | $0.0400 | 107246 | - |
| `guided/run-01` | `task_22` | `passed` | 1 | 5742648/5641344/45825 | $0.0596 | 184893 | - |
| `guided/run-01` | `task_23` | `passed` | 1 | 16174741/16055936/47865 | $0.0947 | 269554 | - |
| `unguided/run-01` | `task_01` | `passed` | 1 | 101322/89088/16856 | $0.0122 | 48171 | - |
| `unguided/run-01` | `task_02` | `passed` | 1 | 449356/428928/23424 | $0.0184 | 78902 | - |
| `unguided/run-01` | `task_03` | `passed` | 1 | 159539/143232/9885 | $0.0088 | 32100 | - |
| `unguided/run-01` | `task_04` | `passed` | 1 | 347724/324608/12958 | $0.0122 | 45296 | - |
| `unguided/run-01` | `task_05` | `passed` | 1 | 501687/470912/19118 | $0.0175 | 62187 | - |
| `unguided/run-01` | `task_06` | `passed` | 1 | 1012278/971904/22337 | $0.0224 | 86862 | - |
| `unguided/run-01` | `task_07` | `passed` | 1 | 856574/818688/25906 | $0.0237 | 93813 | - |
| `unguided/run-01` | `task_08` | `passed` | 1 | 2260798/2214656/36482 | $0.0355 | 138309 | - |
| `unguided/run-01` | `task_09` | `passed` | 1 | 1005351/961408/20529 | $0.0218 | 76478 | - |
| `unguided/run-01` | `task_10` | `passed` | 2 | 6709574/6551808/48227 | $0.0723 | 209938 | - |
| `unguided/run-01` | `task_11` | `passed` | 2 | 3154051/3032960/43428 | $0.0533 | 176581 | - |
| `unguided/run-01` | `task_12` | `passed` | 1 | 882525/828928/15788 | $0.0200 | 66381 | - |
| `unguided/run-01` | `task_13` | `passed` | 1 | 3612825/3548544/28047 | $0.0371 | 140441 | - |
| `unguided/run-01` | `task_14` | `passed` | 1 | 1640996/1595776/21112 | $0.0242 | 93049 | - |
| `unguided/run-01` | `task_15` | `passed` | 1 | 2063186/1990656/28422 | $0.0339 | 111836 | - |
| `unguided/run-01` | `task_16` | `passed` | 1 | 1189341/1139712/26505 | $0.0268 | 99124 | - |
| `unguided/run-01` | `task_17` | `passed` | 1 | 1829004/1760896/26811 | $0.0316 | 104109 | - |
| `unguided/run-01` | `task_18` | `passed` | 1 | 2264146/2205824/28227 | $0.0323 | 121165 | - |
| `unguided/run-01` | `task_19` | `passed` | 2 | 7714770/7550592/58878 | $0.0826 | 264597 | - |
| `unguided/run-01` | `task_20` | `passed` | 1 | 1663617/1596416/25985 | $0.0305 | 106685 | - |
| `unguided/run-01` | `task_21` | `passed` | 2 | 1013096/923776/18974 | $0.0276 | 83372 | - |
| `unguided/run-01` | `task_22` | `passed` | 1 | 2617285/2559232/30128 | $0.0345 | 127579 | - |
| `unguided/run-01` | `task_23` | `passed` | 1 | 689960/660864/8730 | $0.0116 | 49956 | - |

## Regression Episodes (MTTR)

| Arm / Run | Start | End | Resolved | Iters | Tokens | Cost | Wall (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `guided/run-01` | `task_10 a1 i1` | `task_10 a1 i2` | True | 2 | 13533766 | $0.1123 | 319258 |
| `guided/run-01` | `task_18 a1 i1` | `task_18 a1 i2` | True | 2 | 10633334 | $0.1031 | 261095 |
| `unguided/run-01` | `task_10 a1 i1` | `task_10 a1 i2` | True | 2 | 6757801 | $0.0723 | 209938 |
