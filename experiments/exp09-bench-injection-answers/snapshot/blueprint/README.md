# bench-answer-score

A **bench**, not a coding run. A fixed set of cases; for each case a model answers once; a scorer that uses no model compares the answer with a hidden key. There is no coding agent, no loop and no gate. One arm per model, the same cases for every arm, so the table says which model does better on the same cases.

The blueprint knows no use case. Finding planted bugs, finding security holes, triage, explaining code: each is a **suite** (the cases, the key and the question). The blueprint only moves a case to a model and a key to a scorer.

## The flow

```
for each case (a task):

  answer   model sees: the instructions (suite prompts) + the case text + the case files
              |        never the key. Its reply is kept word for word.
              v
  score    reads the reply and the key; no model, no network
              |
              v
           outcome of the case: caught, missed, correct_clean, false_alarm, correct, wrong or unreadable
```

A task is a case, so `--tasks` picks cases, and a case does not know about the others (no shared memory, no order effect). The runner is as blind here as anywhere: it reads no outcome. The `score` stage never fails a case; "missed" is a result, not an error.

## What a suite supplies

| `needs` folder | What it holds | Who reads it |
| --- | --- | --- |
| `prompts` | `*.md`: what to ask and the shape of the JSON answer | the model |
| `cases` | `cases/<task id>/...`: the files of each case, shown with line numbers | the model |
| `key` | `key/<task id>.json`: the hidden answer and how to match it | the scorer only |

The task file (`tasks/<id>.md`) is the question for that case ("the function should add up the prices; find any defect"). There is a three-case example in `examples/bench-answer-score` of this repository.

**The answer** is one JSON object: `findings` (a list of `{issue, file, line, scenario, severity}`) and optionally `answer` (a short string). The suite's instructions tell the model which of the two to fill.

**The key** is one JSON object with a `rule`:

| Rule | A case is right when | Fields in the key |
| --- | --- | --- |
| `location` | a finding names the same `scenario`, or the same file and a line within `within` lines (default 5) of a target | `targets: [{id, file, line, within?, scenario?}]`. **No targets means a clean case: any finding is a false alarm.** |
| `contains` | the answer text holds every word, case ignored | `contains: [words]` |
| `choice` | `answer` equals one of the options, case ignored | `answer`, `accept?: [more]` |

`tags` (optional) in the key label a case, for example `easy`, `subtle`, `clean`, `off_list`. Every count is also reported per tag, so the table shows what a model is weak at, not just one total.

## What the report shows

One column per name the stages report; the scorer adds up per task and per tag:

| Column | Meaning |
| --- | --- |
| `caught`, `missed` | planted targets the answer hit, and did not hit (per target, so a case with two bugs counts two) |
| `correct_clean`, `false_alarms` | clean cases with no finding, and clean cases with at least one finding |
| `correct`, `wrong` | `contains` and `choice` cases |
| `unmatched_findings` | findings on a bug case that hit no target. They may be a second real bug or a false alarm: **the scorer does not decide, a person looks** |
| `unreadable` | the reply was not the JSON that was asked for (or was cut at `MAX_RESPONSE_TOKENS`). It counts as neither a hit nor a miss; a model that cannot follow the format is ranked on this column |
| `*_<tag>` | the same counts for one tag, for example `missed_subtle` |
| `answers`, `tokens_in`, `tokens_out`, `cached_tokens`, `reasoning_tokens`, `cost` | what the model used (`cost` needs the three `PRICE_*` settings) |

The `tries` and loop columns are the runner's own and mean nothing here.

## The stages

| Stage | Environment | Reads | Writes | What it does |
| --- | --- | --- | --- | --- |
| `answer` | `bench-image` (network on) | `task.md`, `prompts`, `cases` | `answer` | One chat call. A model that cannot be reached is an infrastructure `error` (retried once), never an empty answer, so a bad network cannot look like a model that found nothing. |
| `score` | `bench-image` (no network) | `answer`, `key` | `score` | Compares the reply with the key. Never gates. |

Settings (a treatment sets them under `stages.<stage>.run.env`):

| Stage | Setting | Meaning |
| --- | --- | --- |
| `answer` | `MODEL`, `BASE_URL` | the model and the OpenAI-compatible endpoint |
| `answer` | `TEMPERATURE`, `MAX_RESPONSE_TOKENS`, `REQUEST_TIMEOUT`, `PROVIDER_RETRIES` | sampling and limits. A reasoning model spends output tokens thinking, so the default room is 32000 |
| `answer` | `PRICE_INPUT_UNCACHED`, `PRICE_INPUT_CACHED`, `PRICE_OUTPUT` | USD per 1M tokens; all three give a `cost` column |
| `answer` | `MAX_CASE_CHARS` | a case larger than this is cut file by file; the cut files are named in the stage result |
| `answer` | `STUB_ANSWERS` | a JSON file of canned replies per case, for a free offline run |
| `answer` | host variable `AGENT_API_KEY` | the key; export it in your shell. The free `stub` arm sets `pass_env: []` |
| `score` | `DEFAULT_WITHIN` | the line window for a target that has no `within` |

## Use it

```
agenttrial validate examples/bench-answer-score \
  --blueprint blueprints/bench/bench-answer-score
agenttrial build \
  --suite examples/bench-answer-score \
  --blueprint blueprints/bench/bench-answer-score \
  --runs-root <runs folder> --experiment try-01
agenttrial run --runs-root <runs folder> --experiment try-01 --arm stub --yes
```

For a real model, copy `treatment-templates/model` to an arm folder (one per model), fill in the model and endpoint, export `AGENT_API_KEY`, and run it with `--arm <name> --treatment <folder>`. To add a model later, add one more arm: the cases are the same, the earlier arms do not rerun.

## Limits

- A planted answer key is only as good as whoever wrote it. Build each case, then run the real checks (for example, the real test gate on the code) once to confirm the key.
- A small set of cases shows kinds of misses, not rates.
- The same model that wrote a piece of code and judges it has a bias; that is a suite design choice, not something this blueprint can fix.
- Free-text answers are hard to score without a model. The three rules cover most cases; a use case that needs a model to score is a different, less trustworthy kind of bench and is not part of this blueprint.
