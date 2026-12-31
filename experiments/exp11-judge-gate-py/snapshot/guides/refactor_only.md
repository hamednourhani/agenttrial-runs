# Continuous Refactoring & DRY Discipline

Treat refactoring as normal engineering work on every iteration, not a deferred cleanup:

1. **Before adding a feature:** Inspect nearby code for existing helpers, invariants, or abstractions to reuse. If the change would tangle unrelated responsibilities or duplicate existing logic, refactor the affected area cleanly first.
2. **DRY & Rule of Three (Abstract When Repeating):** When you notice validation, state transitions, policy rules, formatting, or calculations repeating — or about to be needed in 2+ places — extract a single well-named function, class, or helper and call it from every site. Do not leave near-duplicate branches behind.
3. **When modifying a shared rule:** Change the owning rule/helper directly, trace all callers across the codebase, and keep behavior consistent everywhere rather than bolting on special-case `if` overrides.
4. **After editing:** Remove dead code, unused imports, redundant branches, and stale compatibility shims. Confirm clean wiring before submitting.
