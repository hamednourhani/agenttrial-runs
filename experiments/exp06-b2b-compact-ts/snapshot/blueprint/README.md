# typescript-dev-one-gate

A model builds a TypeScript command-line program (JSON request per line in, JSON response per line out) **task by task**, and after every task the same hidden scenarios are re-run on the whole program, so you see what each new task breaks. Language: TypeScript. One gate: a single black-box check decides when a task is done.

Toolchain in the checks image: Node.js 24 (types are stripped, so no build step; the build command only checks that the file parses). Base image `node:24-slim` plus Python 3, which runs the stage programs.

## The flow

This is the 0.7.0 behavior as two loops: a small one for the smoke check inside the per-task loop.

```
for each task:

  loop A: up to 10 tries, ends when the gate passes
  |
  |   loop B: up to 4 tries (the first turn and 3 retries), ends when smoke passes
  |   |   agent -----> smoke (does it build?)
  |   |     ^             |
  |   |     +-------------+  smoke fails: its message goes back to the agent
  |   |
  |   gate (hidden scenarios, all tasks so far)
  |      |
  |      +--> gate fails: its feedback goes to the agent in the next try of A
  |
  v  gate passes
  metrics   (file and line counts; they never decide anything)
```

- **Smoke fails:** the agent fixes it with the smoke message, up to 3 more times, and the gate does not run yet. These fixes do not use a try of loop A.
- **Smoke still fails after 4 tries:** loop B has run out, so it counts as one failed try of loop A. Loop A starts its next try from the agent, and loop B starts again from try 1. The gate does not run in that try.
- **Gate fails:** loop A starts its next try. The agent reads the gate's feedback, and loop B starts again from try 1.
- **Gate passes:** the task is done, its code is saved, and the next task starts with fresh tries.
- **Loop A runs out of tries:** the task stalls and the run stops (exit 6). Run the same command to resume.

One difference from 0.7.0: there the gate still ran after the 3 smoke retries had failed. Here it does not run in that try. The general rules, with more diagrams, are in the tool's loops guide (`docs/guides/loops.md`).

## What the report shows

The tool's report knows no stage by name. It adds up the numbers the stages report about themselves, one column per name:

| Column | Reported by | Meaning |
| --- | --- | --- |
| `smoke_checks` | `smoke` | how many times smoke ran for the task (1 means it passed at once; 3 means two retries) |
| `regressions` | `gate` | scenarios of earlier tasks that failed, added up over the task's gate runs |
| `steps`, `tokens_in`, `tokens_out`, `cost` | `agent` | what the model used, added up over every agent turn (a smoke retry is a turn) |

`tries` counts the tries of loop A (the gate's tries). Everything else, stage by stage, is in `results/record.jsonl`.

## The stages

| Stage | Environment | Reads | Writes | What it does |
| --- | --- | --- | --- | --- |
| `agent` | `agent-image` (network on) | the task, the brief, the gate's feedback | `code`, `agent-state` | A model edits the code with six file tools. Needs the host variable `AGENT_API_KEY`; the free `stub` arm of an example suite replays a fixed answer instead. |
| `smoke` | `checks-image` (no network) | `code` | `feedback/smoke` | Does the program build and start? |
| `gate` | `checks-image` (no network) | `code`, `checks` | `feedback/gate` | Runs the hidden scenarios of every task so far. If it does not pass, the loop starts its next try. |
| `metrics` | `checks-image` (no network) | `code` | nothing | Counts files and lines. Never gates. |

## What is in this folder

```
blueprint.yaml        name, what it does, and what a suite must supply (`needs`: prompts, checks)
flows/default.yaml    the order shown above
stages/               one file per stage: command, settings, timeout
environments/         where stages run, and how to build their images (`build:`)
programs/             the code the stages run (it does not import agenttrial)
images/               the Dockerfiles of the images
treatment-templates/  a treatment to copy for a model arm
```

Each blueprint is self-contained. Its images are built from this folder by `agenttrial build`.

## Use it with the tool and a suite

A suite holds only the content (tasks, hidden scenarios, brief); this blueprint holds how it runs. There is an example suite in `examples/typescript-dev-one-gate` of this repository.

```
agenttrial build \
  --suite examples/typescript-dev-one-gate \
  --blueprint blueprints/longitudinal/typescript-dev-one-gate \
  --runs-root <runs folder> \
  --experiment try-01
agenttrial run \
  --runs-root <runs folder> \
  --experiment try-01 \
  --arm stub \
  --yes
```

`build` checks the suite against `needs`, freezes a snapshot of both, builds the images of every stage and checks your machine; it is done once per experiment. `run` then runs an arm, and the first run of an arm freezes its folder. For a real model: copy `treatment-templates/model` to an arm folder, export `AGENT_API_KEY`, and run it with `--arm <name> --treatment <folder>`.

How to build and start the program the agent writes (`BUILD_COMMAND`, `RUN_COMMAND`) belongs to the suite: it supplies them in `settings/system.json` (mapped with `files`, see `needs`), and only the smoke check and the gate read that folder. Missing values fall back to this blueprint's defaults. `TIMEOUT_SECONDS` and `STEP_TIMEOUT_SECONDS` are stage settings. A treatment changes any stage setting for one arm under `stages.<stage>.run.env`.

## Extend it

- **Add a stage** (a judge, a linter, a report): add `stages/<name>.yaml`, list it in `flows/default.yaml` with the folders it may read and write, and say which environment it runs in. An arm cannot add a stage; it can only turn one off (`enabled: false`), so a new stage goes in the flow first.
- **Change a setting** for one arm without touching the blueprint: use a treatment.
- **Make a variant:** copy this folder under a new name (and a new `name` in `blueprint.yaml`), change the files, and `agenttrial build` it. The tool never learns your stage names.
