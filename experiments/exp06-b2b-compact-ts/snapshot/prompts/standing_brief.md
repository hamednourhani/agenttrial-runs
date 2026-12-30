# Standing Brief - B2B Retail System Contract

You are building a single-process, in-memory TypeScript command-line program inside the current workspace directory. The program is started once per test scenario, so each process starts with empty state; it must not read or write files.

## Protocol
- Read **one JSON request per line** from standard input and write **exactly one JSON response per line** to standard output, flushing after every line. Write nothing else to standard output (use standard error for debugging).
- Requests are JSON objects containing an `"op"` string and parameters that may include strings, integers, booleans, `null`, **nested JSON objects, and JSON arrays** (for example, `lines: [{"sku_id": "...", "quantity": 1, "unit": "CASE"}]`).
- Every response is a JSON object:
  - On success: `{"ok": true, "data": { ... }}`
  - On failure: `{"ok": false, "error": {"code": "<UPPER_SNAKE_CODE>", "message": "<reason>"}}`
- `ok` must be a JSON boolean. Counts, quantities, and monetary amounts must be written as JSON integers (`5`, never `5.0`).
- Unknown operations or malformed requests (invalid JSON, missing required keys, wrong types) must return `ok: false` without crashing. Keep processing subsequent lines until standard input ends.

## Global Invariants
1. **Strict integral values:** Wherever an integer quantity, count, or monetary amount is required, accept **only** JSON integer literals. Reject floats including exact floats (like `100.0`, `2.0`, `1.5`), booleans (`true`/`false`), strings (`"2"`), and `null`. In Node.js 24, plain `JSON.parse` coerces `100.0` to `100`; inspect raw JSON number text (for example via `JSON.parse(line, reviver)` using Node 24's `context.source` parameter) to reject float literals like `100.0`.
2. **In-memory isolation:** Do not rely on external databases, files, network services, or environment variables. Each process starts completely empty.
3. **Standard library only:** Do not add npm packages.

## Project Layout
- TypeScript run directly by Node.js 24 or newer, standard library only (no npm packages, no network, no build step, no `package.json` needed).
- Node strips types, so use only erasable TypeScript: type annotations, `type`, `interface` and generics are fine; do NOT use `enum`, `namespace` or constructor parameter properties. Imports of your own files must include the `.ts` extension.
- The entry point is `src/main.ts`. The program is started as `node src/main.ts` from the project root, and reads lines from standard input (for example with `node:readline`).

## Scope & Working Rules
- Implement only the requested task.
- Only read and write files inside your current workspace directory.
- Your work is verified strictly through black-box acceptance scenarios speaking JSON lines on stdin/stdout.
