# Lightweight Structure Recommendations

- Organize code into cohesive domain modules (grouping related responsibilities by feature area) rather than growing a single monolithic file.
- Keep a thin entry point / routing layer that delegates to domain modules.
- Isolate cross-cutting concerns (such as validation, shared rules, and error handling) behind clean boundaries so future requirements can evolve them without rewriting unrelated features.
- Add or split modules naturally as new feature areas arrive; avoid unnecessary boilerplate or rewriting working code unless needed.
