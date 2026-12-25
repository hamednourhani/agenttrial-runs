# Experiment Report: `exp01-b2b-py`

## Provenance

- **Suite:** `codebase-decay-b2b-retail-py` (sha256: `73d034f721ab66528e4fb3edf97e9c070e645ea7656b06d511f4253f526feba1`)
- **Suite git commit:** `c219352719b7d6474f7ae28432d79c45a985b493` (dirty: `False`)
- **Runner:** `agenttrial` `0.1.0` (`f77de1d2fa20e631f3ab8bcc1f909c3c7f9a5a55`)
- **Initial limits:** `max_iters=10`, `max_task_tokens=16000000`, `auto_smoke_retries=3`, `step_cap=60`

## Arms

| Arm / Run | Agent | Model | Passed | Inherited | Tokens (in/cached/out) | Cost | Wall (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `guided/run-01` | `direct_api` | `deepseek-flash` | 37/37 | 0 | 258560557/254927232/1553158 | $8.8076 | 7358392 | - |
| `guided-v2/run-01` | `direct_api` | `deepseek-flash` | 37/37 | 0 | 202953297/199995392/1330968 | $6.9871 | 5659912 | Guided with stale smoke_check and search_text references removed from guide |
| `unguided/run-01` | `direct_api` | `deepseek-flash` | 37/37 | 0 | 41396659/39816446/662380 | $1.8355 | 2844269 | - |

## Tasks

| Arm / Run | Task | Status | Iters | Tokens (in/cached/out) | Cost | Wall (ms) | Regressions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `guided/run-01` | `task_01` | `passed` | 1 | 111291/104704/13033 | $0.0102 | 42503 | - |
| `guided/run-01` | `task_02` | `passed` | 1 | 289900/276736/13376 | $0.0171 | 45463 | - |
| `guided/run-01` | `task_03` | `passed` | 1 | 484533/460928/19637 | $0.0278 | 69591 | - |
| `guided/run-01` | `task_04` | `passed` | 1 | 1298125/1266816/21062 | $0.0531 | 89961 | - |
| `guided/run-01` | `task_05` | `passed` | 1 | 1332415/1297280/18248 | $0.0538 | 86240 | - |
| `guided/run-01` | `task_06` | `passed` | 1 | 1379902/1343360/18354 | $0.0556 | 82068 | - |
| `guided/run-01` | `task_07` | `passed` | 1 | 661901/631552/18366 | $0.0339 | 67266 | - |
| `guided/run-01` | `task_08` | `passed` | 2 | 1791627/1723264/25410 | $0.0781 | 108718 | - |
| `guided/run-01` | `task_09` | `passed` | 1 | 1583886/1539456/18519 | $0.0633 | 77724 | - |
| `guided/run-01` | `task_10` | `passed` | 1 | 2636036/2584960/37057 | $0.1022 | 145630 | - |
| `guided/run-01` | `task_11` | `passed` | 1 | 3410163/3352064/31170 | $0.1232 | 137527 | - |
| `guided/run-01` | `task_12` | `passed` | 1 | 2160632/2107392/26495 | $0.0850 | 105640 | - |
| `guided/run-01` | `task_13` | `passed` | 1 | 3387922/3327616/33503 | $0.1241 | 140245 | - |
| `guided/run-01` | `task_14` | `passed` | 1 | 4198257/4129280/38315 | $0.1510 | 151706 | - |
| `guided/run-01` | `task_15` | `passed` | 1 | 3401743/3341056/27488 | $0.1221 | 126759 | - |
| `guided/run-01` | `task_16` | `passed` | 1 | 2795831/2730112/36870 | $0.1103 | 143422 | - |
| `guided/run-01` | `task_17` | `passed` | 1 | 4725140/4650240/35421 | $0.1661 | 158034 | - |
| `guided/run-01` | `task_18` | `passed` | 2 | 11485096/11313280/99235 | $0.4066 | 435378 | - |
| `guided/run-01` | `task_19` | `passed` | 2 | 14687126/14447360/74751 | $0.5031 | 359669 | - |
| `guided/run-01` | `task_20` | `passed` | 1 | 6072618/5978624/47768 | $0.2138 | 206937 | - |
| `guided/run-01` | `task_21` | `passed` | 4 | 35014474/34401536/154038 | $1.1996 | 755530 | - |
| `guided/run-01` | `task_22` | `passed` | 1 | 6495639/6397696/39612 | $0.2232 | 183420 | - |
| `guided/run-01` | `task_23` | `passed` | 1 | 6755198/6657920/42462 | $0.2315 | 206899 | - |
| `guided/run-01` | `task_24` | `passed` | 1 | 18989832/18860416/79550 | $0.5977 | 381531 | - |
| `guided/run-01` | `task_25` | `passed` | 1 | 14445061/14322432/55263 | $0.4586 | 286848 | - |
| `guided/run-01` | `task_26` | `passed` | 1 | 12544279/12431616/45277 | $0.3986 | 275575 | - |
| `guided/run-01` | `task_27` | `passed` | 1 | 1040741/997504/12018 | $0.0451 | 64173 | - |
| `guided/run-01` | `task_28` | `passed` | 1 | 9181434/9081600/46818 | $0.3019 | 255881 | - |
| `guided/run-01` | `task_29` | `passed` | 1 | 10646143/10533504/53343 | $0.3489 | 273828 | - |
| `guided/run-01` | `task_30` | `passed` | 1 | 17811218/17656192/87276 | $0.5744 | 431788 | - |
| `guided/run-01` | `task_31` | `passed` | 1 | 19545781/19405696/62578 | $0.6089 | 342000 | - |
| `guided/run-01` | `task_32` | `passed` | 1 | 6895366/6802432/42658 | $0.2344 | 208083 | - |
| `guided/run-01` | `task_33` | `passed` | 2 | 7022569/6830848/40245 | $0.2618 | 201143 | - |
| `guided/run-01` | `task_34` | `passed` | 1 | 9316711/9211264/48588 | $0.3078 | 245485 | - |
| `guided/run-01` | `task_35` | `passed` | 1 | 5165971/5088768/39749 | $0.1808 | 197218 | - |
| `guided/run-01` | `task_36` | `passed` | 1 | 7728446/7634048/35053 | $0.2549 | 190571 | - |
| `guided/run-01` | `task_37` | `passed` | 1 | 2067550/2007680/14552 | $0.0791 | 77938 | - |
| `guided-v2/run-01` | `task_01` | `passed` | 1 | 84027/77568/10262 | $0.0083 | 33096 | - |
| `guided-v2/run-01` | `task_02` | `passed` | 1 | 148632/138112/9391 | $0.0108 | 31924 | - |
| `guided-v2/run-01` | `task_03` | `passed` | 1 | 169520/158208/18306 | $0.0153 | 56417 | - |
| `guided-v2/run-01` | `task_04` | `passed` | 1 | 419437/400256/12659 | $0.0219 | 46904 | - |
| `guided-v2/run-01` | `task_05` | `passed` | 1 | 384276/365056/11459 | $0.0204 | 44516 | - |
| `guided-v2/run-01` | `task_06` | `passed` | 1 | 743686/720000/13977 | $0.0327 | 59574 | - |
| `guided-v2/run-01` | `task_07` | `passed` | 1 | 831358/804352/16852 | $0.0372 | 68273 | - |
| `guided-v2/run-01` | `task_08` | `passed` | 1 | 579164/550144/15874 | $0.0302 | 57305 | - |
| `guided-v2/run-01` | `task_09` | `passed` | 1 | 355682/328576/9228 | $0.0207 | 33440 | - |
| `guided-v2/run-01` | `task_10` | `passed` | 1 | 485639/459264/17317 | $0.0275 | 60735 | - |
| `guided-v2/run-01` | `task_11` | `passed` | 1 | 1428409/1387648/23374 | $0.0601 | 84565 | - |
| `guided-v2/run-01` | `task_12` | `passed` | 1 | 1587822/1543808/15622 | $0.0621 | 70223 | - |
| `guided-v2/run-01` | `task_13` | `passed` | 1 | 1850956/1802880/36292 | $0.0792 | 126407 | - |
| `guided-v2/run-01` | `task_14` | `passed` | 1 | 1013400/962688/26563 | $0.0523 | 85650 | - |
| `guided-v2/run-01` | `task_15` | `passed` | 1 | 1180033/1134208/19468 | $0.0528 | 68994 | - |
| `guided-v2/run-01` | `task_16` | `passed` | 1 | 3172112/3118464/27326 | $0.1138 | 118112 | - |
| `guided-v2/run-01` | `task_17` | `passed` | 1 | 3259805/3177344/51416 | $0.1336 | 176121 | - |
| `guided-v2/run-01` | `task_18` | `passed` | 1 | 5071097/4981120/59452 | $0.1896 | 226596 | - |
| `guided-v2/run-01` | `task_19` | `passed` | 1 | 8296355/8211584/50995 | $0.2751 | 225546 | - |
| `guided-v2/run-01` | `task_20` | `passed` | 1 | 3259020/3179136/37122 | $0.1270 | 144892 | - |
| `guided-v2/run-01` | `task_21` | `passed` | 3 | 15998914/15738240/70709 | $0.5434 | 346168 | - |
| `guided-v2/run-01` | `task_22` | `passed` | 1 | 11407692/11294720/47190 | $0.3677 | 236268 | - |
| `guided-v2/run-01` | `task_23` | `passed` | 1 | 4160857/4084352/32532 | $0.1494 | 147409 | - |
| `guided-v2/run-01` | `task_24` | `passed` | 1 | 16047312/15928960/57358 | $0.5032 | 285765 | - |
| `guided-v2/run-01` | `task_25` | `passed` | 1 | 8107260/8008704/39649 | $0.2685 | 192246 | - |
| `guided-v2/run-01` | `task_26` | `passed` | 1 | 6669056/6560128/43301 | $0.2324 | 184275 | - |
| `guided-v2/run-01` | `task_27` | `passed` | 1 | 852907/813312/14083 | $0.0398 | 61915 | - |
| `guided-v2/run-01` | `task_28` | `passed` | 1 | 4957180/4873472/34477 | $0.1744 | 158942 | - |
| `guided-v2/run-01` | `task_29` | `passed` | 1 | 8324430/8217856/48315 | $0.2802 | 210252 | - |
| `guided-v2/run-01` | `task_30` | `passed` | 1 | 11510893/11391488/57472 | $0.3765 | 250778 | - |
| `guided-v2/run-01` | `task_31` | `passed` | 3 | 55363429/54943232/218942 | $1.7480 | 958126 | - |
| `guided-v2/run-01` | `task_32` | `passed` | 1 | 2474015/2414976/27745 | $0.0958 | 113983 | - |
| `guided-v2/run-01` | `task_33` | `passed` | 2 | 4012561/3832960/26682 | $0.1688 | 122793 | - |
| `guided-v2/run-01` | `task_34` | `passed` | 1 | 4566899/4466560/42926 | $0.1712 | 162115 | - |
| `guided-v2/run-01` | `task_35` | `passed` | 1 | 4763358/4681216/41444 | $0.1715 | 183061 | - |
| `guided-v2/run-01` | `task_36` | `passed` | 1 | 7605465/7510016/34270 | $0.2514 | 172971 | - |
| `guided-v2/run-01` | `task_37` | `passed` | 1 | 1810639/1734784/10918 | $0.0744 | 53555 | - |
| `unguided/run-01` | `task_01` | `passed` | 1 | 26678/24960/3884 | $0.0028 | 13510 | - |
| `unguided/run-01` | `task_02` | `passed` | 1 | 67771/60928/5638 | $0.0060 | 21017 | - |
| `unguided/run-01` | `task_03` | `passed` | 1 | 67926/60288/4634 | $0.0058 | 18742 | - |
| `unguided/run-01` | `task_04` | `passed` | 1 | 74044/65152/4810 | $0.0063 | 18432 | - |
| `unguided/run-01` | `task_05` | `passed` | 1 | 82963/72704/4397 | $0.0068 | 19192 | - |
| `unguided/run-01` | `task_06` | `passed` | 1 | 165404/151680/8083 | $0.0115 | 34179 | - |
| `unguided/run-01` | `task_07` | `passed` | 2 | 222832/191616/8622 | $0.0177 | 36295 | - |
| `unguided/run-01` | `task_08` | `passed` | 1 | 154646/138752/10114 | $0.0126 | 33680 | - |
| `unguided/run-01` | `task_09` | `passed` | 1 | 110919/95232/4040 | $0.0088 | 16206 | - |
| `unguided/run-01` | `task_10` | `passed` | 1 | 251974/233088/13800 | $0.0176 | 50866 | - |
| `unguided/run-01` | `task_11` | `passed` | 1 | 285666/264064/9143 | $0.0173 | 33687 | - |
| `unguided/run-01` | `task_12` | `passed` | 1 | 228524/205952/4410 | $0.0139 | 20177 | - |
| `unguided/run-01` | `task_13` | `passed` | 1 | 237340/210944/9808 | $0.0174 | 32824 | - |
| `unguided/run-01` | `task_14` | `passed` | 1 | 270687/243072/11491 | $0.0194 | 38698 | - |
| `unguided/run-01` | `task_15` | `passed` | 1 | 457678/431360/9822 | $0.0236 | 43647 | - |
| `unguided/run-01` | `task_16` | `passed` | 1 | 561422/525440/13269 | $0.0304 | 50301 | - |
| `unguided/run-01` | `task_17` | `passed` | 1 | 760462/721536/20372 | $0.0397 | 74777 | - |
| `unguided/run-01` | `task_18` | `passed` | 1 | 1157601/1114752/23804 | $0.0532 | 96691 | - |
| `unguided/run-01` | `task_19` | `passed` | 2 | 2102814/2007552/23888 | $0.0929 | 112730 | - |
| `unguided/run-01` | `task_20` | `passed` | 1 | 777962/737152/20901 | $0.0408 | 76439 | - |
| `unguided/run-01` | `task_21` | `passed` | 2 | 5199821/5045120/45960 | $0.2039 | 204320 | - |
| `unguided/run-01` | `task_22` | `passed` | 2 | 2917976/2799744/57469 | $0.1356 | 235104 | - |
| `unguided/run-01` | `task_23` | `passed` | 1 | 912343/867200/21942 | $0.0461 | 89518 | - |
| `unguided/run-01` | `task_24` | `passed` | 1 | 3426093/3358720/24138 | $0.1230 | 125047 | - |
| `unguided/run-01` | `task_25` | `passed` | 1 | 1377309/1336192/22071 | $0.0582 | 96719 | - |
| `unguided/run-01` | `task_26` | `passed` | 1 | 1756495/1696512/26067 | $0.0752 | 111247 | - |
| `unguided/run-01` | `task_27` | `passed` | 1 | 213001/196222/7021 | $0.0131 | 33492 | - |
| `unguided/run-01` | `task_28` | `passed` | 1 | 1149967/1110528/18594 | $0.0499 | 84941 | - |
| `unguided/run-01` | `task_29` | `passed` | 1 | 2112005/2045312/35200 | $0.0907 | 140841 | - |
| `unguided/run-01` | `task_30` | `passed` | 1 | 2353071/2293888/28419 | $0.0927 | 126888 | - |
| `unguided/run-01` | `task_31` | `passed` | 1 | 3908867/3836032/40585 | $0.1448 | 170673 | - |
| `unguided/run-01` | `task_32` | `passed` | 1 | 1617684/1571200/20938 | $0.0658 | 102300 | - |
| `unguided/run-01` | `task_33` | `passed` | 2 | 1652851/1564672/23075 | $0.0782 | 113924 | - |
| `unguided/run-01` | `task_34` | `passed` | 1 | 1223495/1180160/31772 | $0.0585 | 125809 | - |
| `unguided/run-01` | `task_35` | `passed` | 1 | 709026/679680/12199 | $0.0324 | 64639 | - |
| `unguided/run-01` | `task_36` | `passed` | 1 | 1083851/1045632/14929 | $0.0462 | 74353 | - |
| `unguided/run-01` | `task_37` | `passed` | 2 | 1717491/1633408/17071 | $0.0764 | 102364 | - |

## Regression Episodes (MTTR)

| Arm / Run | Start | End | Resolved | Iters | Tokens | Cost | Wall (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `guided/run-01` | `task_08 a1 i1` | `task_08 a1 i2` | True | 2 | 1817037 | $0.0781 | 108718 |
| `guided/run-01` | `task_18 a1 i1` | `task_18 a2 i1` | True | 2 | 11584331 | $0.4066 | 435378 |
| `guided/run-01` | `task_21 a1 i1` | `task_21 a2 i2` | True | 4 | 35168512 | $1.1996 | 755530 |
| `guided-v2/run-01` | `task_21 a1 i1` | `task_21 a1 i3` | True | 3 | 16069623 | $0.5434 | 346168 |
| `guided-v2/run-01` | `task_31 a1 i1` | `task_31 a3 i1` | True | 3 | 55582371 | $1.7480 | 958126 |
| `unguided/run-01` | `task_21 a1 i1` | `task_21 a1 i2` | True | 2 | 5245781 | $0.2039 | 204320 |

## Notes

- `guided/run-01` `task_18` **task_resumed**: Resuming task_18 at attempt 2 from 5d4f31e9
- `guided/run-01` `task_18` **limits_changed**: Limits changed on resume for task_18: {'step_cap': {'old': 60, 'new': 150}, 'request_timeout': {'old': 120.0, 'new': 240.0}, 'provider_retries': {'old': 3, 'new': 5}}
- `guided/run-01` `task_21` **task_resumed**: Resuming task_21 at attempt 2 from a40220ff
- `guided/run-01` `task_21` **limits_changed**: Limits changed on resume for task_21: {'max_task_tokens': {'old': 16000000, 'new': 32000000}}
- `guided-v2/run-01` `task_31` **task_resumed**: Resuming task_31 at attempt 2 from 135be4c2
- `guided-v2/run-01` `task_31` **limits_changed**: Limits changed on resume for task_31: {'max_task_tokens': {'old': 16000000, 'new': 32000000}}
- `guided-v2/run-01` `task_31` **task_resumed**: Resuming task_31 at attempt 3 from 135be4c2
- `guided-v2/run-01` `task_31` **limits_changed**: Limits changed on resume for task_31: {'max_task_tokens': {'old': 32000000, 'new': 48000000}, 'step_cap': {'old': 150, 'new': 250}}
