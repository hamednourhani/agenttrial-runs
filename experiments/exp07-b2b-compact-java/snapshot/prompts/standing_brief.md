# Standing Brief - B2B Retail System Contract

You are building a single-process, in-memory Java command-line program inside the current workspace directory. The program is started once per test scenario, so each process starts with empty state; it must not read or write files.

## Protocol
- Read **one JSON request per line** from standard input and write **exactly one JSON response per line** to standard output, flushing after every line. Write nothing else to standard output (use standard error for debugging).
- Requests are JSON objects containing an `"op"` string and parameters that may include strings, integers, booleans, `null`, **nested JSON objects, and JSON arrays** (for example, `lines: [{"sku_id": "...", "quantity": 1, "unit": "CASE"}]`).
- Every response is a JSON object:
  - On success: `{"ok": true, "data": { ... }}`
  - On failure: `{"ok": false, "error": {"code": "<UPPER_SNAKE_CODE>", "message": "<reason>"}}`
- `ok` must be a JSON boolean. Counts, quantities, and monetary amounts must be written as JSON integers (`5`, never `5.0`).
- Unknown operations or malformed requests (invalid JSON, missing required keys, wrong types) must return `ok: false` without crashing. Keep processing subsequent lines until standard input ends.

## Global Invariants
1. **Strict integral values:** Wherever an integer quantity, count, or monetary amount is required, accept **only** JSON integer literals. Reject floats including exact floats (like `100.0`, `2.0`, `1.5`), booleans (`true`/`false`), strings (`"2"`), and `null`. Because the JDK has no JSON library, write a self-contained JSON parser and serializer supporting nested objects, arrays, strings, numbers (checking raw numeric text to reject decimals or exponents like `100.0` or `1e2`), booleans, and `null`.
2. **In-memory isolation:** Do not rely on external databases, files, network services, or environment variables. Each process starts completely empty.
3. **Standard library only:** Do not add third-party dependencies.

## Project Layout
- Java 21 and Gradle 8, standard library only (no dependencies, no network).
- `build.gradle` at the project root with `plugins { id 'java' }` and nothing else is enough. Sources live under `src/main/java/` (default package). The entry point is a class named `Main` with `public static void main(String[] args)` in `src/main/java/Main.java`.
- It is built with `gradle --offline --no-daemon -q classes` and started as `java -cp build/classes/java/main Main` from the project root.

## Scope & Working Rules
- Implement only the requested task.
- Only read and write files inside your current workspace directory.
- Your work is verified strictly through black-box acceptance scenarios speaking JSON lines on stdin/stdout.
