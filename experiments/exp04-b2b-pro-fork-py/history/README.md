# Per-Task Git History (`exp04-b2b-pro-fork-py`)

Full git histories of the 4 `@task_17`-forked arm workspaces are archived as self-contained `git bundle` files (`--all`). Each bundle preserves `20` exact commits: the inherited `initial` + `task_01..task_17` history from [`exp02-b2b-compact-py`](../../exp02-b2b-compact-py/history/README.md) (`unguided` @ `4afac0d` / `guided` @ `ad1c18f`), followed by that arm's own `task_18` and `task_19` commits matching [`../run-log.jsonl`](../run-log.jsonl).

## Bundles

- [`f17-flash-low-unguided/run-01.bundle`](f17-flash-low-unguided/run-01.bundle) — `20` commits (forked from `exp02-b2b-compact-py/unguided` @ `4afac0d` + `task_18..task_19`)
- [`f17-flash-low-guided/run-01.bundle`](f17-flash-low-guided/run-01.bundle) — `20` commits (forked from `exp02-b2b-compact-py/guided` @ `ad1c18f` + `task_18..task_19`)
- [`f17-pro-low-unguided/run-01.bundle`](f17-pro-low-unguided/run-01.bundle) — `20` commits (forked from `exp02-b2b-compact-py/unguided` @ `4afac0d` + `task_18..task_19`)
- [`f17-pro-low-guided/run-01.bundle`](f17-pro-low-guided/run-01.bundle) — `20` commits (forked from `exp02-b2b-compact-py/guided` @ `ad1c18f` + `task_18..task_19`)

## Restoring & Diffing Only the Forked Work

Restore an arm's workspace into the gitignored `.workspaces/` directory (from the `agenttrial-runs` repo root) and diff strictly `task_18..task_19`:

```bash
git clone experiments/exp04-b2b-pro-fork-py/history/f17-pro-low-guided/run-01.bundle \
  experiments/exp04-b2b-pro-fork-py/.workspaces/f17-pro-low-guided/run-01
git -C experiments/exp04-b2b-pro-fork-py/.workspaces/f17-pro-low-guided/run-01 \
  diff --stat ad1c18f34b22525c9a3f24dc2953ee0c27be9053..HEAD
```

## Task-to-Commit SHA Index (`task_17..task_19`)

| Task | `f17-flash-low-unguided` | `f17-flash-low-guided` | `f17-pro-low-unguided` | `f17-pro-low-guided` |
| --- | --- | --- | --- | --- |
| `task_17` *(inherited from `exp02`)* | `4afac0d32271fe016ff78d64f84d586809833ee9` | `ad1c18f34b22525c9a3f24dc2953ee0c27be9053` | `4afac0d32271fe016ff78d64f84d586809833ee9` | `ad1c18f34b22525c9a3f24dc2953ee0c27be9053` |
| `task_18` | `fe056cd5f9e712d909d92456cd62dc8fed8a9792` | `4158ef750042a6045bef280dc3760fbc15a20328` | `f57e8adf1f484fd9d83486d7cda9bfa8db48e27c` | `efab0154cd3139e3cb6894d43f74300922b6da6a` |
| `task_19` | `b3c1a6ed11e49317eb4d4e96fd1d5c7a74d2c83b` | `128508544781fc01a5e44ac43a41b03dddc532c8` | `18f8c6704ec19f0b763ad77c75a4b5f2dc79fc2c` | `ef37170643045de46c978f443fb71b85449601f9` |

See [`../../exp02-b2b-compact-py/history/README.md`](../../exp02-b2b-compact-py/history/README.md) for the full `initial` + `task_01..task_17` SHA index.
