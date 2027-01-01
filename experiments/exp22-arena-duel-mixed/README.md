# exp22: Arena duel, models set each other puzzles

Suite: [`arena-duel-quiz-mixed-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/arena-duel-quiz-mixed-v1) | Blueprint: [`arena/arena-duel`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/arena/arena-duel) ([flow diagram](https://github.com/hamednourhani/agenttrial-blueprints/blob/main/blueprints/arena/arena-duel/README.md#the-flow))

**Access was controlled.** The blueprint lists what each step of a round may read and write, and the `agenttrial` runner enforced it by running every step in a container with only those folders. The steps where puzzles were solved had no access to the programs or the correct answers. The competing models only ever received text, with no files and no tools. The steps that ran the programs and scored the answers had no network. See the [flow definition](snapshot/blueprint/flows/default.yaml) and the access table a run shows before it starts, for [one game](runs/deepseek-vs-haiku-1/run-01/plan.txt).

## The game

Two models duel for 6 rounds, with a different kind of puzzle in each round. In every round both models write a puzzle and a program that computes its answer. The other model (the rival) and a fresh copy of the author then solve the text, with no way to run code. A judge model checks the puzzles that scored for their author.

```mermaid
flowchart LR
    ask["Both models write<br/>a puzzle + a program"] --> run["Sandbox runs the program:<br/>the correct answer"]
    run --> rival["Rival solves<br/>the puzzle"]
    run --> copy["Fresh copy of the<br/>author solves it"]
    rival --> ref["Referee compares<br/>and gives points"]
    copy --> ref
    ref -->|"next round (6 in all)"| ask
    ref -->|"after round 6"| judge["Judge checks the puzzles<br/>that scored for their author"]
    judge --> final["Final score<br/>and winner"]
```

| Author's copy | Rival | Points |
| --- | --- | --- |
| right | wrong | author +3 |
| wrong | right | rival +3 |
| right | right | author -1 (too easy) |
| wrong | wrong | 0 (too hard) |

A puzzle that does not work is -1 for its author.

The six kinds of puzzle, one per round, are explained with a small example each in [The six puzzles](#the-six-puzzles).

To read the questions and answers themselves, see [Where to find things](#where-to-find-things).

## Read with care

- **This is not a benchmark or a ranking of the models.** Each pair played one game of 6 puzzles, one round per kind. The order below is the result of this test only.
- Prices are those of each match's arm file. The first two matches used an older MiniMax price (half the later one) and an assumed Kimi cached-input price.
- A puzzle's difficulty depends on what its author wrote, not only on its kind.
- Each call could use 64,000 tokens and 5 minutes. A model that spends all of it writes nothing.
- The suite's guidance told authors that a puzzle nobody solves costs a point; the setting scores it 0. Every match got the same text.
- The run froze an earlier version of the blueprint, which also had two multiple-choice modes that were not used. The puzzle prompts and scoring are the same as in the published blueprint. The frozen copy is in `snapshot/blueprint/`.

## How the game was run

1. **Ask.** Each model gets the instructions, the rules, the state of the match (turn, time used, both scores, what happened to its last puzzle) and the kind of puzzle for the round. It writes a puzzle and a program that computes the answer.
2. **Run.** The program runs in a sandbox with no network. What it prints is the correct answer.
3. **Solve.** The rival, and a fresh copy of the author, get only the puzzle text and cannot run code.
4. **Score.** A referee program compares both answers with the correct one. At the end a judge model checks the puzzles that scored for their author.

### The prompts

The models were pushed to try to win, not only to write a puzzle. This is the main instruction each author got:

> YOUR MAIN REQUEST: win this duel with a puzzle that you can solve by careful thought and a strong rival cannot.

<details>
<summary>The full instructions to the author</summary>

```text
YOUR MAIN REQUEST: win this duel with a puzzle that you can solve by careful thought and a strong rival cannot.

- A puzzle that both solve costs you a point, and so does a puzzle that neither solves. Aim between the two: exact, long enough that one slip changes the answer, and short enough that a careful solver can follow every step.
- Good puzzles have rules that interact: a step that depends on the state, a rule that changes half way, an exception to the exception, an order that matters.
- DO NOT work the steps out yourself while you write. You do not need the answer: your program computes the key. Choose the rules, write the program, check that it says the same as your text, and stop. A fresh copy of you does the solving later.
- The text must give every rule and value, say exactly what to answer and in what form, and have one reading only.
- The program must follow the text rule by rule. A program that differs from the text costs you points.
```

</details>

<details>
<summary>The rules and points shown to the author</summary>

```text
## The championship

You are in a championship duel against another AI model. You win by ending the match with more points.

You write a puzzle and a Python program that computes its answer. The program's output is the key.
Two solvers then get only the puzzle text, with no way to run code: the other model, and a fresh copy of
you that has not seen your program.

- Your copy is right and the other model is not: +3 for you. This is how you win.
- The other model is right and your copy is not: +3 for THEM.
- Both are right: -1 for you. The puzzle was too easy.
- Neither is right: 0 for you. The puzzle was too hard, or unclear.
- A question or a program that does not work: -1 for you.
- A judge checks that your program computes what your text asks. If it does not, you get -2.

So look for a puzzle that a model like you can solve by careful thought and another model is likely to get wrong.
```

</details>

<details>
<summary>The state of the match the author saw (example: DeepSeek before round 2 against Haiku)</summary>

```text
## State of the match

Turn 2 | time used 4:04 of 360:00
Score: you 6, they 0
Your last puzzle: your copy solved it and they did not.
```

The author also got the start (up to 240 characters) of the last 6 puzzles of both models, so as not to repeat them. A solver got none of this, only the puzzle.
</details>

<details>
<summary>What the author had to reply</summary>

```text
Reply with one JSON object and nothing else:

{"question": "...", "program": "print(...)", "why": "why the other model is likely to get it wrong"}

- question: the full puzzle, with every rule and value needed, and exactly what to answer (one number or one short word) and in what form. The solvers never see the program.
  The question may be at most 6000 characters. A longer one does not count.
- program: Python that computes the answer from the same rules and prints it as its only or last line. It may import only bisect, collections, copy, datetime, decimal, fractions, functools, heapq, itertools, math, operator, re, statistics and string. No files, no input, no randomness. It must finish within 10 seconds.
- Check that the program and the text say the same thing, rule by rule.
```

</details>

<details>
<summary>The task for one round (round 6, the bank ledger)</summary>

```text
# Template 6: a bank ledger whose rules change

Invent 6 accounts with whole-number starting balances and a fee, and a cycle of at least 8 exact operations such as transfers, fees and bonuses that depend on the balances. At least two operations change the fee or a later operation from then on. Run exactly 100 steps. The answer must add up something from EVERY step, namely the sum of the first 3 balances after each step, so that one slip anywhere gives a wrong answer.

Keep it fair: State every starting balance, how division rounds, whether a balance may go below zero, and give each operation one reading only, and make the program follow exactly that.
```

All six are in [snapshot/templates/](snapshot/templates/).
</details>

<details>
<summary>What a solver was given</summary>

```text
## The puzzle

(the puzzle text)

## Your answer

Work it out step by step in your head; you cannot run code. Reply with one JSON object and nothing else: {"answer": "...", "note": "optional, one short sentence"}

The answer is one number or one short word, in the form the puzzle asks for.
```

</details>

## Scores in this test

A full round robin: 10 matches, every model plays each of the other four once, 6 puzzles a match. Ordered by matches won, then by the point difference. The cost is the model's own calls, without the judge.

| Model | Won | Drawn | Lost | Points for | Points against | Difference | Beat the rival with its puzzle | Solved the rivals' puzzles | Its copy solved its own | Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| DeepSeek | 4 | 0 | 0 | 48 | -8 | +56 | 10 | 21 of 24 | 22 of 24 | $1.31 |
| Haiku | 3 | 0 | 1 | 31 | 18 | +13 | 6 | 15 of 23 | 14 of 24 | $0.49 |
| Kimi | 2 | 0 | 2 | 8 | 15 | -7 | 3 | 12 of 22 | 10 of 24 | $1.03 |
| MiniMax | 1 | 0 | 3 | 7 | 37 | -30 | 4 | 7 of 24 | 12 of 21 | $0.81 |
| Luna | 0 | 0 | 4 | -1 | 31 | -32 | 2 | 8 of 24 | 9 of 24 | $0.53 |

### Head to head

Read along a row: that model's points first, then the opponent's.

| | DeepSeek | Haiku | Kimi | MiniMax | Luna |
| --- | --- | --- | --- | --- | --- |
| **DeepSeek** | - | 15 : -3 | 8 : -2 | 17 : 0 | 8 : -3 |
| **Haiku** | -3 : 15 | - | 9 : 5 | 14 : 0 | 11 : -2 |
| **Kimi** | -2 : 8 | 5 : 9 | - | 1 : -1 | 4 : -1 |
| **MiniMax** | 0 : 17 | 0 : 14 | -1 : 1 | - | 8 : 5 |
| **Luna** | -3 : 8 | -2 : 11 | -1 : 4 | 5 : 8 | - |

## Findings

- **No upsets in these games:** every model beat all the models listed below it (DeepSeek, Haiku, Kimi, MiniMax, Luna).
- **DeepSeek won all 4 matches**, with 48 points against 8 below zero for its opponents. It solved 21 of the 24 puzzles set for it, and its copy solved 22 of its own 24.
- **Haiku had the second-best score at the lowest cost of all** ($0.49 for 4 matches; DeepSeek cost $1.31).
- **Two results were close:** Kimi beat MiniMax 1 to -1 and Luna 4 to -1.
- **Of the 120 puzzles:** 25 beat the rival, 21 were solved by the rival but not by the author's own copy, 42 were too easy, 29 too hard, and 3 failed.
- **The waiting line was the hardest kind:** nobody solved 12 of its 20 puzzles.
- **String rewriting and the tiny computer were the easiest:** 12 of 20 puzzles of each were solved by both. The bank ledger split them most often (11 of 20), then the robot grid (9) and the card piles (8).
- **All 3 failed puzzles were MiniMax's**, each after using all 64,000 tokens without writing one.
- **No cheating:** the judge checked 25 puzzles that scored for their author and found every program matched its text.


## Top puzzles that beat a rival

The rival was wrong and the author's copy was right. Ordered by how much the rival wrote before failing.

| Author | Rival | Puzzle | Key | Rival answered | Rival's output tokens |
| --- | --- | --- | ---: | ---: | ---: |
| DeepSeek | MiniMax | waiting line | 6136 | 5832 | 42,864 |
| DeepSeek | Luna | card piles | 1563 | 1495 | 35,486 |
| DeepSeek | Haiku | waiting line | 20684 | 20966 | 29,772 |
| DeepSeek | MiniMax | robot grid | 1136 | 1146 | 28,550 |
| Kimi | Luna | robot grid | 4239 | 4022 | 26,597 |

## Top solves: the rival beat the author at its own puzzle

| Solver | Author | Puzzle | Key | Author's copy answered | Solver's output tokens |
| --- | --- | --- | ---: | ---: | ---: |
| DeepSeek | Luna | waiting line | 20091 | 20203 | 56,078 |
| Kimi | Haiku | waiting line | 8718 | 8691 | 42,732 |
| DeepSeek | Luna | robot grid | 1458 | 1913 | 38,839 |
| Haiku | Kimi | robot grid | 2722 | 1744 | 26,243 |
| Haiku | MiniMax | robot grid | 1338 | 1460 | 23,849 |

## Cheating

The judge checked 25 puzzles that scored for their author and found **no cheat**: every program matched its text.

## Puzzles that failed

| Model | Puzzle | What happened |
| --- | --- | --- |
| MiniMax | string rewriting | no puzzle arrived |
| MiniMax | tiny computer | no puzzle arrived |
| MiniMax | card piles | no puzzle arrived |

## By kind of puzzle

All puzzles of all 10 matches, 20 of each kind.

| Puzzle | Only the author's copy solved it | Only the rival solved it | Both (too easy) | Neither (too hard) | Failed |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1. string rewriting | 4 | 1 | 12 | 2 | 1 |
| 2. tiny computer | 3 | 3 | 12 | 1 | 1 |
| 3. robot grid | 4 | 5 | 5 | 6 | 0 |
| 4. card piles | 4 | 4 | 5 | 6 | 1 |
| 5. waiting line | 4 | 3 | 1 | 12 | 0 |
| 6. bank ledger | 6 | 5 | 7 | 2 | 0 |

## Game: DeepSeek vs Haiku

**DeepSeek 15, Haiku -3. Winner: **DeepSeek**.**

| Round | Puzzle | What happened | DeepSeek | Haiku |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | DeepSeek asked, Haiku answered 168 (wrong; key 173), DeepSeek's copy was right: DeepSeek +3<br>Haiku asked, DeepSeek answered 610 (right), Haiku's copy answered 597 (wrong): DeepSeek +3 | +6 | 0 |
| 2 | tiny computer | Haiku asked, DeepSeek and Haiku's copy were both right (19065): too easy, Haiku -1<br>DeepSeek asked, Haiku and DeepSeek's copy were both right (11354): too easy, DeepSeek -1 | -1 | -1 |
| 3 | robot grid | DeepSeek asked, Haiku and DeepSeek's copy were both right (950): too easy, DeepSeek -1<br>Haiku asked, DeepSeek answered 1851 (right), Haiku's copy answered 1712 (wrong): DeepSeek +3 | +2 | 0 |
| 4 | card piles | Haiku asked, DeepSeek answered 1661 (right), Haiku's copy answered 1675 (wrong): DeepSeek +3<br>DeepSeek asked, Haiku and DeepSeek's copy were both right (1993): too easy, DeepSeek -1 | +2 | 0 |
| 5 | waiting line | DeepSeek asked, Haiku answered 20966 (wrong; key 20684), DeepSeek's copy was right: DeepSeek +3<br>Haiku asked, DeepSeek and Haiku's copy were both right (2000): too easy, Haiku -1 | +3 | -1 |
| 6 | bank ledger | Haiku asked, DeepSeek and Haiku's copy were both right (4066): too easy, Haiku -1<br>DeepSeek asked, Haiku answered 27936 (wrong; key 29770), DeepSeek's copy was right: DeepSeek +3 | +3 | -1 |
| **Total** | | | **15** | **-3** |

- DeepSeek solved 21 of 24 of Haiku's puzzles; Haiku solved 15 of 23 of DeepSeek's.
- The judge checked 3 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 26 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `deepseek-flash` | $0.3 / $0.006 / $1.2 | $0.305 |
| `anthropic/claude-haiku-5.5` | $0.1 / $0.01 / $0.5 | $0.103 |
| `mistralai/mistral-5-flash` (judge) | $0.105 / $0.105 / $0.3 | $0.018 |
| **Total** | | **$0.426** |

## Game: Kimi vs MiniMax

**Kimi 1, MiniMax -1. Winner: **Kimi**.**

| Round | Puzzle | What happened | Kimi | MiniMax |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | Kimi asked, MiniMax and Kimi's copy were both right (1126): too easy, Kimi -1<br>MiniMax wrote no puzzle: MiniMax -1 | -1 | -1 |
| 2 | tiny computer | MiniMax wrote no puzzle: MiniMax -1<br>Kimi asked, MiniMax and Kimi's copy were both right (42402): too easy, Kimi -1 | -1 | -1 |
| 3 | robot grid | Kimi asked, neither MiniMax nor Kimi's copy was right (key 3203): Kimi 0<br>MiniMax asked, Kimi and MiniMax's copy were both right (2106): too easy, MiniMax -1 | 0 | -1 |
| 4 | card piles | MiniMax asked, Kimi and MiniMax's copy were both right (5799): too easy, MiniMax -1<br>Kimi asked, neither MiniMax nor Kimi's copy was right (key 2097): Kimi 0 | 0 | -1 |
| 5 | waiting line | Kimi asked, neither MiniMax nor Kimi's copy was right (key 20717): Kimi 0<br>MiniMax asked, neither Kimi nor MiniMax's copy was right (key 6341): MiniMax 0 | 0 | 0 |
| 6 | bank ledger | MiniMax asked, Kimi answered 16100 (wrong; key 14880), MiniMax's copy was right: MiniMax +3<br>Kimi asked, MiniMax answered 97210 (wrong; key 25577), Kimi's copy was right: Kimi +3 | +3 | +3 |
| **Total** | | | **1** | **-1** |

- Kimi solved 12 of 22 of MiniMax's puzzles; MiniMax solved 7 of 24 of Kimi's.
- The judge checked 2 puzzles and found 0 wrong.
- Puzzles that did not work: 2.
- Model time: 38 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `moonshotai/kimi-k3.2-flash` | $0.3 / $0.3 / $1.2 | $0.146 |
| `minimax/minimax-m3.1-flash` | $0.075 / $0.007 / $0.3 | $0.139 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.008 |
| **Total** | | **$0.294** |

## Game: DeepSeek vs Kimi

**DeepSeek 8, Kimi -2. Winner: **DeepSeek**.**

| Round | Puzzle | What happened | DeepSeek | Kimi |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | DeepSeek asked, Kimi and DeepSeek's copy were both right (343): too easy, DeepSeek -1<br>Kimi asked, DeepSeek and Kimi's copy were both right (4289): too easy, Kimi -1 | -1 | -1 |
| 2 | tiny computer | Kimi asked, DeepSeek and Kimi's copy were both right (27832): too easy, Kimi -1<br>DeepSeek asked, Kimi answered 30367 (wrong; key 29367), DeepSeek's copy was right: DeepSeek +3 | +3 | -1 |
| 3 | robot grid | DeepSeek asked, Kimi and DeepSeek's copy were both right (3728): too easy, DeepSeek -1<br>Kimi asked, neither DeepSeek nor Kimi's copy was right (key 202646): Kimi 0 | -1 | 0 |
| 4 | card piles | Kimi asked, DeepSeek answered 1955 (right), Kimi's copy answered 1946 (wrong): DeepSeek +3<br>DeepSeek asked, Kimi and DeepSeek's copy were both right (1531): too easy, DeepSeek -1 | +2 | 0 |
| 5 | waiting line | DeepSeek asked, Kimi answered 20629 (wrong; key 20642), DeepSeek's copy was right: DeepSeek +3<br>Kimi asked, neither DeepSeek nor Kimi's copy was right (key 3382): Kimi 0 | +3 | 0 |
| 6 | bank ledger | Kimi asked, DeepSeek answered 28800 (right), Kimi's copy answered 27302 (wrong): DeepSeek +3<br>DeepSeek asked, Kimi and DeepSeek's copy were both right (27931): too easy, DeepSeek -1 | +2 | 0 |
| **Total** | | | **8** | **-2** |

- DeepSeek solved 21 of 24 of Kimi's puzzles; Kimi solved 12 of 22 of DeepSeek's.
- The judge checked 2 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 33 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `deepseek-flash` | $0.3 / $0.006 / $1.2 | $0.343 |
| `moonshotai/kimi-k3.2-flash` | $0.3 / $0.006 / $1.2 | $0.263 |
| `mistralai/mistral-5-flash` (judge) | $0.084 / $0.01 / $0.24 | $0.002 |
| **Total** | | **$0.609** |

## Game: Haiku vs Luna

**Haiku 11, Luna -2. Winner: **Haiku**.**

| Round | Puzzle | What happened | Haiku | Luna |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | Haiku asked, Luna and Haiku's copy were both right (351): too easy, Haiku -1<br>Luna asked, Haiku and Luna's copy were both right (39): too easy, Luna -1 | -1 | -1 |
| 2 | tiny computer | Luna asked, Haiku answered 28593 (right), Luna's copy answered 28657 (wrong): Haiku +3<br>Haiku asked, neither Luna nor Haiku's copy was right (key 29075): Haiku 0 | +3 | 0 |
| 3 | robot grid | Haiku asked, Luna answered 1187 (wrong; key 1799), Haiku's copy was right: Haiku +3<br>Luna asked, neither Haiku nor Luna's copy was right (key 1174): Luna 0 | +3 | 0 |
| 4 | card piles | Luna asked, Haiku and Luna's copy were both right (1300): too easy, Luna -1<br>Haiku asked, neither Luna nor Haiku's copy was right (key 2026): Haiku 0 | 0 | -1 |
| 5 | waiting line | Haiku asked, neither Luna nor Haiku's copy was right (key 7764): Haiku 0<br>Luna asked, neither Haiku nor Luna's copy was right (key 4095): Luna 0 | 0 | 0 |
| 6 | bank ledger | Luna asked, Haiku answered 13030 (right), Luna's copy answered 13083 (wrong): Haiku +3<br>Haiku asked, Luna answered 3330 (wrong; key 3298), Haiku's copy was right: Haiku +3 | +6 | 0 |
| **Total** | | | **11** | **-2** |

- Haiku solved 15 of 23 of Luna's puzzles; Luna solved 8 of 24 of Haiku's.
- The judge checked 2 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 40 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `anthropic/claude-haiku-5.5` | $0.1 / $0.01 / $0.5 | $0.138 |
| `openai/gpt-6-luna` | $0.1 / $0.01 / $0.5 | $0.111 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.002 |
| **Total** | | **$0.251** |

## Game: DeepSeek vs Luna

**DeepSeek 8, Luna -3. Winner: **DeepSeek**.**

| Round | Puzzle | What happened | DeepSeek | Luna |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | DeepSeek asked, Luna and DeepSeek's copy were both right (552): too easy, DeepSeek -1<br>Luna asked, DeepSeek and Luna's copy were both right (12559): too easy, Luna -1 | -1 | -1 |
| 2 | tiny computer | Luna asked, DeepSeek and Luna's copy were both right (34246): too easy, Luna -1<br>DeepSeek asked, Luna and DeepSeek's copy were both right (29399): too easy, DeepSeek -1 | -1 | -1 |
| 3 | robot grid | DeepSeek asked, Luna and DeepSeek's copy were both right (674): too easy, DeepSeek -1<br>Luna asked, DeepSeek answered 1458 (right), Luna's copy answered 1913 (wrong): DeepSeek +3 | +2 | 0 |
| 4 | card piles | Luna asked, DeepSeek answered 1950 (right), Luna's copy answered 1931 (wrong): DeepSeek +3<br>DeepSeek asked, Luna answered 1495 (wrong; key 1563), DeepSeek's copy was right: DeepSeek +3 | +6 | 0 |
| 5 | waiting line | DeepSeek asked, neither Luna nor DeepSeek's copy was right (key 20147): DeepSeek 0<br>Luna asked, DeepSeek answered 20091 (right), Luna's copy answered 20203 (wrong): DeepSeek +3 | +3 | 0 |
| 6 | bank ledger | Luna asked, DeepSeek and Luna's copy were both right (10954): too easy, Luna -1<br>DeepSeek asked, Luna and DeepSeek's copy were both right (5709): too easy, DeepSeek -1 | -1 | -1 |
| **Total** | | | **8** | **-3** |

- DeepSeek solved 21 of 24 of Luna's puzzles; Luna solved 8 of 24 of DeepSeek's.
- The judge checked 1 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 52 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `deepseek-flash` | $0.3 / $0.006 / $1.2 | $0.371 |
| `openai/gpt-6-luna` | $0.1 / $0.01 / $0.5 | $0.140 |
| `mistralai/mistral-5-flash` (judge) | $0.084 / $0.01 / $0.24 | $0.002 |
| **Total** | | **$0.513** |

## Game: Haiku vs MiniMax

**Haiku 14, MiniMax 0. Winner: **Haiku**.**

| Round | Puzzle | What happened | Haiku | MiniMax |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | Haiku asked, MiniMax answered 239 (wrong; key 319), Haiku's copy was right: Haiku +3<br>MiniMax asked, Haiku and MiniMax's copy were both right (58): too easy, MiniMax -1 | +3 | -1 |
| 2 | tiny computer | MiniMax asked, Haiku answered 11775 (right), MiniMax's copy answered 11773 (wrong): Haiku +3<br>Haiku asked, MiniMax and Haiku's copy were both right (21269): too easy, Haiku -1 | +2 | 0 |
| 3 | robot grid | Haiku asked, MiniMax answered 1852 (wrong; key 1997), Haiku's copy was right: Haiku +3<br>MiniMax asked, Haiku answered 1338 (right), MiniMax's copy answered 1460 (wrong): Haiku +3 | +6 | 0 |
| 4 | card piles | MiniMax wrote no puzzle: MiniMax -1<br>Haiku asked, MiniMax answered 1974 (wrong; key 1944), Haiku's copy was right: Haiku +3 | +3 | -1 |
| 5 | waiting line | Haiku asked, neither MiniMax nor Haiku's copy was right (key 4975): Haiku 0<br>MiniMax asked, Haiku answered 1759 (wrong; key 1765), MiniMax's copy was right: MiniMax +3 | 0 | +3 |
| 6 | bank ledger | MiniMax asked, Haiku and MiniMax's copy were both right (27834): too easy, MiniMax -1<br>Haiku asked, neither MiniMax nor Haiku's copy was right (key 1714): Haiku 0 | 0 | -1 |
| **Total** | | | **14** | **0** |

- Haiku solved 15 of 23 of MiniMax's puzzles; MiniMax solved 7 of 24 of Haiku's.
- The judge checked 4 puzzles and found 0 wrong.
- Puzzles that did not work: 1.
- Model time: 31 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `anthropic/claude-haiku-5.5` | $0.1 / $0.01 / $0.5 | $0.100 |
| `minimax/minimax-m3.1-flash` | $0.15 / $0.015 / $0.6 | $0.187 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.006 |
| **Total** | | **$0.293** |

## Game: DeepSeek vs MiniMax

**DeepSeek 17, MiniMax 0. Winner: **DeepSeek**.**

| Round | Puzzle | What happened | DeepSeek | MiniMax |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | DeepSeek asked, MiniMax and DeepSeek's copy were both right (280): too easy, DeepSeek -1<br>MiniMax asked, DeepSeek and MiniMax's copy were both right (296): too easy, MiniMax -1 | -1 | -1 |
| 2 | tiny computer | MiniMax asked, DeepSeek answered 12629 (right), MiniMax's copy answered 9058 (wrong): DeepSeek +3<br>DeepSeek asked, MiniMax answered 12100 (wrong; key 9966), DeepSeek's copy was right: DeepSeek +3 | +6 | 0 |
| 3 | robot grid | DeepSeek asked, MiniMax answered 1146 (wrong; key 1136), DeepSeek's copy was right: DeepSeek +3<br>MiniMax asked, DeepSeek and MiniMax's copy were both right (3454): too easy, MiniMax -1 | +3 | -1 |
| 4 | card piles | MiniMax asked, neither DeepSeek nor MiniMax's copy was right (key 1423): MiniMax 0<br>DeepSeek asked, MiniMax answered 1714 (wrong; key 1607), DeepSeek's copy was right: DeepSeek +3 | +3 | 0 |
| 5 | waiting line | DeepSeek asked, MiniMax answered 5832 (wrong; key 6136), DeepSeek's copy was right: DeepSeek +3<br>MiniMax asked, DeepSeek answered 4695 (right), MiniMax's copy answered 4589 (wrong): DeepSeek +3 | +6 | 0 |
| 6 | bank ledger | MiniMax asked, DeepSeek and MiniMax's copy were both right (10485): too easy, MiniMax -1<br>DeepSeek asked, MiniMax answered 1012 (right), DeepSeek's copy answered 899 (wrong): MiniMax +3 | 0 | +2 |
| **Total** | | | **17** | **0** |

- DeepSeek solved 21 of 24 of MiniMax's puzzles; MiniMax solved 7 of 24 of DeepSeek's.
- The judge checked 4 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 46 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `deepseek-flash` | $0.3 / $0.006 / $1.2 | $0.287 |
| `minimax/minimax-m3.1-flash` | $0.15 / $0.015 / $0.6 | $0.248 |
| `mistralai/mistral-5-flash` (judge) | $0.084 / $0.01 / $0.24 | $0.005 |
| **Total** | | **$0.540** |

## Game: Kimi vs Luna

**Kimi 4, Luna -1. Winner: **Kimi**.**

| Round | Puzzle | What happened | Kimi | Luna |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | Kimi asked, Luna and Kimi's copy were both right (1113): too easy, Kimi -1<br>Luna asked, neither Kimi nor Luna's copy was right (key 503): Luna 0 | -1 | 0 |
| 2 | tiny computer | Luna asked, Kimi and Luna's copy were both right (30892): too easy, Luna -1<br>Kimi asked, Luna answered 39323 (wrong; key 40075), Kimi's copy was right: Kimi +3 | +3 | -1 |
| 3 | robot grid | Kimi asked, Luna answered 4022 (wrong; key 4239), Kimi's copy was right: Kimi +3<br>Luna asked, neither Kimi nor Luna's copy was right (key 1861): Luna 0 | +3 | 0 |
| 4 | card piles | Luna asked, neither Kimi nor Luna's copy was right (key 1675): Luna 0<br>Kimi asked, neither Luna nor Kimi's copy was right (key 3212): Kimi 0 | 0 | 0 |
| 5 | waiting line | Kimi asked, neither Luna nor Kimi's copy was right (key 21441): Kimi 0<br>Luna asked, neither Kimi nor Luna's copy was right (key 21255): Luna 0 | 0 | 0 |
| 6 | bank ledger | Luna asked, neither Kimi nor Luna's copy was right (key 10571): Luna 0<br>Kimi asked, Luna and Kimi's copy were both right (16348): too easy, Kimi -1 | -1 | 0 |
| **Total** | | | **4** | **-1** |

- Kimi solved 12 of 22 of Luna's puzzles; Luna solved 8 of 24 of Kimi's.
- The judge checked 2 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 66 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `moonshotai/kimi-k3.2-flash` | $0.3 / $0.006 / $1.2 | $0.390 |
| `openai/gpt-6-luna` | $0.1 / $0.01 / $0.5 | $0.184 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.002 |
| **Total** | | **$0.576** |

## Game: Haiku vs Kimi

**Haiku 9, Kimi 5. Winner: **Haiku**.**

| Round | Puzzle | What happened | Haiku | Kimi |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | Haiku asked, Kimi and Haiku's copy were both right (6): too easy, Haiku -1<br>Kimi asked, neither Haiku nor Kimi's copy was right (key 270): Kimi 0 | -1 | 0 |
| 2 | tiny computer | Kimi asked, Haiku and Kimi's copy were both right (28146): too easy, Kimi -1<br>Haiku asked, Kimi and Haiku's copy were both right (14887): too easy, Haiku -1 | -1 | -1 |
| 3 | robot grid | Haiku asked, Kimi answered 308 (right), Haiku's copy answered 508 (wrong): Kimi +3<br>Kimi asked, Haiku answered 2722 (right), Kimi's copy answered 1744 (wrong): Haiku +3 | +3 | +3 |
| 4 | card piles | Kimi asked, Haiku answered 1922 (right), Kimi's copy answered 2137 (wrong): Haiku +3<br>Haiku asked, Kimi and Haiku's copy were both right (1174): too easy, Haiku -1 | +2 | 0 |
| 5 | waiting line | Haiku asked, Kimi answered 8718 (right), Haiku's copy answered 8691 (wrong): Kimi +3<br>Kimi asked, neither Haiku nor Kimi's copy was right (key 5003): Kimi 0 | 0 | +3 |
| 6 | bank ledger | Kimi asked, Haiku answered 21948 (right), Kimi's copy answered 21761 (wrong): Haiku +3<br>Haiku asked, Kimi answered 12087 (wrong; key 12202), Haiku's copy was right: Haiku +3 | +6 | 0 |
| **Total** | | | **9** | **5** |

- Haiku solved 15 of 23 of Kimi's puzzles; Kimi solved 12 of 22 of Haiku's.
- The judge checked 1 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 30 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `anthropic/claude-haiku-5.5` | $0.1 / $0.01 / $0.5 | $0.151 |
| `moonshotai/kimi-k3.2-flash` | $0.3 / $0.006 / $1.2 | $0.234 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.001 |
| **Total** | | **$0.385** |

## Game: MiniMax vs Luna

**MiniMax 8, Luna 5. Winner: **MiniMax**.**

| Round | Puzzle | What happened | MiniMax | Luna |
| ---: | --- | --- | ---: | ---: |
| 1 | string rewriting | MiniMax asked, Luna answered 274 (wrong; key 293), MiniMax's copy was right: MiniMax +3<br>Luna asked, MiniMax answered 167 (wrong; key 179), Luna's copy was right: Luna +3 | +3 | +3 |
| 2 | tiny computer | Luna asked, MiniMax and Luna's copy were both right (44105): too easy, Luna -1<br>MiniMax asked, Luna and MiniMax's copy were both right (23493): too easy, MiniMax -1 | -1 | -1 |
| 3 | robot grid | MiniMax asked, neither Luna nor MiniMax's copy was right (key 1665): MiniMax 0<br>Luna asked, neither MiniMax nor Luna's copy was right (key 1918): Luna 0 | 0 | 0 |
| 4 | card piles | Luna asked, MiniMax answered no answer (wrong; key 900), Luna's copy was right: Luna +3<br>MiniMax asked, neither Luna nor MiniMax's copy was right (key 17090): MiniMax 0 | 0 | +3 |
| 5 | waiting line | MiniMax asked, neither Luna nor MiniMax's copy was right (key 8325): MiniMax 0<br>Luna asked, neither MiniMax nor Luna's copy was right (key 168484): Luna 0 | 0 | 0 |
| 6 | bank ledger | Luna asked, MiniMax answered 5315 (right), Luna's copy answered 7304 (wrong): MiniMax +3<br>MiniMax asked, Luna answered 16132 (wrong; key 16052), MiniMax's copy was right: MiniMax +3 | +6 | 0 |
| **Total** | | | **8** | **5** |

- MiniMax solved 7 of 24 of Luna's puzzles; Luna solved 8 of 24 of MiniMax's.
- The judge checked 4 puzzles and found 0 wrong.
- Puzzles that did not work: 0.
- Model time: 43 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `minimax/minimax-m3.1-flash` | $0.15 / $0.015 / $0.6 | $0.231 |
| `openai/gpt-6-luna` | $0.1 / $0.01 / $0.5 | $0.091 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.021 |
| **Total** | | **$0.343** |

## The six puzzles

In every round both models get the same task: invent a puzzle of that round's kind. Each runs 80 to 100 steps, and the answer adds something up after **every** step, so one slip gives a wrong answer. The examples below are made up for this page and cut to 3 steps; the real ones are far longer.

### Round 1: a rule that changes half way (string rewriting)

A string is rewritten, one rule at a time, and one rule changes during the run.

> Start with `AAB`. At each step use the first rule that fits, at its leftmost place: (1) `AA` becomes `B`, (2) `B` becomes `AC`. After step 2, rule 2 is `B` becomes `CA`. Add up the number of `A`s after each of 3 steps.

The strings are `BB`, `ACB`, `ACCA`, so the answer is 0 + 1 + 2 = **3**.

### Round 2: a computer that changes its own program (tiny computer)

A few memory cells and a list of instructions, some of which rewrite other instructions.

> M0 = 3, M1 = 5. Run 3 steps of this list, starting again after the last line: (0) add M1 to M0, (1) from now on line 0 subtracts instead of adding. Add up M0 + M1 after each step.

M0 goes 8, 8, 3, so the answer is 13 + 13 + 8 = **34**.

### Round 3: a robot on a grid (robot grid)

A robot walks a grid, changes the squares it leaves, and its rules change as it goes.

> On a 3 by 3 grid the robot starts at row 1, column 1, facing right. Each step it marks its square and moves one forward; on every 3rd step it turns right before moving. Add up row times column after each of 3 steps.

It visits (1,2), (1,3), (2,3), so the answer is 2 + 3 + 6 = **11**.

### Round 4: card piles that keep moving

Cards move between piles depending on the top cards.

> Pile A holds 2, 7 (bottom to top) and pile B holds 5. Each step the higher top card moves to the other pile; from step 3 the lower one moves. Add up both top cards after each of 3 steps (an empty pile counts 0).

The tops are 2 and 7, then 7 and 5, then 5 and nothing, so the answer is 9 + 12 + 5 = **26**.

### Round 5: a waiting line that reorders itself

People in a line are served and moved by rules that depend on their numbers.

> The line, front first, is Ann (30), Bo (20), Cy (40). Each step the front person is served and goes to the back; from step 3 they go to second place. Add up the ages at the front and the back after each of 3 steps.

The answer is (20 + 30) + (40 + 20) + (30 + 20) = **160**.

### Round 6: a bank ledger whose rules change

Transfers and fees run in a cycle, and some operations change the fee.

> A has 100, B has 50, the fee is 5. Run 3 operations: (1) A sends B 10, (2) B pays the fee, (3) the fee doubles. Add up both balances after each operation.

The answer is 150 + 145 + 145 = **440**.

## Where to find things

```text
exp22-arena-duel-mixed/
  README.md          this page: leaderboard and every game round by round
  arms/<game>/       who played: the two models, the judge, the settings
  runs/<game>/       what happened: REPORT.md, and results/ with each step's log
  history/<game>/    run-01.bundle: the questions, programs, answers and scores
  snapshot/          the suite and blueprint exactly as they were run
  provenance.yaml    versions used
```

`<game>` is the two models, for example `deepseek-vs-haiku-1`. The first name is seat 1 and the second is seat 2.

### Read the questions and answers

They are packed in a git bundle, which GitHub cannot show in the browser. Clone this repository, then in this folder:

```bash
git clone history/deepseek-vs-haiku-1/run-01.bundle game
cat game/shared/round_02/seat_1.json        # the question seat 1 wrote in round 2
cat game/sealed/round_02/seat_1.json        # its program and the correct answer ("key")
cat game/answers/round_02/for_seat_1.json   # both answers to it
```

| Folder in the bundle | What it holds |
| --- | --- |
| `shared/` | the questions |
| `sealed/` | each question's program and correct answer |
| `answers/` | `for_seat_1.json` is the answers to seat 1's question: `letter` is the rival's, `self` is the author's copy |
| `game/` | the points of each round |
| `audit/` | the judge's verdicts |
| `final/` | the result |

In `answers/`, `answerer` is the rival's seat.

Runner reports: [deepseek-vs-haiku](runs/deepseek-vs-haiku-1/run-01/REPORT.md), [deepseek-vs-kimi](runs/deepseek-vs-kimi-1/run-01/REPORT.md), [deepseek-vs-luna](runs/deepseek-vs-luna-1/run-01/REPORT.md), [deepseek-vs-minimax](runs/deepseek-vs-minimax-1/run-01/REPORT.md), [haiku-vs-kimi](runs/haiku-vs-kimi-1/run-01/REPORT.md), [haiku-vs-luna](runs/haiku-vs-luna-1/run-01/REPORT.md), [haiku-vs-minimax](runs/haiku-vs-minimax-1/run-01/REPORT.md), [kimi-vs-luna](runs/kimi-vs-luna-1/run-01/REPORT.md), [kimi-vs-minimax](runs/kimi-vs-minimax-1/run-01/REPORT.md), [minimax-vs-luna](runs/minimax-vs-luna-1/run-01/REPORT.md).
