# Python Engineering & Quality Guide

Follow these engineering principles on every change while satisfying the exact public contract. Let your module layout fit the problem naturally — optimize for clarity, low change cost, and reliability rather than ceremony or arbitrary numeric limits.

## 1. Core Guardrails (Always / Never)

- **Always** read `ARCHITECTURE.md` first (when present) to locate the owning modules before scanning files.
- **Always** keep directory structure shallow and descriptive so related behavior is easy to find and change together.
- **Always** start Python modules with `from __future__ import annotations`, annotate public signatures, and use `@dataclass(frozen=True)` for immutable value objects.
- **Always** keep imports clean and acyclic, keeping constructors and operation registration consistent when modifying imports or handlers.
- **Never** access another module's `_private` attributes/helpers or mutate another component's internal dicts directly.
- **Never** use module-level mutable state or mutable default arguments (`def f(x=[])`).
- **Never** copy-paste shared validation, invariants, or calculations across operations — extract and reuse one authoritative helper.

## 2. Core Engineering Principles

- **Pragmatic Cohesion & Decomposition:** Keep each module and function focused on one clear, cohesive responsibility. Split code when it mixes unrelated concerns, duplicates logic, or becomes genuinely hard to read and modify — **not** merely to hit an arbitrary line count. Likewise, avoid creating tiny pass-through wrapper files when a cohesive module is clearer.
- **DRY & Rule of Three (Abstract When Repeating):** When you notice validation, state transitions, policy rules, formatting, or calculations repeating — or about to be needed in 2+ places — extract a single well-named function, class, or policy module and call it from every site. Do not leave near-duplicate branches behind.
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

## 4. Continuous Refactoring Discipline (Every Iteration)

Treat refactoring as normal engineering work, not a deferred cleanup:

1. **Before adding a feature:** Check `ARCHITECTURE.md` and nearby code for existing helpers, invariants, or abstractions to reuse. If the change would tangle unrelated responsibilities or duplicate existing logic, refactor the affected area cleanly first.
2. **When modifying a shared rule:** Change the owning rule/helper directly, trace all callers across the codebase, and keep behavior consistent everywhere rather than bolting on special-case `if` overrides.
3. **After editing:** Remove dead code, unused imports, redundant branches, and stale compatibility shims. Confirm clean wiring before submitting.

## 5. Code Smells to Avoid

- **God files / god classes** mixing unrelated concerns, state dicts, validation, and routing.
- **Monolithic `if op == ...: elif op == ...:` chains** instead of a dispatch registry.
- **Copy-pasted checks or math** (type/string/range checks, rounding, state lookups, response builders) instead of one reusable helper.
- **Over-fragmented boilerplate:** dozens of tiny pass-through files or trivial wrapper classes that add indirection without clarifying rules or isolating change.
- **Silent patch workarounds:** ad-hoc overrides in callers instead of updating the authoritative owning module.
- **Catch-all `utils.py` / `helpers.py` dumping grounds** or circular imports.

## 6. Living `ARCHITECTURE.md`

Maintain a concise `ARCHITECTURE.md` at the workspace root as a quick navigation map:

- **Module Map:** `path` → one-line responsibility
- **Operation Index:** `op` → owning module/function
- **Core Invariants & Key Decisions:** brief bullets on shared rules and structural choices

Keep each entry brief (one line per module and one line per operation) and update `ARCHITECTURE.md` whenever modules, operations, or shared invariants change.


## 7. Strict Enterprise DDD & Clean Architecture Ceremony

Every feature MUST strictly conform to the following layered package architecture:

- `b2b_retail/domain/entities/` - aggregate roots and entity classes with private attributes and explicit getters/setters
- `b2b_retail/domain/value_objects/` - immutable `@dataclass(frozen=True)` value objects for every identifier, quantity, money amount, date, and enum wrapper
- `b2b_retail/domain/policies/` - pure policy objects encapsulating business rules and invariants
- `b2b_retail/application/commands/` - one class per mutating command with an explicit `execute(cmd)` method
- `b2b_retail/application/queries/` - one class per read-only query with an explicit `handle(query)` method
- `b2b_retail/application/dto/` - frozen `*Command`, `*Query`, and `*Result` DTO dataclasses for every operation boundary
- `b2b_retail/infrastructure/repositories/` - abstract base class (`ABC`) repository interfaces plus concrete in-memory repository implementations and explicit entity-to-dict mappers

Mandatory numeric and documentation standards (no exceptions):

- Maximum **120 lines per file** (excluding blank lines and docstrings). Split immediately when approaching the limit.
- Maximum **20 lines per function/method**. Extract private helper methods whenever a function grows longer.
- Maximum **3 parameters per function/method**. Wrap additional inputs in a frozen `*Command`, `*Query`, or `*Config` dataclass.
- Dedicated `*Validator` class per aggregate root performing all input and domain validation separately from services.
- Dedicated `*Mapper` module converting between internal entities/value objects and API dicts.
- Full Google-style docstrings (`Args:`, `Returns:`, `Raises:`) on **every** module, class, public method, and private helper.
- Maintain **three living documents** updated on every single iteration:
  1. `ARCHITECTURE.md` (full module map, dependency graph summary, and operation index)
  2. `DESIGN_DECISIONS.md` (append-only Architecture Decision Record log with Context, Decision, Alternatives Considered, and Consequences for every non-trivial design choice)
  3. `CHANGELOG_INTERNAL.md` (dated per-iteration changelog listing every module added, modified, or refactored)

## 8. General Organization Engineering Handbook (Shared Skills)

> Standard company-wide engineering standards attached to all repositories. Follow applicable sections carefully.

### 8.1 REST / HTTP API Versioning & Pagination Standards
- All external HTTP endpoints must be prefixed with `/api/v1/` and return standard RFC 7807 `application/problem+json` error payloads containing `type`, `title`, `status`, `detail`, and `instance`.
- Collection endpoints must use opaque cursor-based pagination (`next_cursor`, `has_more`, default `limit=50`, hard cap `limit=200`). Never expose raw integer SQL offsets in public URLs.
- Mutating endpoints should accept an `Idempotency-Key` HTTP header (UUID v4) and cache completed responses for 24 hours with a SHA-256 fingerprint of the request body.
- Set `Cache-Control: no-store` on authenticated responses and `ETag` weak validators on cacheable read models. Emit deprecation warnings via `Sunset` and `Deprecation` headers at least 90 days before removing a field.
- Use `snake_case` consistently in JSON payloads, ISO-8601 UTC timestamps (`YYYY-MM-DDTHH:MM:SSZ`), and BCP-47 language tags.

### 8.2 Relational Database & SQL Migration Policies
- All schema migrations must follow the expand-and-contract pattern: add nullable columns first, backfill in bounded batches (`<= 5,000` rows/tx), deploy readers/writers, then enforce `NOT NULL` and drop legacy columns in a subsequent release.
- Migration filenames must use UTC timestamps (`YYYYMMDDHHMMSS_<snake_case_description>.sql`) accompanied by a reversible rollback script or explicit `-- irreversible: <reason>` header.
- Every foreign key column must carry an explicit B-tree index; composite indexes must list equality predicates before range predicates.
- Avoid `SELECT *` in application queries, wrap multi-statement writes in explicit transactions with statement timeouts (`5000ms` OLTP, `30000ms` reporting), and forbid unindexed `LIKE '%term%'` scans on tables exceeding 100k rows.
- Never store PII unencrypted; tag sensitive columns with `-- classification: pii-restricted` in DDL.

### 8.3 Kubernetes Deployment, Probes & Resource Governance
- Every production workload must define `requests` and `limits` for CPU and memory (guaranteed QoS for stateful services; `cpu` limit omitted only when explicitly approved for bursty workers).
- Configure all three probes: `startupProbe` (graceful initialization), `readinessProbe` (dependency-light health check excluding downstream batch queues), and `livenessProbe` (process deadlock detection only).
- Enable `PodDisruptionBudget` with `minAvailable: 1` (or `maxUnavailable: 25%` for 4+ replicas) and topology spread constraints across availability zones.
- Handle `SIGTERM` gracefully: stop accepting new traffic, wait `preStop` delay (`5s`) for Service endpoint propagation, drain in-flight requests within `terminationGracePeriodSeconds`, and exit `0`.
- Container images must use pinned digests, non-root UID (`>= 10001`), read-only root filesystems, and dropped Linux capabilities (`ALL`).

### 8.4 Frontend Accessibility (WCAG 2.2 AA) & Design Tokens
- Interactive elements must use semantic HTML (`<button>`, `<a href>`, `<label for>`), maintain visible focus rings (`outline-offset: 2px`), and support full keyboard navigation (`Tab`, `Enter`, `Space`, `Escape`).
- Color contrast must meet at least `4.5:1` for normal text and `3:1` for large text and UI components. Never convey status using color alone; pair with icons or explicit text labels.
- Reference semantic CSS design tokens (`--color-surface-primary`, `--space-4`, `--radius-md`) rather than hardcoded hex values or pixel constants.
- Memoize expensive derived selectors, lazy-load heavy route bundles, and keep Core Web Vitals within budget (`LCP < 2.5s`, `INP < 200ms`, `CLS < 0.1`).

### 8.5 OpenTelemetry Observability & Alerting Conventions
- Instrument service entry points with W3C Trace Context propagation (`traceparent`, `tracestate`). Span names must follow `<component>.<verb>_<resource>` with low-cardinality attributes (`http.method`, `http.route`, `error.type`); never place user IDs or raw payloads in metric labels.
- Structured JSON logs must include `timestamp`, `level`, `service`, `env`, `trace_id`, `span_id`, and `event`. Redact tokens, cookies, passwords, and national IDs at the logger filter boundary.
- Define SLOs with multi-window burn-rate alerts (fast burn: 14.4x over 5m/1h pages on-call; slow burn: 3x over 6h/3d opens a ticket). Every paging alert must link to a tested runbook.

### 8.6 Git Workflow, Conventional Commits & PR Review Checklist
- Use Conventional Commits (`feat:`, `fix:`, `refactor:`, `docs:`, `test:`, `chore:`) with imperative subject lines under 72 characters and an optional body explaining motivation and trade-offs.
- Keep pull requests small (`<= 400` changed lines excluding snapshots/generated files), link an issue or ADR, and include a test plan covering both happy paths and negative/edge cases.
- Reviewers verify: backwards compatibility, error handling clarity, secret/PII hygiene, accurate documentation updates, zero dead code, and clean rollback story.

### 8.7 CI/CD Pipeline & Container Layer Caching
- Pin GitHub Actions to full 40-character commit SHAs rather than mutable tags. Use least-privilege `permissions:` blocks at the workflow and job level.
- Order Dockerfiles from least-frequently changed layers (OS packages, lockfile dependency installation) to most-frequently changed layers (application source) to maximize build cache hits.
- Run formatting, linting, static typing, unit tests, SBOM generation, and dependency vulnerability scanning as parallel required checks before merging to `main`.
