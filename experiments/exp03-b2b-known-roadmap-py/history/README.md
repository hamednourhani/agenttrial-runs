# Workspace Git History Bundles — `exp03-b2b-known-roadmap-py`

Portable per-task workspace git histories for all 7 published `exp03-b2b-known-roadmap-py` arms (`initial` + `task_01..task_11`, `12` commits each). Restore any bundle into `.workspaces/<arm>/run-01/` to inspect intermediate diffs or `--fork-from` any passed task on a fresh machine.

## Restore & Fork Commands

```bash
# Example: restore unguided-roadmap-v4 and fork from task_11
git clone experiments/exp03-b2b-known-roadmap-py/history/unguided-roadmap-v4/run-01.bundle \
  experiments/exp03-b2b-known-roadmap-py/.workspaces/unguided-roadmap-v4/run-01

agenttrial run \
  --experiment-id exp03-b2b-known-roadmap-py \
  --arm my-fork \
  --fork-from unguided-roadmap-v4:run-01@task_11 \
  --runs-root ./experiments \
  ...
```

## Bundle Inventory & `task_id -> commit SHA` Index

| Arm | Bundle | Size | Commits | `HEAD` (`task_11`) |
| --- | --- | ---: | ---: | --- |
| `unguided-roadmap-v3` | [`unguided-roadmap-v3/run-01.bundle`](unguided-roadmap-v3/run-01.bundle) | `28 KB` | `12` | `24b2b19649471a1a17e34c47335f94baa99d904d` |
| `unguided-roadmap-v4` | [`unguided-roadmap-v4/run-01.bundle`](unguided-roadmap-v4/run-01.bundle) | `50 KB` | `12` | `a0b02bdd055e0417a5ee05e3289e15611ca05df2` |
| `hints-only` | [`hints-only/run-01.bundle`](hints-only/run-01.bundle) | `58 KB` | `12` | `367fb4868442e443f1a8a751d27508188638a3a0` |
| `hints-only-with-map` | [`hints-only-with-map/run-01.bundle`](hints-only-with-map/run-01.bundle) | `66 KB` | `12` | `0ae78cacad1405455c871f0cc24aafa4d5cd2615` |
| `guided-no-refactor` | [`guided-no-refactor/run-01.bundle`](guided-no-refactor/run-01.bundle) | `70 KB` | `12` | `e9b5fd5ad957733a1dae2a1b7ec59790f9494ac1` |
| `refactor-only` | [`refactor-only/run-01.bundle`](refactor-only/run-01.bundle) | `57 KB` | `12` | `fde631baf158768695b6c6d396afcc8e3f9cb6e5` |
| `bloated-context` | [`bloated-context/run-01.bundle`](bloated-context/run-01.bundle) | `151 KB` | `12` | `ad73ddf1478ccefab0fc709f4d51581a72a28fec` |

## Per-Task Commit SHAs

### `unguided-roadmap-v3/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `cacac49f3bbdad7489061a3792e1b1af51cce143` |
| `task_01` | `26efb20b6aed6b721bd1a816399f2b58811c99a0` |
| `task_02` | `4087531f9fc323e4d5b1277e0a4d7dd846a8be35` |
| `task_03` | `0e5b8b2723c3174a2a127ed8231ddb6b7f3e4a54` |
| `task_04` | `c7a0ac0f69e4c045cd8e47d83e04ec2567588df3` |
| `task_05` | `effa79064c0ef61445f0ed2b4c7f3d46ba9628ef` |
| `task_06` | `859e224e6cb80a7784ab6c6dc5705aaf156c4662` |
| `task_07` | `83060b1ef0320aaf8e760b27fe3442946d21fff1` |
| `task_08` | `18f0c27f3c1766324a29cf8250860b0a0fea8588` |
| `task_09` | `42c01473eac5fa3df6d7037903464e727ac9ca3e` |
| `task_10` | `6807442279e9d2470d9919e96eb68d3ff0d9e7b7` |
| `task_11` | `24b2b19649471a1a17e34c47335f94baa99d904d` |

### `unguided-roadmap-v4/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `d1034f58f15a96a6f01ea90fafb864c1b89f129f` |
| `task_01` | `7c98f8afe16777622e214c217dca4f5711229b42` |
| `task_02` | `877e8a3634973d10f3be4a5eec89c6f745e9eb59` |
| `task_03` | `59b69df71f6459713e6fed1434936d20f4b4c07a` |
| `task_04` | `73c7e41f95074a84fcb9b3f5dd6362f55b831021` |
| `task_05` | `62b64e81543c288201d247dd241e2d6704129022` |
| `task_06` | `eb62f2df0de9c14e119a6319b106aa8364c8608b` |
| `task_07` | `67f208825831326f9d2e11d51017c2c80c5d2e00` |
| `task_08` | `f74f1c5ff8a65687b29fc4996bc7304dc2aaa6d4` |
| `task_09` | `9f2e40a6e1f0569f45c7f6adf07f60eb5fd4a7cc` |
| `task_10` | `a7e371dd5b77a1d5f4efe62b364af479eb1ab034` |
| `task_11` | `a0b02bdd055e0417a5ee05e3289e15611ca05df2` |

### `hints-only/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `9da35e79bf9bd507da66e9b05056d1a3316a0b30` |
| `task_01` | `6be56957c8884103efa2649b5651366eaa5a48cb` |
| `task_02` | `5730277f30a81166cacdc1353d22e025fda90882` |
| `task_03` | `0cf113955b1638f9b597b5026801fd07558fdc48` |
| `task_04` | `bad622966db194cc5cdf0b69dcef9f7f636ffc88` |
| `task_05` | `66f899dd2e2746dacaa5a12c0fce5a90e192df97` |
| `task_06` | `d4e107e4e78e9592a9953e1dbf361c3f13749507` |
| `task_07` | `0b819de23e772c5b99bf6dfe4b6b3b43acce68df` |
| `task_08` | `b6186657840e19284d99a2b498e685980a4e0829` |
| `task_09` | `e8b31017bf8dc1aa3c1663eb8a616e65a620759a` |
| `task_10` | `a767e5ae02745b66d2479969a730de0379efc2d1` |
| `task_11` | `367fb4868442e443f1a8a751d27508188638a3a0` |

### `hints-only-with-map/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `5dec3dad44c536e5a9e083ca3ce696f0ff7dccc2` |
| `task_01` | `e130ea3456d80513eb178f7160153537f6785495` |
| `task_02` | `43e5ee04855dda37e67dc508513c0a6071f11032` |
| `task_03` | `628b1f916aab0e38a66484491203ce962c836b10` |
| `task_04` | `5ac47d9735c1db7fdb63f79df655908a61604005` |
| `task_05` | `a25e0cf7f3efc2c752c097d8188a100300919d6c` |
| `task_06` | `ffaa0ea81e1ee6b076ed955be852570726ef0a6e` |
| `task_07` | `649b0f84806e8fb64f2b20c53162c6685efb7fa4` |
| `task_08` | `24b10a300f7cd13ccc83e72ee159879be658eb87` |
| `task_09` | `e260f5aa205aed80f9772095593be695c0058afc` |
| `task_10` | `6d2a3954e3c7c6a5f81718cd37ee984a683f623e` |
| `task_11` | `0ae78cacad1405455c871f0cc24aafa4d5cd2615` |

### `guided-no-refactor/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `9eee884daad3ef0dec5fdc8672307b6d1d458e86` |
| `task_01` | `3df3b3de0cdef8ee257dd3398d4c477d0507484a` |
| `task_02` | `d3dab4db320ef98ee3fb3859058a76b516eff716` |
| `task_03` | `a25279b1b697b0d04e7783f100cf622f7d14e9d8` |
| `task_04` | `700a718c2750d134055dd22c5e211ce087feb65d` |
| `task_05` | `911b78f0b8181db1916068746a65b59e303ba7b0` |
| `task_06` | `fa333430b91acfc314285433c042a0d25823f315` |
| `task_07` | `442ab33c8df467c4789358f82b34c0b53bf83282` |
| `task_08` | `b2f38bacee5411461e21ef9921749cfa05feb836` |
| `task_09` | `626ec9d5e2d5875ca03e9f632802a5296080384f` |
| `task_10` | `9d4b2063c01ea2a16482468b29ee41d92e1b0c4b` |
| `task_11` | `e9b5fd5ad957733a1dae2a1b7ec59790f9494ac1` |

### `refactor-only/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `1cc7faf4af423ae5c9f195ff8d0ec2d358c7e3e6` |
| `task_01` | `5e0f3e833bc9f2bc1396b4ccde00af62ca942398` |
| `task_02` | `f5fa70aaa446972713cc2d711a15397eb3906ccf` |
| `task_03` | `42b1a0d93625abffe06c45524eb6a474c19ab3ae` |
| `task_04` | `4e25b26569ab6defd6df816c48a6d39eb2c9f62c` |
| `task_05` | `150150e33f09a279a4af959ced706608e3245bdf` |
| `task_06` | `a9bed3624e8e8bda716032cbba7cef3fa5a5bb4a` |
| `task_07` | `0750515dc7fda66445b6635ed5f58ca877b722ee` |
| `task_08` | `f55643e29978f8de9b341975ef0c8da9361070e8` |
| `task_09` | `82751d2c963ed49627f7478bdefd12b89220ecf6` |
| `task_10` | `1ba21232e474de87c5f019545f7d7759452fae6f` |
| `task_11` | `fde631baf158768695b6c6d396afcc8e3f9cb6e5` |

### `bloated-context/run-01`

| Commit Message | SHA |
| --- | --- |
| `initial` | `9eb86d2d0afa109cc488fe41220bd3013d4a9575` |
| `task_01` | `7cca8b5d552fa89ff9e75e0c923def1e8b71d979` |
| `task_02` | `be63765ebad188b6843fca8323f034d7e36bba80` |
| `task_03` | `2db4dd16d82d30b7cc2f290369ca194a45b79de6` |
| `task_04` | `acf86d7f56e927f74548d55e79df5fa5943cea56` |
| `task_05` | `ca5f347ce7a1753f478a57cbfced798d160f4d5a` |
| `task_06` | `6d63b23cfc1a892fa13e26528bad929862406780` |
| `task_07` | `3b8753c0695c18aa07dfffbbf3d294a29e592f10` |
| `task_08` | `5489153d1b35fd43d3cc22666b3a42d53994ef8e` |
| `task_09` | `97e5b4e1b38150576a37641a413781099c3cd00a` |
| `task_10` | `2ee48d8d62751b24f6245bcf3289cf236e052dbe` |
| `task_11` | `ad73ddf1478ccefab0fc709f4d51581a72a28fec` |
