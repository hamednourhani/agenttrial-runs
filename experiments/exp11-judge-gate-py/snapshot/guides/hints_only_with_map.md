# Lightweight Structure Recommendations

- Always read `ARCHITECTURE.md` first (when present) to locate the owning modules before scanning files.
- Organize code into cohesive domain modules (grouping related responsibilities by feature area) rather than growing a single monolithic file.
- Keep a thin entry point / routing layer that delegates to domain modules.
- Isolate cross-cutting concerns (such as validation, shared rules, and error handling) behind clean boundaries so future requirements can evolve them without rewriting unrelated features.
- Add or split modules naturally as new feature areas arrive; avoid unnecessary boilerplate or rewriting working code unless needed.

## Living `ARCHITECTURE.md`

Maintain a concise `ARCHITECTURE.md` at the workspace root as a quick navigation map:

- **Module Map:** `path` -> one-line responsibility
- **Operation Index:** `op` -> owning module/function
- **Core Invariants & Key Decisions:** brief bullets on shared rules and structural choices

Keep each entry brief (one line per module and one line per operation) and update `ARCHITECTURE.md` whenever modules, operations, or shared invariants change.
