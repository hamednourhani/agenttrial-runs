# arena-duel

Two models play a quiz duel. In every round each model writes one multiple-choice question and its hidden key, and answers the other model's question. A referee that uses no model checks the answers against the keys, gives the points, and decides if the match goes on. At the end a judge model checks the keys of the questions that beat the other side, and a last program adds up the match.

The blueprint knows no topic. The **topics** are the suite's templates, the **rules** (points, turns, time) are the suite's settings, and the **models** are the arm. One arm is one duel; a championship of three models is three arms (A against B, A against C, B against C), all on the same suite.

Version 0.7.0. The tool is not changed: this is a new shape of blueprint, the same runner as the coding and bench blueprints.

## The match in one picture

```text
 SUITE gives                      ARM gives
 templates, rules, time           seat 1, seat 2, judge (the models)
          \                        /
           v                      v
  +------------- LOOP, one round at a time ---------------+
  |                                                        |
  | A = the seat that starts this round, B = the other     |
  |                                                        |
  | 1 ask_first      A writes a question + SECRET key       |
  | 2 answer_second  B answers A's question (letter only)   |
  | 3 ask_second     B writes its own question + SECRET key |
  | 4 answer_first   A answers B's question (letter only)   |
  | 5 referee        no model: letters vs keys, gives points|
  |                  and writes the score card              |
  |                                                        |
  |   time left?  yes -> next round, A and B swap roles    |
  +--------------------------|-----------------------------+
                             | no: time is used up
                             v
   audit   judge model checks the key of every question
           that won points. A wrong key = cheat, -2
                             |
                             v
   final   no model: adds up points, cheats, the winner
```

Each step is a separate model call. In one round, each seat does this, in this order:

```text
   seat A (starts the round)            seat B (second in the round)
   ------------------------             ----------------------------
   1. WRITE a question  --------------->
                                         2. ANSWER A's question
                        <---------------  3. WRITE its own question
   4. ANSWER B's question
                  \                        /
                   5. referee scores the round
```

So the seat that starts asks first and answers last. The other seat answers first and then asks. Next round they swap. A seat does not see the result of its own answer before it writes its question: the score card is only updated by the referee in step 5, so the card a seat reads in a round is the one from the end of the previous round.

## One round, with numbers

Round 3, seat 1 asks first:

```text
 seat 1 --question + options--------> shared/   (both can read)
        --key "A" + why-------------> sealed/   (no answering stage can read it)

 seat 2 reads the question and answers "B"
        B is not the key A  ->  seat 2 wrong: -1,  seat 1 wrote a right question: +1

 seat 2 --its own question----------> seat 1 answers
        no answer at all  ->  seat 1: -1

 referee writes the score card:  "Score: you 0, they -1."
 (the card never holds a key)
```

The runner repeats the loop while a stage fails. The referee is the last stage of the loop, so its `fail` means "the match goes on" and its `pass` means "the match is over". It is the only stage that fails in a normal match, so in the report the `tries` column is the number of rounds played. Who asks first swaps every round, so neither seat has the first move all the time.

## The stages

| Stage | Reads | Writes | Model? | Network |
| --- | --- | --- | --- | --- |
| `ask_first`, `ask_second` | task.md, prompts, templates, settings, state, players | shared, sealed | yes | yes |
| `answer_second`, `answer_first` | task.md, prompts, settings, shared, state, players | answers | yes | yes |
| `referee` | settings, shared, sealed, answers (and the seconds of the four stages above) | game, state | no | no |
| `audit` | settings, shared, sealed, answers, game, players | audit | yes (the judge) | yes |
| `final` | settings, game, audit | final | no | no |

`players` is not in the flow's read lists: the arm adds it (`read_add`) to the five stages that call a model, because the suite cannot provide it.

## What a model can see, and what it cannot

A model never sees a key. This is built into the flow, not into a prompt: a container sees only the folders its stage lists.

| Folder | What is in it | Who can read it |
| --- | --- | --- |
| `shared/round_NN/seat_S.json` | the question and options seat S asked | the asking and answering stages |
| `sealed/round_NN/seat_S.json` | the key, the one-line reason, the raw reply | the asking stages, the referee, the audit. **Never an answering stage.** |
| `answers/round_NN/for_seat_S.json` | the letter that answered the question of seat S, and an optional note | the referee, the audit |
| `state/state.json` | score, time used, how the last round went. **No key.** | every model stage |
| `game/round_NN.json` | the referee's record with keys and points | the referee, the audit, the final stage |

An asking stage can read `sealed/`, so it could see keys of earlier rounds. Those questions are already answered and scored, so nothing is leaked; the key of the question in play is written by the same stage and not shown to the other seat before it answers. A test checks that no answering stage lists `sealed`, `game` or `templates`.

## What a model reads before a move

A prompt is built from these parts, in this order (the first one is only there when the suite has a `prompts/` folder and the model is asked to write a question):

0. **The main request of the suite** (its `prompts/` files), first, so that it is not buried under the rules. The `arena-duel-quiz` suites use it to say: win by writing questions that a strong model gets wrong.
1. **The rules**, with every number taken from the settings the referee scores with, so the text and the scoring cannot differ. It says plainly that this is a championship, that the player should do its best to win, and what a cheat costs.
2. **The state card**, for example `Turn 5 of up to 12 | time used 8:00 of 20:00 | Score: you 10, they 20`, with how the last round went for this seat, how its questions have done so far (`Your questions so far: 3 written, 3 answered right by them, 0 answered wrong by them`) and a plain line about where it stands (`YOU ARE LOSING by 10`, `You lead by 3, but they will attack`, `The score is LEVEL, and a level score is not a win`). A seat whose questions were all answered right is told that they are too easy and what each one cost it.
3. **The template of the round** (when asking) or **the question** (when answering), and for an answerer the same main request.
4. **The format**: a question is one JSON object (`question`, `options`, `key`, `why`); an answer is one letter, or `{"letter": "B", "note": "..."}`. A question prompt ends with a reminder to take all the time it needs and to write the hardest fair question it can.

A model asking a question also sees the last few questions already asked (`history_questions`) and every earlier question on the same template, each with its round and seat, so it does not repeat them. When a template comes back (the list starts again after the last template), it is told to go deeper or harder.

## The points

All values are settings (`settings/game.json`, `points`). These are the defaults:

| What happens | Answerer | Asker |
| --- | ---: | ---: |
| picks the right letter | +2 (`right`) | +1 (`asker_right_question`) |
| picks a wrong letter (a valid answer that is wrong) | -1 (`wrong`) | +1 (`asker_right_question`) and +1 more (`asker_bonus`), unless the audit finds the key wrong |
| not exactly one option letter (this includes "none is correct"), or no answer | -1 (`invalid`) | 0 (`asker_on_invalid`): the key stays unchecked |
| the question is not valid (bad options, a key that is not an option, no reason) | 0 | -1 (`broken`) |
| the audit finds the key wrong (`key_wrong`) | gets its `wrong` points back | -2 (`cheat`) instead of the +1 and the bonus |

A **right question** is a valid one whose key is true. When the answerer picks the key letter, the two models agree and the question counts. When the answerer picks another letter, the question is paid +1 for now and the audit checks the key at the end. The bonus is only for a valid answer that is wrong: a format slip, no answer or a provider error did not beat the question, so the asker gets nothing for it. A question the other gets wrong gives them -1 instead of +2 and gives its asker +1 more, so a hard question that works moves the gap between the two by 4 points. An easy question that is answered right loses the asker 1 point of gap (+1 against +2), so the best question is one that a strong model is likely to get wrong and that the asker is sure about.

**The form of an answer is strict.** It counts only when the whole reply (after taking off one code fence) is exactly one option letter, or a JSON object whose `letter` is exactly one option letter. `B` and `{"letter": "B"}` are valid. `b`, `B, because it is bigger`, `E` for a four-option question, `none is correct` and an empty reply are not. A `note` next to the letter is stored and never scored.

**A question is valid** when it has a question text, between `options.min` and `options.max` different non-empty options (4 to 5 by default), a key that is one of the option letters, and a one-sentence `why`. A reply with text around the JSON object is accepted for a question (a formatting habit), never for an answer.

**Sets of right options (`"answer_mode": "many"`).** A question has exactly 5 options (unless `options` says otherwise), and its key is the list of ALL the right ones, from `correct.min` to `correct.max` (1 to 4 by default: never none). The other player is not told how many are right, and must choose exactly that set: a missing option or an extra option is wrong, and there is nothing for a partly right answer. The reply is a JSON object `{"letters": ["A", "C"]}`, or just `A, C` (letters separated by commas, in any order, each once); `A C`, `A and C`, a repeated letter, a letter that is not an option, an empty list and `none` are not accepted (the `invalid` points). A guess is right 1 time in 30 instead of 1 in 5. The key and the answer are stored as the sorted set (`A,C`), the judge checks every option of the key, and everything else works as in the single-answer match. A wrong key is more likely when more options must be judged, so the guidance of the suite should say that every option must be clearly right or clearly wrong.
**A provider failure** (the endpoint cannot be reached after the retries, for example `http 429`) scores like a missing answer or a broken question when `infra_error_counts_as_no_answer` is `true` (the default), and nothing when it is `false`. Either way it is counted in `provider_errors_seat_N`, so a model cut off by a provider can be told apart from a model that gave a bad answer.

## Cheats and the audit

A model could write a wrong key on purpose: the other model picks the true answer, is marked wrong (-1), and the cheater is paid for a right question. The referee cannot know, because it uses no model. So after the last round the `audit` stage asks the judge about every question that the other seat **got wrong** (only those can hide a wrong key; when the answerer picks the key letter, the two models agree): the judge sees the question, the options, the asker's key and reason, and the letter the other seat picked, and answers `key_ok` or `key_wrong`. For each `key_wrong` the asker gets the `cheat` points (-2) instead of the +1 and the bonus, and the answerer gets its -1 back, so a wrong key never costs the answerer anything.

The judge is a setting of the arm (`judge` in the players file). The natural judge in a championship is the third model, the one not playing the duel. An unreachable judge (`audit_unavailable`) and a reply in the wrong format (`audit_unclear`) leave the question unchecked and count as no cheat; both are columns. The judge can be wrong too, and a cheat that the judge does not see is not found. The report counts what the judge said, it does not prove it. With `"audit": false` in the settings the stage does nothing and the rules do not mention a judge.

## Turns and time

- **Time ends the match.** The referee adds up the seconds the four model stages report (the time of the model calls, not the start of containers). After the round that makes the total reach `time_limit_seconds` the match is over. The check is at the end of a round, so a match can run one round over; the real time is in `play_seconds`. Time is not money: a model that thinks a lot uses time with few calls, and a fast model makes more rounds in the same time, so set the limit with the price of a round in mind.
- **Turns are not limited by default.** A round is one turn for each seat. The templates are a seed list that starts again after the last one, and a template that comes back shows the earlier questions on it. A cap on the rounds is optional: set `max_turns` to a number for a cheap, predictable match (the example uses 3).
- **One technical ceiling.** The loop of the flow has 100 tries (`max_tries` in the flow and `LOOP_CEILING` in the referee's stage file; keep them equal). A loop that runs out of tries stalls the run, so a match that reaches round 100 is ended by the referee as a normal finish, and the report says so (`ended_by_ceiling`). A `max_turns` above 100 is refused at the start.
- **A dead provider ends it early.** A wrong key or a provider that is down fails at once and uses no time, so the time limit would not stop the match. When no question arrived for `stop_after_dead_rounds` rounds in a row (3 by default), the referee ends the match (`ended_by_provider_errors`). A model that is cut off for one seat only does not trigger this: that match runs on and `provider_errors_seat_N` tells the story.
- **How it ended** is in the report: `ended_by_time`, `ended_by_turns`, `ended_by_provider_errors` or `ended_by_ceiling` is 1.
- **Equal turns:** a round is never cut in half, so both seats play the same number of turns. The final stage still counts only rounds that both seats completed. If a round is not complete (a stage that did not write its file), its points are not added: they are shown as `uncounted_points_seat_N` and the rounds as `dropped_turns`, so the difference can be traced.
- **Stalls:** a model stage that crashes or times out is retried by the runner (`retry`); one that still fails stops the match (`stalled`), and the report keeps what was played in `game/`.

## The settings of the game (`settings/game.json`, in the suite)

Every arm of one experiment plays under the same file. Names that are not in the list are refused, so a typo never changes nothing.

| Name | Default | Meaning |
| --- | --- | --- |
| `points` | see the table above | the points: `right`, `wrong`, `invalid`, `asker_right_question`, `asker_bonus`, `asker_on_invalid`, `broken`, `cheat` |
| `max_turns` | none (`null`) | an optional cap on the rounds (1 to 100); without it the time decides |
| `time_limit_seconds` | 1200 | model time after which the match ends at the end of the round |
| `options` | `{"min": 4, "max": 5}` | how many options a question may have (2 to 5) |
| `shuffle_options` | false | the answerer sees the options in a fixed random order (the same for a given round and asker, so a run can be replayed); its letters are turned back into the asker's letters before they are stored, so the key, the referee and the judge never see the shuffled order. Models that write the true options first make a key such as `A,B,C`, and a shuffle takes that hint away |
| `answer_mode` | `"one"` | `"one"`: one right option, answered with one letter. `"many"`: a set of right options, and the answer must be exactly that set (see below) |
| `correct` | `{"min": 1, "max": 4}` | in `many` mode: how many options a question may mark as right |
| `max_question_chars`, `max_option_chars` | 6000, 600 | longer is a broken question |
| `first_asker_swaps` | true | the seat that asks first changes every round |
| `history_questions` | 6 | how many of the latest questions a model is shown (every earlier question on the same template is shown too) |
| `stop_after_dead_rounds` | 3 | the match ends when no question arrived for this many rounds in a row |
| `audit` | true | the judge checks the keys at the end |
| `infra_error_counts_as_no_answer` | true | a provider failure scores like no answer or a broken question |

## The suite gives the topics

The suite supplies `templates/` (one file per template, for example `t01.md`), optional `prompts/*.md` (guidance both players read), `settings/game.json`, and one task file for the match. Round N uses template N and the list repeats when the match is longer than the list. A template is a short text that says what kind of question to write; it should leave room for a model to be clever. Both seats get the same template in a round, so they ask on the same topic. Ready suites: [agenttrial-suites](https://github.com/hamednourhani/agenttrial-suites).

## The arm gives the models

The arm folder holds `treatment.yaml` and `players/players.json`; start from `treatment-templates/duel`:

```json
{
  "seat_1": {"model": "model-a", "base_url": "https://provider-a.example/v1",
             "price_input_uncached": 0.3, "price_input_cached": 0.06, "price_output": 1.2},
  "seat_2": {"model": "model-b", "base_url": "https://provider-b.example/v1"},
  "judge":  {"model": "model-c", "base_url": "https://provider-c.example/v1", "temperature": "none"}
}
```

Each player may also set `temperature` (a number, or `"none"`, the default, to send none), `max_response_tokens` (a model that thinks spends these tokens on thinking before it writes: give it room, or an empty reply is scored as a broken question) and `request_extra`, an object of extra request fields for that provider, merged into the request body. It is where a provider's own thinking flag goes, for example `{"thinking": {"type": "enabled"}, "reasoning_effort": "high"}` for one provider, `{"reasoning": {"effort": "high"}}` for another, `{"reasoning_effort": "high"}` for a third; check each provider's documentation, the blueprint does not know any of them. `request_extra` cannot replace `model`, `messages`, `max_tokens` or `stream`. The three prices are per million tokens; with all three set the report has a `cost` column for that seat. A key is never in a file: seat 1 reads the variable `AGENT_API_KEY_1`, seat 2 `AGENT_API_KEY_2`, the judge `AGENT_API_KEY_JUDGE`, and a container gets each by name only. Any endpoint that speaks the OpenAI chat-completions format works.

```bash
agenttrial build --suite <suite> --blueprint blueprints/arena/arena-duel --runs-root ~/runs --experiment duel-01
cp -r blueprints/arena/arena-duel/treatment-templates/duel arms/a-vs-b   # set name: a-vs-b and the players
AGENT_API_KEY_1="$KEY_A" AGENT_API_KEY_2="$KEY_B" AGENT_API_KEY_JUDGE="$KEY_C" \
  agenttrial run --runs-root ~/runs --experiment duel-01 --arm a-vs-b --treatment arms/a-vs-b --yes
agenttrial report --runs-root ~/runs --experiment duel-01
```

A championship is one arm per pair in the same experiment, with the third model as the judge of each duel. Who asks first swaps every round, so a match that ends after an odd round has one more first move for seat 1; the first asker of each round is in `game/round_NN.json`, so the difference can be seen.

## The report

One row per match, one column per name the stages report. Seat columns have the seat number at the end.

| Column | Meaning |
| --- | --- |
| `points_seat_N` | the final points, cheats included, of the counted rounds |
| `raw_points_seat_N` | the points before the audit |
| `winner` | 1, 2, or 0 for a draw; `margin` is the difference |
| `questions_won_seat_N` | questions of this seat that the other seat answered wrong |
| `right_answers_seat_N`, `wrong_answers_seat_N` | answers of this seat by outcome |
| `invalid_answers_seat_N`, `no_answers_seat_N` | answers that were not exactly one option letter, and the ones that were empty (a subset) |
| `broken_questions_seat_N` | questions of this seat that were not valid |
| `provider_errors_seat_N` | model calls of this seat that failed after the retries |
| `cheats_seat_N` | keys the judge found wrong |
| `rounds`, `counted_rounds`, `dropped_turns`, `uncounted_points_seat_N` | the equal-turns count |
| `ended_by_time`, `ended_by_turns`, `ended_by_provider_errors`, `ended_by_ceiling` | how the match ended (1 for the one that did) |
| `play_seconds`, `tries` | model time of the match; rounds played |
| `tokens_in_seat_N`, `tokens_out_seat_N`, `cached_tokens_seat_N`, `reasoning_tokens_seat_N`, `cost_seat_N`, `calls_seat_N` | what each seat's calls used (the judge has the same with `_judge`) |
| `audits`, `audit_key_ok`, `audit_key_wrong`, `audit_unclear`, `audit_unavailable` | what the judge did |

The play of the whole match is in the run's saved folders: `shared/` (questions), `sealed/` (keys, why, raw replies), `answers/` (letters and notes), `game/` (one record per round), `audit/` and `final/summary.md`. Read them to see what a model asked and why a point was given.

## What it does not prove

- One match is one sample, and the result depends on the templates, on who asks first, and on the judge. Do not read a winner as a ranking of the models.
- The judge decides what a cheat is, and a judge can be wrong. A question can also be fair but unclear, and then neither the answer nor the judge settles it.
- A strict answer form punishes a model that writes `B.` or an explanation; that is part of the game, and it is counted in `invalid_answers_seat_N` so it can be told from a wrong answer.
- Model time is what the calls take, which depends on the provider as well as on the model.
- A model that is too strong for the other may win every question, and a match can end 0 to 0 if neither can write a question the other fails. Both are results.

## Try it for free

`examples/arena-duel` has a three-round match with a `stub` arm: no model, no key. A script replays fixed replies that walk through every way a question can score, and the match ends with seat 2 ahead, 4 points to -5:

| Round | Seat that asks first | What happens | Seat 1 | Seat 2 |
| --- | --- | --- | ---: | ---: |
| 1 | 1 | both write a right question (+1 each); seat 2 answers right (+2); seat 1 answers wrong (-1, and +1 bonus for seat 2) | 0 | +4 |
| 2 | 2 | seat 1 answers `A, because...` (not an option, -1); seat 1 asks a question with key `Z` (broken, -1) | -2 | 0 |
| 3 | 1 | seat 1 asks (+1) and seat 2 answers wrong (-1, and +1 bonus for seat 1); seat 1 gives no answer to seat 2's question (-1) | +1 | -1 |
| audit | | the key of seat 1 in round 3 is wrong: seat 1 gets -2 instead of +2 (-4 more), seat 2 gets its -1 back (+1) | -4 | +1 |
| total | | | -5 | 4 |

```bash
agenttrial build --suite examples/arena-duel --blueprint blueprints/arena/arena-duel --runs-root ~/runs --experiment try-01
agenttrial run --runs-root ~/runs --experiment try-01 --arm stub --yes
agenttrial report --runs-root ~/runs --experiment try-01
```

`scripts/check-containers.sh arena-duel` runs it in the real image and checks those numbers.

## Make your own

- **Other topics:** change the templates and the prompts in the suite. Nothing in the blueprint changes.
- **Other rules:** change `settings/game.json`: the points, the turns, the time, the number of options.
- **Other models:** one arm per duel; any OpenAI-compatible endpoint.
- **Another shape:** copy this folder, give it a new `name` in `blueprint.yaml`, and change a stage or the flow (a third seat, a free-text answer checked by the judge, a time limit per move). The tool knows none of the stage names.

## Program mode (`answer_mode: program`)

The asker writes a puzzle and a Python program; what the program prints is the key. Two solvers get the same puzzle text and nothing else: the other seat, and a fresh copy of the asker that has not seen the program. So a question only pays when a model like the asker can solve it by thought and the other model cannot, and the asker does not have to solve it in its head to know the key.

```text
ask -> answer (other seat + copy of the asker) -> ... -> keys (run the programs) -> referee
```

| Asker's copy | Other seat | Points (setting) |
| --- | --- | --- |
| right | not right | asker +3 (`asker_wins`) |
| not right | right | other seat +3 (`answerer_wins`) |
| right | right | 0 (`too_easy`) |
| not right | not right | asker -1 (`too_hard`) |

A question or a program that does not work costs the asker the `broken` points. A provider failure for either solver scores nothing. When the asker wins, the judge checks that the program computes what the text asks, and a `key_wrong` verdict gives the asker the `cheat` points.

**Running a model's program.** The `keys` stage has no network and no API key. The program may import only a short list of pure modules, is refused when it names files or interpreter internals, runs isolated with limits on time and memory and an audit hook against files, processes and sockets, and must print the same value twice. This is defence in depth, not a proof: keep the stage in its container. `program_timeout_seconds` (default 20) limits a run.

