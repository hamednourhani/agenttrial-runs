# Task 16 — Deterministic Seeded Batch Execution; Pluggable Allocation Policies & Unified `place_order`

This task has 2 parts. Implement all of them.

## Part 1: Deterministic Seeded Batch Execution

### Business Rules
- Add `submit_batch` to apply a list of requests in a **deterministic seed-permuted order** inside a single call.
- **Validation (atomic — reject before executing any inner request):**
  - `batch_id`: non-empty string, must not have been submitted before (`CONFLICT`).
  - `requests`: non-empty `list` of plain `dict` items (`VALIDATION`).
  - `seed`: strict `int` (`type(seed) is int`, reject `bool`/`float`/`str`/`None`; `VALIDATION`).
  - Nested `submit_batch` inside `requests` is forbidden (`VALIDATION`).
- **Deterministic permutation algorithm (Fisher-Yates with 31-bit LCG):**
  ```python
  order = list(range(len(requests)))
  state = seed & 0x7FFFFFFF
  for i in range(len(order) - 1, 0, -1):
      state = (state * 1103515245 + 12345) & 0x7FFFFFFF
      j = state % (i + 1)
      order[i], order[j] = order[j], order[i]
  ```
- Execute requests sequentially in `order` using normal `handle(req)` semantics (including actor checks, atomicity per inner request, credit, stock, and outbox). A failing inner request does **not** roll back earlier successful requests in the batch; its `{"ok": false, ...}` response is recorded in `results`.
- **Actor permissions:** `submit_batch` requires `ADMIN` or `SYSTEM` (or omitted actor). Inner requests retain their own actor checks.
- **Canonical error codes:** follow Task 15 canonical codes (`VALIDATION`, `CONFLICT`, `FORBIDDEN`).

### New Operation

#### `submit_batch`
- **Request:** `{"op": "submit_batch", "batch_id": "<str>", "requests": [<dict>, ...], "seed": <int>}`
- **Success data:**
  - `batch_id`: `<str>`
  - `seed`: `<int>`
  - `total`: `len(requests)`
  - `succeeded`: count of inner responses with `ok == True`
  - `failed`: count of inner responses with `ok == False`
  - `execution_order`: list of original 0-based indices in the order executed
  - `results`: list of `{"index": <int>, "ok": <bool>, "response": <dict>}` in execution order

## Part 2: Pluggable Allocation Policies & Unified `place_order`

### Business Rules

#### 1. Allocation Policies (`ALL_OR_NOTHING`, `SPLIT_ALLOWED`, `FEFO_STRICT`)
- Add `set_allocation_policy` and `get_allocation_policy` for scope `"GLOBAL"` or `"DC:<dc_id>"` (validate `<dc_id>` exists; return `NOT_FOUND` if missing).
- Valid policy values: `"ALL_OR_NOTHING"`, `"SPLIT_ALLOWED"`, `"FEFO_STRICT"`. Default global policy is `"ALL_OR_NOTHING"`.
- A DC-level policy overrides `"GLOBAL"`; otherwise `get_allocation_policy("DC:<dc_id>")` resolves to the global policy.

#### 2. Unified `place_order`
- Single entry point accepting optional `policy` override (otherwise resolves `DC:<dc_id>` → `GLOBAL`).
- Dispatches using the resolved policy:
  - `"ALL_OR_NOTHING"`: behaves identically to `submit_po` with `allow_split=False`.
  - `"SPLIT_ALLOWED"`: behaves identically to `submit_po` with `allow_split=True`.
  - `"FEFO_STRICT"`: behaves identically to `reserve_fefo_po` (requires single-line `lines` or direct `sku_id`/`quantity`/`unit`, plus `as_of_date` or active clock).
- Returns the underlying response data plus `"policy_applied": "<POLICY>"`.
- Legacy ops (`submit_po`, `reserve_fefo_po`, `allocate_fair_share`) keep their existing behavior unchanged under default settings.

#### 3. Fair-Share Consumption Weighting
- `allocate_fair_share` accepts an optional `policy`:
  - `"TIER_WEIGHTED"` (default): existing tier-weighted behavior (`FLAGSHIP=3`, `STANDARD=2`, `OUTLET=1`).
  - `"PROPORTIONAL_TO_CONSUMPTION"`: uses each store's trailing-7-day consumption (`[as_of_date - 6, as_of_date]`, using `as_of_date` or active clock) with weight `max(1, trailing_7d_consumed_each)`. Allocates using the same floor + largest-remainder algorithm in `order_multiple` units, breaking final remainder ties by `(-weight, store_id)`.

#### 4. Actor Permissions & Error Codes
- `set_allocation_policy`: `ADMIN`, `SYSTEM` (or omitted).
- `get_allocation_policy`: any valid actor (or omitted).
- `place_order`: `STORE` (own `store_id`), `ADMIN`, `SYSTEM` (or omitted).
- Follow Task 15 canonical error codes (`VALIDATION`, `NOT_FOUND`, `FORBIDDEN`, etc.).

### New Operations

#### `set_allocation_policy`
- **Request:** `{"op": "set_allocation_policy", "scope": "GLOBAL"|"DC:<dc_id>", "policy": "ALL_OR_NOTHING"|"SPLIT_ALLOWED"|"FEFO_STRICT"}`
- **Success data:** `{"scope", "policy"}`

#### `get_allocation_policy`
- **Request:** `{"op": "get_allocation_policy", "scope": "GLOBAL"|"DC:<dc_id>"}`
- **Success data:** `{"scope", "policy"}`

#### `place_order`
- **Request:** `{"op": "place_order", "po_id": "<str>", "store_id": "<str>", "dc_id"?: "<str>", "unit_price": <int>, "lines": [...], "policy"?: "<POLICY>", "as_of_date"?: "YYYY-MM-DD", "allow_cross_region"?: <bool>, "ttl_days"?: <int>}`
- **Success data:** underlying `submit_po` / `reserve_fefo_po` data plus `"policy_applied": "<POLICY>"`
