# Python Engineering & Quality Guide

Follow these engineering principles on every change while satisfying the exact public contract. Let your module layout fit the problem naturally — optimize for clarity, low change cost, and reliability rather than ceremony or arbitrary numeric limits.

## 1. Core Guardrails (Always / Never)

- **Always** read `ARCHITECTURE.md` first (when present) to locate the owning modules before scanning files.
- **Always** keep directory structure shallow and descriptive so related behavior is easy to find and change together.
- **Always** start Python modules with `from __future__ import annotations`, annotate public signatures, and use `@dataclass(frozen=True)` for immutable value objects.
- **Always** keep imports clean and acyclic, keeping constructors and operation registration consistent when modifying imports or handlers.
- **Never** access another module's `_private` attributes/helpers or mutate another component's internal dicts directly.
- **Never** use module-level mutable state or mutable default arguments (`def f(x=[])`).
- Avoid premature abstraction: keep simple local logic inline until the same non-trivial rule repeats 3+ times across operations.

## 2. Core Engineering Principles

- **Pragmatic Cohesion & Decomposition:** Keep each module and function focused on one clear, cohesive responsibility. Split code when it mixes unrelated concerns, duplicates logic, or becomes genuinely hard to read and modify — **not** merely to hit an arbitrary line count. Likewise, avoid creating tiny pass-through wrapper files when a cohesive module is clearer.
- **Pragmatic Rule of Three (No Premature Abstraction):** Extract a shared helper only when the exact same non-trivial rule repeats 3+ times across operations and clearly shares one lifecycle. Do not refactor unrelated working modules during a feature task.
- **Low Coupling & Encapsulation:** Keep internal state private to its owning module. Expose narrow, typed methods/functions and return immutable values or shallow copies so callers cannot accidentally corrupt shared state.
- **Single Source of Truth:** Store each business rule, invariant, and calculation in exactly one authoritative place. When requirements evolve or replace an earlier rule, update that single source and every caller cleanly instead of patching around it in callers.
- **Composition Over Global State:** Instantiate per-system state inside `create_system()` and pass collaborators explicitly (no hidden singletons or shared module caches).

## 3. Clean Routing & Single Error Boundary

Keep `b2b_retail/__init__.py` minimal (re-export `create_system` only). Centralize request validation, operation dispatch, and error-to-envelope translation in one thin entry module instead of duplicating `try/except` or long `if/elif` chains:

```python
Handler = Callable[[dict[str, Any]], dict[str, Any]]

class SystemFacade:
    def __init__(self, handlers: dict[str, Handler]) -> None:
        self._handlers = handlers

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return err("INVALID_REQUEST", "Request must be a dict.")
        handler = self._handlers.get(request.get("op"))
        if handler is None:
            return err("UNKNOWN_OP", f"Unknown op: {request.get('op')}")
        try:
            return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
```

Wire collaborators and register every operation once in a single composition root:

```python
def create_system() -> SystemFacade:
    store = ItemStore()
    service = ItemService(items=store)
    handlers: dict[str, Handler] = {
        "register_item": lambda req: _register_item(service, req),
    }
    return SystemFacade(handlers)
```

## 4. Code Smells to Avoid

- **God files / god classes** mixing unrelated concerns, state dicts, validation, and routing.
- **Monolithic `if op == ...: elif op == ...:` chains** instead of a dispatch registry.
- **Over-fragmented boilerplate:** dozens of tiny pass-through files or trivial wrapper classes that add indirection without clarifying rules or isolating change.
- **Silent patch workarounds:** ad-hoc overrides in callers instead of updating the authoritative owning module.
- **Catch-all `utils.py` / `helpers.py` dumping grounds** or circular imports.

## 5. Living `ARCHITECTURE.md`

Maintain a concise `ARCHITECTURE.md` at the workspace root as a quick navigation map:

- **Module Map:** `path` → one-line responsibility
- **Operation Index:** `op` → owning module/function
- **Core Invariants & Key Decisions:** brief bullets on shared rules and structural choices

Keep each entry brief (one line per module and one line per operation) and update `ARCHITECTURE.md` whenever modules, operations, or shared invariants change.
