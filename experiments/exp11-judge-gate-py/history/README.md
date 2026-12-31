# Workspace History: exp11-judge-gate-py

Git bundle exported from the runner bare git repo (`runs/judged/run-01/git`): commits before each stage and at the end of each task, with the code, the judge's record in `judge/verdict.json` and the gate's results.

```bash
git clone experiments/exp11-judge-gate-py/history/judged/run-01.bundle restored
git -C restored log --oneline | head
git -C restored show $(git -C restored log --format=%h --grep='end of task_05' | head -1):judge/verdict.json
```
