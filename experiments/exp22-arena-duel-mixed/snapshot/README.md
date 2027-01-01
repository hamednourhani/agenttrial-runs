# arena-duel-quiz-mixed-v1

A **quiz duel with six kinds of puzzle, one per round**, for the `arena-duel` blueprint (`answer_mode: program`). The asker's program prints the key, and the other model and a fresh copy of the asker solve the same text.

| Round | Puzzle | Size |
| --- | --- | --- |
| 1 | string rewriting | about 80 rewrites |
| 2 | a tiny computer that changes its own program | 100 steps |
| 3 | a robot that changes the grid it walks on | 100 steps |
| 4 | card piles | 100 steps |
| 5 | a waiting line that reorders itself | 100 steps |
| 6 | a bank ledger whose rules change | 100 steps |

The suite fixes the kinds, the sizes and the points. The puzzles themselves are written by the models, so they differ from game to game. A match is 6 rounds.

Points: only your copy solves your puzzle, +3 for you; only the other model solves it, +3 for them; both solve it, -1 for you (too easy); neither solves it, 0; no working puzzle, -1.
