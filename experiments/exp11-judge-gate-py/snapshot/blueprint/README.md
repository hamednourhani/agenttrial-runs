# python-dev-judge-gate

The same flow as [python-dev-one-gate](../python-dev-one-gate), with one more stage: a **judge**, a second model that reads the code before the gate runs and says what it thinks is wrong. The judge **only records**. It never gates, and the agent never sees what it wrote, so you can later compare what the judge said with what the gate found. Nothing else differs from python-dev-one-gate.

A model builds a Python package (a class with `handle(request)` that the gate calls) **task by task**, and after every task the same hidden scenarios are re-run on the whole program, so you see what each new task breaks. Language: Python. One gate: a single black-box check decides when a task is done.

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
  |   judge (reads the code and the list of expected scenarios; records only)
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
- **The model's reply is cut at the output limit** (`MAX_RESPONSE_TOKENS`; from 0.2.0): the agent stage reports `fail` ("the reply was cut at the output limit") instead of `pass`, so loop B starts the agent again with the saved conversation, and the gate does not run on code nobody changed. Such a turn uses one of the 4 tries of loop B. A reply that was cut but still asked for a tool is not a failed turn; it is only counted in `truncated_responses`.
- **Gate fails:** loop A starts its next try. The agent reads the gate's feedback, and loop B starts again from try 1.
- **Gate passes:** the task is done, its code is saved, and the next task starts with fresh tries.
- **Loop A runs out of tries:** the task stalls and the run stops (exit 6). Run the same command to resume.

One difference from 0.7.0: there the gate still ran after the 3 smoke retries had failed. Here it does not run in that try. The general rules, with more diagrams, are in the tool's [loops guide](https://github.com/hamednourhani/agenttrial/blob/main/docs/concepts/loops.md).

## What the report shows

The tool's report knows no stage by name. It adds up the numbers the stages report about themselves, one column per name:

| Column | Reported by | Meaning |
| --- | --- | --- |
| `smoke_checks` | `smoke` | how many times smoke ran for the task (1 means it passed at once; 3 means two retries) |
| `regressions` | `gate` | scenarios of earlier tasks that failed, added up over the task's gate runs |
| `steps`, `tokens_in`, `tokens_out`, `cost` | `agent` | what the model used, added up over every agent turn (a smoke retry is a turn) |
| `cached_tokens`, `reasoning_tokens`, `truncated_responses` | `agent` | how many input tokens came from the provider's cache, how many output tokens were reasoning, and how many replies the model cut off at `MAX_RESPONSE_TOKENS` (from 0.2.0; earlier runs kept these only in the stage result's `details`) |
| `judge_calls`, `judge_problems`, `judge_unparsed`, `judge_unavailable` | `judge` | how many judge calls were made, how many said `problem`, how many replies could not be read, and how many tries had no judge (no model set, or not reachable) |
| `judge_tokens_in`, `judge_tokens_out`, `judge_reasoning_tokens`, `judge_cost` | `judge` | what the judge used. The `cost` column stays the agent's cost alone, so an arm can be compared with a plain python-dev-one-gate arm |

`tries` counts the tries of loop A (the gate's tries). Everything else, stage by stage, is in `results/record.jsonl`.

## The judge, and how to read it

**What the judge sees:** the task text, the ids of the scenarios the gate will run for this task and every earlier one (for example `task_01:create_and_fetch_item`, names only, never the hidden inputs), and the agent's Python files. It cannot run the code.

**What it writes** (`judge/verdict.json`, and the same in the stage result):

- `verdict`: `ok` or `problem`, worked out from the lists below, not from what the judge says about itself (`said` keeps that).
- `violated_ids`: listed scenarios the judge thinks would fail. `on_list` has the sentence, file and line for each.
- `off_list`: defects the judge reports that no listed scenario covers. This is where the judge can find what the gate cannot.
- `unsure_ids`: listed scenarios it could not decide.

**Measuring it.** The gate stays the ground truth for the listed scenarios; `scripts/judge-report.py <runs folder>` joins the judge and the gate try by try:

| Judge | Gate | Name | Meaning |
| --- | --- | --- | --- |
| violated | failed | caught | the judge saw a real failure |
| not violated | failed | missed | the judge let it through |
| violated | passed | false alarm, or a gate gap | the judge was wrong, or the scenario list is not enough; look at the code |
| any `off_list` finding | any | off the list | the judge saw something no listed scenario tests; a person or a replay decides if it is real |

The script prints counts and lists every false alarm and every off-list finding, so a person can check each one against the final code. It does not decide which are real. A scenario id is only a name, so the judge guesses what it tests from the task text; a name that says little will be judged poorly, and that is part of what is measured.

## The stages

| Stage | Environment | Reads | Writes | What it does |
| --- | --- | --- | --- | --- |
| `agent` | `agent-image` (network on) | the task, the brief (`prompts`), and the feedback of the smoke check and the gate | `code`, `agent-state` | A model edits the code with six file tools. Needs the host variable `AGENT_API_KEY`; the free `stub` arm of an example suite replays a fixed answer instead. |
| `smoke` | `checks-image` (no network) | `code`, `settings` | `feedback/smoke` | Does the program build and start? |
| `judge` | `agent-image` (network on) | the task, `code`, `expected` | `judge` | A second model lists what it thinks is wrong, scenario by scenario. Needs `AGENT_API_KEY`. Records only; without a judge model it records `available: false` and passes. |
| `gate` | `checks-image` (no network) | `code`, `checks`, `settings` | `feedback/gate` | Runs the hidden scenarios of every task so far. If it does not pass, the loop starts its next try. |
| `metrics` | `checks-image` (no network) | `code` | nothing | Counts files and lines and measures code structure with a syntax-tree analysis (complexity, and the change against the baseline). Never gates. |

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

A suite holds only the content (tasks, hidden scenarios, brief); this blueprint holds how it runs. There is an example suite in `examples/python-dev-judge-gate` of this repository.

```
agenttrial build \
  --suite examples/python-dev-judge-gate \
  --blueprint blueprints/longitudinal/python-dev-judge-gate \
  --runs-root <runs folder> \
  --experiment try-01
agenttrial run \
  --runs-root <runs folder> \
  --experiment try-01 \
  --arm stub \
  --yes
```

`build` checks the suite against `needs`, freezes a snapshot of both, builds the images of every stage and checks your machine; it is done once per experiment. `run` then runs an arm, and the first run of an arm freezes its folder. For a real model: copy `treatment-templates/model` to an arm folder, export `AGENT_API_KEY`, and run it with `--arm <name> --treatment <folder>`.

Facts about the program the agent writes (`PACKAGE`, `TARGET` as the factory, for example `app:create_system`, and `INVARIANT_HOOK`) belong to the suite, not to an arm: the suite supplies them in `settings/system.json` (mapped with `files`, see `needs` in `blueprint.yaml`), and only the smoke check and the gate read that folder. Missing values default to `app` and `app:create_system`. `TIMEOUT_SECONDS` is a stage setting. A treatment may still override any value for one arm under `stages.<stage>.run.env`, which wins over the file.

## The settings of each stage

`agenttrial` has no flag for any of these: they are the `run.env` of the stage files, and a treatment (an arm folder) changes them for one arm under `stages.<stage>.run.env`. Names are exact.

| Stage | Setting | Meaning |
| --- | --- | --- |
| `agent` | `AGENT` | `direct_api` (a model) or `stub` (replay a script) |
| `agent` | `MODEL`, `BASE_URL` | the model name and the OpenAI-compatible endpoint (required for `direct_api`) |
| `agent` | `TEMPERATURE`, `REASONING_EFFORT` | sampling and reasoning level. `REASONING_EFFORT` empty means the provider default. `TEMPERATURE` takes a number (default `0.0`) or `none`, which sends no temperature at all; use `none` for reasoning models that refuse the setting (an empty `TEMPERATURE` is an error) |
| `agent` | `PRICE_INPUT_UNCACHED`, `PRICE_INPUT_CACHED`, `PRICE_OUTPUT` | USD per 1M tokens; all three give a `cost` column in the report; without them there is none |
| `agent` | `MAX_RESPONSE_TOKENS`, `STEP_CAP`, `REQUEST_TIMEOUT`, `PROVIDER_RETRIES` | per-turn limits |
| `agent` | `STUB_SCRIPT` | the script file for `AGENT=stub`, relative to the workspace |
| `agent` | host variable `AGENT_API_KEY` | the key; listed under `run.pass_env`, so export it in your shell. The check only tests that the variable exists, so an empty value passes it and fails later with an HTTP 401. For an endpoint with no key (a local server), set `pass_env: []` in the arm, as the stub treatment does |
| `smoke`, `gate` | `TIMEOUT_SECONDS` (and `PACKAGE`, `TARGET`, `INVARIANT_HOOK` from the suite's `settings/system.json`) | which package and factory to check |
| `smoke` | `EXPECT_METHOD` | a method the built object must have |
| `gate` | `INVARIANT_HOOK` | an optional `file.py:function` run after the scenarios |

Context for an arm: put files in the arm folder and list them under `files:` in its `treatment.yaml` (`{from: context, to: prompts/context}`); the agent reads `prompts/`.

## More things you can change

- **More or fewer tries:** `max_tries` in `flows/default.yaml`, or `--max-tries` on a run (the loop is the runner's own mechanism, so this one is a flag).
- **Turn the judge off for one arm:** give that arm `enabled: false` for the `judge` stage, to compare with and without it.
- **Token budget per task:** `MAX_TASK_TOKENS` in the agent stage's `env` (set to 20 million in the stage file; a treatment may change it). The agent stage counts its own use across tries. When the budget is used up, a try ends with a `fail` and no model call, and the loop runs out its tries. The runner itself has no token limit.

## Extend it

- **Add a stage** (a judge, a linter, a report): add `stages/<name>.yaml`, list it in `flows/default.yaml` with the folders it may read and write, and say which environment it runs in. An arm cannot add a stage; it can only turn one off (`enabled: false`), so a new stage goes in the flow first.
- **Change a setting** for one arm without touching the blueprint: use a treatment.
- **Make a variant:** copy this folder under a new name (and a new `name` in `blueprint.yaml`), change the files, and `agenttrial build` it. The tool never learns your stage names.
