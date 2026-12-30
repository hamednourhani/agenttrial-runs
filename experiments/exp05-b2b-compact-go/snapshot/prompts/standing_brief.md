# Standing Brief - B2B Retail System Contract

You are building a single-process, in-memory Go command-line program inside the current workspace directory. The program is started once per test scenario, so each process starts with empty state; it must not read or write files.

## Protocol
- Read **one JSON request per line** from standard input and write **exactly one JSON response per line** to standard output, flushing after every line. Write nothing else to standard output (use standard error for debugging).
- Requests are JSON objects containing an `"op"` string and parameters that may include strings, integers, booleans, `null`, **nested JSON objects, and JSON arrays** (for example, `lines: [{"sku_id": "...", "quantity": 1, "unit": "CASE"}]`).
- Every response is a JSON object:
  - On success: `{"ok": true, "data": { ... }}`
  - On failure: `{"ok": false, "error": {"code": "<UPPER_SNAKE_CODE>", "message": "<reason>"}}`
- `ok` must be a JSON boolean. Counts, quantities, and monetary amounts must be written as JSON integers (`5`, never `5.0`).
- Unknown operations or malformed requests (invalid JSON, missing required keys, wrong types) must return `ok: false` without crashing. Keep processing subsequent lines until standard input ends.

## Global Invariants
1. **Strict integral values:** Wherever an integer quantity, count, or monetary amount is required, accept **only** JSON integer literals. Reject floats including exact floats (like `100.0`, `2.0`, `1.5`), booleans (`true`/`false`), strings (`"2"`), and `null`. In Go, use `encoding/json` with `Decoder.UseNumber()` (or raw token checks) so float literals like `100.0` are rejected as non-integers.
2. **In-memory isolation:** Do not rely on external databases, files, network services, or environment variables. Each process starts completely empty.
3. **Standard library only:** Do not add third-party modules.

## Project Layout
- Go 1.22 or newer, standard library only (no network, no third-party modules).
- `go.mod` at the project root containing `module app` and `go 1.22`.
- The `main` package lives in the project root (`main.go`, plus more files in `package main` if you want). The build command is `go build -o "$OUT/app" .`.

## Scope & Working Rules
- Implement only the requested task.
- Only read and write files inside your current workspace directory.
- Your work is verified strictly through black-box acceptance scenarios speaking JSON lines on stdin/stdout.
