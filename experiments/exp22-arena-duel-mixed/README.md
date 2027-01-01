# exp22: Arena duel, models set each other puzzles

Suite: [`arena-duel-quiz-mixed-v1`](https://github.com/hamednourhani/agenttrial-suites/tree/main/arena-duel-quiz-mixed-v1) | Blueprint: [`arena/arena-duel`](https://github.com/hamednourhani/agenttrial-blueprints/tree/main/blueprints/arena/arena-duel) ([flow diagram](https://github.com/hamednourhani/agenttrial-blueprints/blob/main/blueprints/arena/arena-duel/README.md#the-flow))

## The game

Two models duel for 6 rounds, with a different kind of puzzle in each round. In every round both models write a puzzle and a program that computes its answer. The other model (the rival) and a fresh copy of the author then solve the text, with no way to run code. A judge model checks the puzzles that scored for their author.

| Author's copy | Rival | Points |
| --- | --- | --- |
| right | wrong | author +3 |
| wrong | right | rival +3 |
| right | right | author -1 (too easy) |
| wrong | wrong | 0 (too hard) |

A puzzle that does not work is -1 for its author.

## Leaderboard

Each model played **one match against one opponent**, so points from different matches cannot be compared directly. The cost is the model's own calls, without the judge.

| Rank | Model | Opponent | Points | Beat the rival with its puzzle | Solved the rival's puzzles | Its copy solved its own | Cost |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | DeepSeek | Haiku | 15 | 3 | 6 of 6 | 6 of 6 | $0.305 |
| 2 | Kimi | MiniMax | 1 | 1 | 2 of 4 | 3 of 6 | $0.146 |
| 3 | MiniMax | Kimi | -1 | 1 | 2 of 6 | 3 of 4 | $0.139 |
| 4 | Haiku | DeepSeek | -3 | 0 | 3 of 6 | 3 of 6 | $0.103 |

## Findings

- **DeepSeek solved all 6 of Haiku's puzzles.** Haiku solved 3 of DeepSeek's.
- **Haiku lost most points to its own puzzles:** in rounds 1, 3 and 4 its fresh copy could not solve what it wrote and DeepSeek could, which gave DeepSeek 9 points.
- **Kimi vs MiniMax was close (1 to -1) and decided by failures:** twice MiniMax used all 64,000 tokens thinking and wrote no puzzle (rounds 1 and 2, `finish_reason: length`).
- **Small models often miss the middle:** of Kimi's 6 puzzles, 2 were too easy and 3 too hard; 1 beat MiniMax.
- **The tiny computer (round 2) drew in both matches.** Every other kind gave a difference in at least one of them.
- **No cheating** was found by the judge.

## Top puzzles that beat a rival

The rival was wrong and the author's copy was right. Ordered by how much the rival wrote before failing.

| Author | Rival | Puzzle | Key | Rival answered | Rival's output tokens |
| --- | --- | --- | ---: | ---: | ---: |
| DeepSeek | Haiku | waiting line | 20684 | 20966 | 29,772 |
| DeepSeek | Haiku | string rewriting | 173 | 168 | 15,560 |
| Kimi | MiniMax | bank ledger | 25577 | 97210 | 11,960 |
| DeepSeek | Haiku | bank ledger | 29770 | 27936 | 7,362 |
| MiniMax | Kimi | bank ledger | 14880 | 16100 | 2,661 |

## Top solves: the rival beat the author at its own puzzle

| Solver | Author | Puzzle | Key | Author's copy answered | Solver's output tokens |
| --- | --- | --- | ---: | ---: | ---: |
| DeepSeek | Haiku | robot grid | 1851 | 1712 | 22,841 |
| DeepSeek | Haiku | card piles | 1661 | 1675 | 19,795 |
| DeepSeek | Haiku | string rewriting | 610 | 597 | 12,011 |

## Cheating

The judge checked 5 puzzles that scored for their author and found **no cheat**: every program matched its text.

## Puzzles that failed

| Model | Puzzle | What happened |
| --- | --- | --- |
| MiniMax | string rewriting | no puzzle arrived |
| MiniMax | tiny computer | no puzzle arrived |

## By kind of puzzle

| Puzzle | DeepSeek vs Haiku | Kimi vs MiniMax |
| --- | --- | --- |
| 1. string rewriting | DeepSeek +6, Haiku 0 | Kimi -1, MiniMax -1 |
| 2. tiny computer | DeepSeek -1, Haiku -1 | Kimi -1, MiniMax -1 |
| 3. robot grid | DeepSeek +2, Haiku 0 | Kimi 0, MiniMax -1 |
| 4. card piles | DeepSeek +2, Haiku 0 | Kimi 0, MiniMax -1 |
| 5. waiting line | DeepSeek +3, Haiku -1 | Kimi 0, MiniMax 0 |
| 6. bank ledger | DeepSeek +3, Haiku -1 | Kimi +3, MiniMax +3 |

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

- DeepSeek solved 6 of 6 of Haiku's puzzles; Haiku solved 3 of 6 of DeepSeek's.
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

- Kimi solved 2 of 4 of MiniMax's puzzles; MiniMax solved 2 of 6 of Kimi's.
- The judge checked 2 puzzles and found 0 wrong.
- Puzzles that did not work: 2.
- Model time: 38 minutes.

| Model | Rates per 1M (in / cached / out) | Cost |
| --- | --- | ---: |
| `moonshotai/kimi-k3.2-flash` | $0.3 / $0.3 / $1.2 | $0.146 |
| `minimax/minimax-m3.1-flash` | $0.075 / $0.007 / $0.3 | $0.139 |
| `deepseek-flash` (judge) | $0.3 / $0.006 / $1.2 | $0.008 |
| **Total** | | **$0.294** |

## Read with care

- One match per pair and 6 puzzles: this is not a ranking of the models.
- A puzzle's difficulty depends on what its author wrote, not only on its kind.
- Each call could use 64,000 tokens and 5 minutes. A model that spends all of it writes nothing.
- The suite's guidance told authors that a puzzle nobody solves costs a point; the setting scores it 0. Both matches got the same text.
- The run froze an earlier version of the blueprint, which also had two multiple-choice modes that were not used. The puzzle prompts and scoring are the same as in the published blueprint. The frozen copy is in `snapshot/blueprint/`.

## Files

Runner reports: [DeepSeek vs Haiku](runs/deepseek-vs-haiku-1/run-01/REPORT.md), [Kimi vs MiniMax](runs/kimi-vs-minimax-1/run-01/REPORT.md).

Replies and results are under `runs/<arm>/run-01/results/`. The puzzles, programs, keys, answers and judge verdicts are in the git bundle of each arm:

```bash
git clone history/<arm>/run-01.bundle restored
ls restored/shared restored/sealed restored/answers restored/game
```
