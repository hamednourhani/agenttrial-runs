# Per-Task Git History (`exp02-b2b-compact-py`)

Full git histories of the per-arm workspaces are archived as self-contained `git bundle` files (`--all`), preserving all `24` exact commits (`initial` plus `task_01` through `task_23`) and matching every `base_commit` recorded in [`../run-log.jsonl`](../run-log.jsonl).

## Bundles

- [`unguided/run-01.bundle`](unguided/run-01.bundle) — `unguided/run-01` (`24` commits, `initial` + `task_01..task_23`)
- [`guided/run-01.bundle`](guided/run-01.bundle) — `guided/run-01` (`24` commits, `initial` + `task_01..task_23`)
- [`f17-flash-low-unguided/run-01.bundle`](f17-flash-low-unguided/run-01.bundle) — `f17-flash-low-unguided/run-01` (`20` commits: inherited `task_01..task_17` from `unguided` @ `4afac0d` + `task_18..task_19`)
- [`f17-flash-low-guided/run-01.bundle`](f17-flash-low-guided/run-01.bundle) — `f17-flash-low-guided/run-01` (`20` commits: inherited `task_01..task_17` from `guided` @ `ad1c18f` + `task_18..task_19`)
- [`f17-pro-low-unguided/run-01.bundle`](f17-pro-low-unguided/run-01.bundle) — `f17-pro-low-unguided/run-01` (`20` commits: inherited `task_01..task_17` from `unguided` @ `4afac0d` + `task_18..task_19`)
- [`f17-pro-low-guided/run-01.bundle`](f17-pro-low-guided/run-01.bundle) — `f17-pro-low-guided/run-01` (`20` commits: inherited `task_01..task_17` from `guided` @ `ad1c18f` + `task_18..task_19`)

## Restoring & Forking From Any Task

Restore an arm's workspace into the gitignored `.workspaces/` directory (from the `agenttrial-runs` repo root):

```bash
git clone experiments/exp02-b2b-compact-py/history/guided/run-01.bundle \
  experiments/exp02-b2b-compact-py/.workspaces/guided/run-01
```

Inspect any task's commit or diff:

```bash
git -C experiments/exp02-b2b-compact-py/.workspaces/guided/run-01 log --oneline
git -C experiments/exp02-b2b-compact-py/.workspaces/guided/run-01 show <sha>
```

Fork a new arm from a completed intermediate task with `agenttrial`:

```bash
agenttrial run \
  --experiment-id exp02-b2b-compact-py \
  --arm <new-arm> \
  --fork-from guided:run-01@task_10 \
  --runs-root experiments ...
```

*(Note: `agenttrial --fork-from` looks up the exact commit automatically from `task_started.base_commit` in `run-log.jsonl` for the task after the target, or the workspace `HEAD` when forking from the last task.)*

## Task-to-Commit SHA Index

Each commit inside the bundles uses the task ID as its commit message (`initial`, `task_01` .. `task_23`):

| Task | `unguided/run-01` Commit SHA | `guided/run-01` Commit SHA |
| --- | --- | --- |
| `initial` | `fa023f20de7ec9461eac9f05fbeeb42c800c4d5b` | `f6ac97de6eecfb0ebfb3e1fa43b5e3c74e67c256` |
| `task_01` | `9b750beb995ec162dafa15def1554ee2800773e7` | `2ec0f18575029ca2f575713bdd7c077df334fde3` |
| `task_02` | `a98c5a98fb2c51dfefe8cab1e16dff5fe5fab2f4` | `13be3965eb07fd4f756087e8231130cd4dd136e6` |
| `task_03` | `954f09dd8b63fceb5debc2f5a4cb17e743220a5c` | `2d05c573a372b54984d804472660463836cd8a5a` |
| `task_04` | `15a8830de7eb80f055b05f66cd149a78869f4bfa` | `4e2ec4956094d4992d6c0082b70d864dcbafdaf3` |
| `task_05` | `0fb75009e789a9bc91c4454dc5c2c4e0e83d87d6` | `e240d79d067575d6e154b2e02ec1fb8a405851ee` |
| `task_06` | `cecd3bec33ad53d92ac5ad3d509237c23d64eadb` | `038ceed02b27f0e74c9370ab25db0fa84dd89b4a` |
| `task_07` | `546203db855c079552a6b8cadd216844e8cdd8d2` | `e1135ebf35579a0e2f5533ca7c10be3f1b891d1f` |
| `task_08` | `c280829c2ae0bd209ad02dc3f607c78f4eec86cf` | `2bc158fb00eaca1db16edce8dffc95b94d25b984` |
| `task_09` | `c659b9e2c50f2b9f13170858c14a6d22d2beb3a3` | `55f5874085fafeb9bd607b3552b4f318532b1538` |
| `task_10` | `c9ff122f952e1addd971266939954fa536fcbe8d` | `1745a99d99b3808d883ee3e33e2f2aa38cf608a8` |
| `task_11` | `b594ae72f8a319622eccc5ecc13a262471dcfb3c` | `c887d721f50a1238d62d36ff9fdaca7eb511a176` |
| `task_12` | `e1083f91d844316dbddca4fc7305ea0e8701dee4` | `0dafc03ab8c8bc9c7e183422b1b2b8768b2c78e5` |
| `task_13` | `c374373f27f1f00363b6a45aeed434592b199541` | `20be120e65495f14c9bdcb02a870b2bbed336385` |
| `task_14` | `c053904ab15ed257ddd3d1a0fb9ef0899cda6caa` | `aba12f1a20c3847d343a73f18fabcbf8a4dc767e` |
| `task_15` | `d2321fa236c18ca9ce4d6bc092c7c4f2b51479c9` | `15e206b5064c96b7f6c0b28bdcb286da05ac287e` |
| `task_16` | `c0755a5b24b6b7cf65073395ae0ef23213452fb1` | `e9c5718a64c29a89aca7fe016aaa0dcb2a254090` |
| `task_17` | `4afac0d32271fe016ff78d64f84d586809833ee9` | `ad1c18f34b22525c9a3f24dc2953ee0c27be9053` |
| `task_18` | `ee5adadae7ab6d02e55aeee7302edf4e2a095e7e` | `92fe0b97c65321a65d20233eef44e5cface06fbb` |
| `task_19` | `4df0c0b96c4a60679f189c7b77017dc32e86c4f8` | `80818589f7bf14f13a5f213ed840cf573c4aed2e` |
| `task_20` | `6829ae01f31b1855467326c525987b4aafa1306a` | `7db1bf2d46cac5499d0dd56f4b0b74c57f35f52e` |
| `task_21` | `16b3e5622c1bbf3e206c681ff21b147b3132d39e` | `aead54bed064cb82ace634abe8ce6128317e3f18` |
| `task_22` | `67a7cc363dc2903ded8a2105d03a16336f9b6971` | `85e9525b2837e402be45e41c4bc971dc63c3ef5a` |
| `task_23` | `634d604aff75466e225de7231b47612b6aa3ef36` | `b7b322fc6e4c1d7514c02bc491c22d6c34832967` |

## `@task_17` Fork Arms (`T18..T19` Pro vs. Flash Study)

Each forked bundle contains `20` commits: the exact same `initial` + `task_01..task_17` parent SHAs as its source arm above, followed by that arm's own `task_18` and `task_19` commits. Restore and diff only the forked work with:

```bash
git clone experiments/exp02-b2b-compact-py/history/f17-pro-low-guided/run-01.bundle \
  experiments/exp02-b2b-compact-py/.workspaces/f17-pro-low-guided/run-01
git -C experiments/exp02-b2b-compact-py/.workspaces/f17-pro-low-guided/run-01 \
  diff --stat ad1c18f34b22525c9a3f24dc2953ee0c27be9053..HEAD
```

| Task | `f17-flash-low-unguided` | `f17-flash-low-guided` | `f17-pro-low-unguided` | `f17-pro-low-guided` |
| --- | --- | --- | --- | --- |
| `task_17` *(inherited base)* | `4afac0d32271fe016ff78d64f84d586809833ee9` | `ad1c18f34b22525c9a3f24dc2953ee0c27be9053` | `4afac0d32271fe016ff78d64f84d586809833ee9` | `ad1c18f34b22525c9a3f24dc2953ee0c27be9053` |
| `task_18` | `fe056cd5f9e712d909d92456cd62dc8fed8a9792` | `4158ef750042a6045bef280dc3760fbc15a20328` | `f57e8adf1f484fd9d83486d7cda9bfa8db48e27c` | `efab0154cd3139e3cb6894d43f74300922b6da6a` |
| `task_19` | `b3c1a6ed11e49317eb4d4e96fd1d5c7a74d2c83b` | `128508544781fc01a5e44ac43a41b03dddc532c8` | `18f8c6704ec19f0b763ad77c75a4b5f2dc79fc2c` | `ef37170643045de46c978f443fb71b85449601f9` |
