# `exp08-bench-puzzle-mix` - 30 hard puzzles, `deepseek-flash` and `gemini-3.8-flash`

> [!NOTE]
> Made with agenttrial 1.0.3 and the `bench-answer-score` blueprint (release 0.6.0). The reports and files here are plain text and need no tool to read. One run per arm, so these are smoke-test numbers, not rates.

A different job for the same tool: not code, but 30 short puzzles with one right answer each. No coding agent, no loop, no gate. A `bench-answer-score` run has two stages per case: the model answers once, then a scorer with no model compares the answer with a hidden key.

**Suite:** [`bench-puzzle-mix-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/bench-puzzle-mix-v1) (30 cases). Changed-number variants of famous puzzles, fresh puzzles, famous puzzles with one changed detail, ten long puzzles that need a little specific knowledge, and ten common-sense traps in the categories of the BrainBench paper. The files that ran are identical to the suite folder; only the `name:` line of `suite.yaml` differed (`puzzle-mix` then, `bench-puzzle-mix-v1` now).
**Blueprint:** [`bench-answer-score`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/bench/bench-answer-score) (release 0.6.0), the same blueprint for all three bench experiments. The suite's README lists the other suites and runs that use it.

## Results

| Arm | Model (served) | Answered | Correct | Answer time | Cost (as reported) |
| --- | --- | ---: | ---: | ---: | ---: |
| [`deepseek-flash`](runs/deepseek-flash/run-01/REPORT.md) | `deepseek-flash` (DeepSeek-V4.1-Flash-1214) | 30 of 30 | 30 | 70 s | $0.0045 (peak prices, checked 2026-12-31) |
| [`gemini-flash`](runs/gemini-flash/run-01/REPORT.md) | `gemini-3.8-flash` | 16 of 30 | 16 | 516 s | $0.0027, an undercount (see below) |

- **Both models got every case they answered right.** This set does not tell the two models apart.
- **The Gemini arm is incomplete.** From case 17 on the provider answered `http 429` (too many requests), so cases 17 to 30 have no answer. They are recorded as infrastructure errors (the stage is retried twice, then the unit ends in `error`), not as wrong answers, and they were left as they are. Case 8 also met one `429` and passed on the retry. The likely cause is the key's rate or quota limit, not checked.
- **The Gemini cost is too low.** The compatible endpoint reports `completion_tokens` without the thinking tokens, so the report shows 180 output tokens for 16 answers and no `reasoning_tokens`. The real cost is on the provider's usage page. Introductory prices of 0.75 and 3.75 dollars per million input and output tokens were used; they double from 2027-01-01.
- **Speed:** `deepseek-flash` used 2,167 thinking tokens over 30 cases (about 70 per case) and 2 to 3 seconds per answer; Gemini took 5 to 70 seconds per answer.

## Files

`arms/<arm>/treatment.yaml` the model settings, `runs/<arm>/run-01/` the runner output (`REPORT.md`, `results/`), `history/<arm>/run-01.bundle` the git history of the run, which holds each model reply word for word (`answer/case_NN.json`). To read a reply:

```bash
git clone experiments/exp08-bench-puzzle-mix/history/deepseek-flash/run-01.bundle restored
git -C restored show HEAD:answer/case_22.json
```
