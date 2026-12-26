# Standing Brief

Implement a Python package named `app` that exposes `create_system()` returning a fresh object with a `handle(request: dict) -> dict` method.

## Response Envelope

Every call to `handle(request)` returns a dict:

- On success: `{"ok": True, "data": <dict>}`
- On failure: `{"ok": False, "error": {"code": "<UPPER_SNAKE_CODE>", "message": "<text>"}}`

`ok` must be a strict `bool`. Do not store state in module globals; each `create_system()` instance must be isolated. Any unknown `op` fails with error code `UNKNOWN_OP`.
