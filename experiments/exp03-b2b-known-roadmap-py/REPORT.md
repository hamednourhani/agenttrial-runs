# Experiment Report: `exp03-b2b-known-roadmap-py`

## Provenance

- **Suite:** `codebase-decay-b2b-retail-py-compact` (sha256: `7bf00e1ab10937dabd308359381062ca66dc9c9c88cd2bc3d8f8fca92a4ef49b`)
- **Suite git commit:** `aa67d28d997e4e9d2ede7299801e77cdbaaa7266` (dirty: `False`)
- **Runner:** `agenttrial` `0.3.0` (`None`)
- **Initial limits:** `max_iters=10`, `max_task_tokens=20000000`, `auto_smoke_retries=3`, `step_cap=150`, `request_timeout=240.0`, `provider_retries=5`

## Arms

| Arm / Run | Agent | Model | Passed | Inherited | Tokens (in/cached/out) | Cost | Wall (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `bloated-context/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 78583730/77490688/695710 | $0.8139 | 2826453 | Factor 18 bloated over-prescriptive DDD + irrelevant handbook skills (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |
| `guided-no-refactor/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 32673551/31926400/380061 | $0.4359 | 1473198 | guided_v2_guide.md minus sec4 Continuous Refactoring + softened DRY Option B (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |
| `hints-only/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 20443606/19841792/367605 | $0.3704 | 1370599 | Blind 4 lightweight structure hints only, no roadmap (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |
| `hints-only-with-map/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 17854852/17277696/303229 | $0.3203 | 1202521 | Blind 4 hints + Living ARCHITECTURE.md (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |
| `refactor-only/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 23963638/23310208/446861 | $0.4361 | 1665978 | Continuous Refactoring + DRY only, no module rules or map (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |
| `unguided-roadmap-v3/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 11085552/10637696/269215 | $0.2606 | 968637 | Unguided + known_roadmap_v3.md 23-release ordered roadmap (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |
| `unguided-roadmap-v4/run-01` | `direct_api` | `deepseek-flash` | 11/23 | 0 | 12829350/12336768/286995 | $0.2831 | 1052335 | Roadmap v3 + 4 lightweight structure hints (deepseek-flash -> DeepSeek-V4.1-Flash-1214, checked 2026-12-26 23:54 UTC, Sunday off-peak) |

## Tasks

| Arm / Run | Task | Status | Iters | Tokens (in/cached/out) | Cost | Wall (ms) | Regressions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `bloated-context/run-01` | `task_01` | `passed` | 1 | 747022/731264/67602 | $0.0451 | 230531 | - |
| `bloated-context/run-01` | `task_02` | `passed` | 4 | 2847323/2786176/96723 | $0.0756 | 355851 | - |
| `bloated-context/run-01` | `task_03` | `passed` | 1 | 1904208/1862144/35353 | $0.0331 | 145657 | - |
| `bloated-context/run-01` | `task_04` | `passed` | 1 | 5134553/5074304/56741 | $0.0583 | 247789 | - |
| `bloated-context/run-01` | `task_05` | `passed` | 1 | 5541732/5468160/65152 | $0.0665 | 261707 | - |
| `bloated-context/run-01` | `task_06` | `passed` | 1 | 1985853/1926784/41059 | $0.0393 | 137176 | - |
| `bloated-context/run-01` | `task_07` | `passed` | 1 | 12108676/12007808/63095 | $0.0890 | 286559 | - |
| `bloated-context/run-01` | `task_08` | `passed` | 2 | 15968431/15732224/90720 | $0.1371 | 384152 | - |
| `bloated-context/run-01` | `task_09` | `passed` | 1 | 3368970/3273600/46209 | $0.0519 | 161076 | - |
| `bloated-context/run-01` | `task_10` | `passed` | 1 | 17051268/16922624/70028 | $0.1121 | 324376 | - |
| `bloated-context/run-01` | `task_11` | `passed` | 2 | 11925694/11705600/63028 | $0.1059 | 291579 | - |
| `bloated-context/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |
| `guided-no-refactor/run-01` | `task_01` | `passed` | 2 | 404451/376576/25843 | $0.0208 | 90215 | - |
| `guided-no-refactor/run-01` | `task_02` | `passed` | 1 | 644806/622592/25658 | $0.0206 | 95083 | - |
| `guided-no-refactor/run-01` | `task_03` | `passed` | 1 | 237272/217984/10456 | $0.0098 | 37141 | - |
| `guided-no-refactor/run-01` | `task_04` | `passed` | 1 | 771384/742016/19626 | $0.0184 | 76280 | - |
| `guided-no-refactor/run-01` | `task_05` | `passed` | 1 | 1011804/979456/24212 | $0.0223 | 90908 | - |
| `guided-no-refactor/run-01` | `task_06` | `passed` | 1 | 807750/770944/25023 | $0.0228 | 78985 | - |
| `guided-no-refactor/run-01` | `task_07` | `passed` | 1 | 2709231/2656512/30786 | $0.0343 | 128429 | - |
| `guided-no-refactor/run-01` | `task_08` | `passed` | 1 | 7840678/7663616/73352 | $0.0936 | 294017 | - |
| `guided-no-refactor/run-01` | `task_09` | `passed` | 1 | 1485787/1434880/22658 | $0.0255 | 82895 | - |
| `guided-no-refactor/run-01` | `task_10` | `passed` | 3 | 10704042/10484352/84866 | $0.1153 | 331739 | - |
| `guided-no-refactor/run-01` | `task_11` | `passed` | 1 | 6056346/5977472/37581 | $0.0523 | 167506 | - |
| `guided-no-refactor/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |
| `hints-only/run-01` | `task_01` | `passed` | 1 | 197424/185856/22192 | $0.0156 | 70258 | - |
| `hints-only/run-01` | `task_02` | `passed` | 1 | 259112/239104/23417 | $0.0178 | 73550 | - |
| `hints-only/run-01` | `task_03` | `passed` | 1 | 216875/196864/10931 | $0.0102 | 39628 | - |
| `hints-only/run-01` | `task_04` | `passed` | 1 | 596285/566528/16697 | $0.0162 | 60249 | - |
| `hints-only/run-01` | `task_05` | `passed` | 1 | 826352/790144/27176 | $0.0241 | 95348 | - |
| `hints-only/run-01` | `task_06` | `passed` | 1 | 2229017/2182144/28190 | $0.0305 | 117603 | - |
| `hints-only/run-01` | `task_07` | `passed` | 1 | 1066377/1029120/18271 | $0.0196 | 82732 | - |
| `hints-only/run-01` | `task_08` | `passed` | 2 | 3136191/3009792/59803 | $0.0639 | 225729 | - |
| `hints-only/run-01` | `task_09` | `passed` | 1 | 998579/946688/18752 | $0.0219 | 69910 | - |
| `hints-only/run-01` | `task_10` | `passed` | 1 | 5862214/5787776/52558 | $0.0601 | 216299 | - |
| `hints-only/run-01` | `task_11` | `passed` | 3 | 5055180/4907776/89618 | $0.0906 | 319293 | - |
| `hints-only/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |
| `hints-only-with-map/run-01` | `task_01` | `passed` | 1 | 249230/237696/22221 | $0.0158 | 72565 | - |
| `hints-only-with-map/run-01` | `task_02` | `passed` | 1 | 468323/448768/20401 | $0.0165 | 73937 | - |
| `hints-only-with-map/run-01` | `task_03` | `passed` | 1 | 170434/152576/9712 | $0.0090 | 34682 | - |
| `hints-only-with-map/run-01` | `task_04` | `passed` | 1 | 799231/768256/17233 | $0.0173 | 70073 | - |
| `hints-only-with-map/run-01` | `task_05` | `passed` | 1 | 667524/631680/23146 | $0.0212 | 88172 | - |
| `hints-only-with-map/run-01` | `task_06` | `passed` | 1 | 1671985/1629696/25501 | $0.0265 | 102070 | - |
| `hints-only-with-map/run-01` | `task_07` | `passed` | 1 | 1640075/1599616/25245 | $0.0260 | 106296 | - |
| `hints-only-with-map/run-01` | `task_08` | `passed` | 2 | 3688419/3561344/44511 | $0.0565 | 175415 | - |
| `hints-only-with-map/run-01` | `task_09` | `passed` | 1 | 920116/866560/21053 | $0.0233 | 78418 | - |
| `hints-only-with-map/run-01` | `task_10` | `passed` | 1 | 5076742/5006976/36301 | $0.0473 | 164178 | - |
| `hints-only-with-map/run-01` | `task_11` | `passed` | 3 | 2502773/2374528/57905 | $0.0611 | 236715 | - |
| `hints-only-with-map/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |
| `refactor-only/run-01` | `task_01` | `passed` | 1 | 237338/225024/23443 | $0.0166 | 76385 | - |
| `refactor-only/run-01` | `task_02` | `passed` | 2 | 569929/540416/37449 | $0.0285 | 133020 | - |
| `refactor-only/run-01` | `task_03` | `passed` | 1 | 639362/615936/15385 | $0.0146 | 68269 | - |
| `refactor-only/run-01` | `task_04` | `passed` | 1 | 1691233/1632128/25192 | $0.0289 | 116636 | - |
| `refactor-only/run-01` | `task_05` | `passed` | 1 | 781903/746624/31513 | $0.0264 | 114700 | - |
| `refactor-only/run-01` | `task_06` | `passed` | 1 | 1371640/1329024/26139 | $0.0261 | 118091 | - |
| `refactor-only/run-01` | `task_07` | `passed` | 1 | 1598886/1553408/30099 | $0.0295 | 103224 | - |
| `refactor-only/run-01` | `task_08` | `passed` | 6 | 4065808/3933312/110244 | $0.0978 | 359122 | - |
| `refactor-only/run-01` | `task_09` | `passed` | 1 | 2410913/2355840/31226 | $0.0341 | 117215 | - |
| `refactor-only/run-01` | `task_10` | `passed` | 3 | 6594601/6439296/83093 | $0.0925 | 318049 | - |
| `refactor-only/run-01` | `task_11` | `passed` | 1 | 4002025/3939200/33078 | $0.0411 | 141267 | - |
| `refactor-only/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |
| `unguided-roadmap-v3/run-01` | `task_01` | `passed` | 1 | 106140/93824/14095 | $0.0106 | 44007 | - |
| `unguided-roadmap-v3/run-01` | `task_02` | `passed` | 1 | 267169/250624/15143 | $0.0123 | 54173 | - |
| `unguided-roadmap-v3/run-01` | `task_03` | `passed` | 1 | 206719/190464/13459 | $0.0111 | 46494 | - |
| `unguided-roadmap-v3/run-01` | `task_04` | `passed` | 1 | 320212/298368/12203 | $0.0115 | 43361 | - |
| `unguided-roadmap-v3/run-01` | `task_05` | `passed` | 1 | 370819/342144/16674 | $0.0153 | 54669 | - |
| `unguided-roadmap-v3/run-01` | `task_06` | `passed` | 1 | 930740/894976/15404 | $0.0173 | 59828 | - |
| `unguided-roadmap-v3/run-01` | `task_07` | `passed` | 1 | 622008/589056/20750 | $0.0192 | 67534 | - |
| `unguided-roadmap-v3/run-01` | `task_08` | `passed` | 2 | 1362637/1293952/48550 | $0.0433 | 157372 | - |
| `unguided-roadmap-v3/run-01` | `task_09` | `passed` | 1 | 843247/801536/19299 | $0.0202 | 64243 | - |
| `unguided-roadmap-v3/run-01` | `task_10` | `passed` | 1 | 3218862/3161600/31692 | $0.0371 | 134330 | - |
| `unguided-roadmap-v3/run-01` | `task_11` | `passed` | 3 | 2836999/2721152/61946 | $0.0627 | 242626 | - |
| `unguided-roadmap-v3/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |
| `unguided-roadmap-v4/run-01` | `task_01` | `passed` | 1 | 191026/179968/19219 | $0.0137 | 58351 | - |
| `unguided-roadmap-v4/run-01` | `task_02` | `passed` | 1 | 233759/215296/18696 | $0.0146 | 59149 | - |
| `unguided-roadmap-v4/run-01` | `task_03` | `passed` | 1 | 220530/203264/12893 | $0.0109 | 48146 | - |
| `unguided-roadmap-v4/run-01` | `task_04` | `passed` | 1 | 508802/482688/14131 | $0.0138 | 51551 | - |
| `unguided-roadmap-v4/run-01` | `task_05` | `passed` | 1 | 495865/463360/20167 | $0.0184 | 65332 | - |
| `unguided-roadmap-v4/run-01` | `task_06` | `passed` | 1 | 907186/870912/16754 | $0.0181 | 65464 | - |
| `unguided-roadmap-v4/run-01` | `task_07` | `passed` | 1 | 915784/877952/18982 | $0.0197 | 71779 | - |
| `unguided-roadmap-v4/run-01` | `task_08` | `passed` | 3 | 2985227/2897664/65492 | $0.0611 | 230619 | - |
| `unguided-roadmap-v4/run-01` | `task_09` | `passed` | 1 | 661456/612352/19624 | $0.0210 | 72997 | - |
| `unguided-roadmap-v4/run-01` | `task_10` | `passed` | 1 | 2096857/2043008/30898 | $0.0327 | 119295 | - |
| `unguided-roadmap-v4/run-01` | `task_11` | `passed` | 2 | 3612858/3490304/50139 | $0.0589 | 209652 | - |
| `unguided-roadmap-v4/run-01` | `task_12..task_23` | `pending (12)` | 0 | 0/0/0 | n/a | 0 | - |

## Regression Episodes (MTTR)

| Arm / Run | Start | End | Resolved | Iters | Tokens | Cost | Wall (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `guided-no-refactor/run-01` | `task_10 a1 i1` | `task_10 a1 i3` | True | 3 | 10788908 | $0.1153 | 331739 |
| `refactor-only/run-01` | `task_08 a1 i5` | `task_08 a1 i6` | True | 2 | 3818918 | $0.0468 | 165531 |
| `refactor-only/run-01` | `task_10 a1 i2` | `task_10 a1 i3` | True | 2 | 6358882 | $0.0733 | 238969 |
