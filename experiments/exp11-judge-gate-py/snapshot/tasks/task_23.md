# Task 23 — Full State Checkpoint & Restore; State Digest & Order-Permutation Convergence

This task has 2 parts. Implement all of them.

## Part 1: Full State Checkpoint & Restore

### Business Rules

#### 1. Create Checkpoint (`create_checkpoint`)
- `create_checkpoint(checkpoint_id)` captures an isolated deep snapshot of **all** observable system state, including:
  - Entities (suppliers, DCs, stores, store regions, store currencies, SKUs, vendor packs, order rules, MOQs, affinities)
  - Inventory & ledger (movements, movement metadata, materialized balances, frozen SKUs, lots, store lot on-hand, bins & bin balances, cycle counts)
  - Orders & fulfillment (POs, PO order/meta/shipments, allocations, SPOs, GRNs, RMAs, discrepancy receipts, inter-DC transfers, region transfers, batches, allocation policies, discontinued SKUs, substitutions)
  - Financials & replay (credit usage, supplier credit limits, FX rates, price lists, WMS/receipt idempotency caches, outbox events, acked sequence)
  - Time, planning & VMI (business clock, VMI configs, consumption history, replenishment policies, supplier lead times, internal sequence counters)
- Reject empty/non-string `checkpoint_id` with `VALIDATION`; duplicate `checkpoint_id` with `CONFLICT`.
- Returns `{"checkpoint_id", "movement_count", "outbox_last_seq"}`.

#### 2. Restore Checkpoint (`restore_checkpoint`)
- `restore_checkpoint(checkpoint_id)` replaces the live system state with a **fresh deep copy** of the saved checkpoint.
- Saved checkpoints must remain intact after restore (so the same checkpoint can be restored multiple times and produce identical replays).
- No state may leak across restore (no module-level mutable caches or uncopied nested dicts/lists).
- Reject empty/non-string `checkpoint_id` with `VALIDATION`; missing `checkpoint_id` with `NOT_FOUND`.
- Returns `{"checkpoint_id", "movement_count", "outbox_last_seq"}`.

#### 3. Actor Permissions & Error Codes
- `create_checkpoint`, `restore_checkpoint`: `ADMIN`, `SYSTEM` (or omitted).
- Follow canonical error codes.

### New Operations

#### `create_checkpoint`
- **Request:** `{"op": "create_checkpoint", "checkpoint_id": "<str>"}`
- **Success data:** `{"checkpoint_id", "movement_count", "outbox_last_seq"}`

#### `restore_checkpoint`
- **Request:** `{"op": "restore_checkpoint", "checkpoint_id": "<str>"}`
- **Success data:** `{"checkpoint_id", "movement_count", "outbox_last_seq"}`

## Part 2: State Digest & Order-Permutation Convergence

### Business Rules

#### 1. Canonical State Digest (`get_state_digest`)
- Returns a deterministic summary snapshot of the system's observable financial, inventory, and lifecycle state so callers can verify convergence across checkpoints, replays, and permuted event execution orders:
  - `balances`: dict mapping `"<bucket>|<sku_id>"` → non-zero `quantity_each` for all **internal** buckets (buckets starting with `"DC:"`, `"IN_TRANSIT"`, or `"STORE:"`), sorted by key. Omit entries whose balance is `0`.
  - `credit_used`: dict mapping `"<store_id>|<supplier_id>"` → non-zero `amount` (in base currency `"USD"`), sorted by key. Omit entries whose value is `0`.
  - `po_statuses`: dict mapping `po_id` → `status` for all stored POs, sorted by key.
  - `outbox_count`: total number of emitted outbox events.
  - `movement_count`: total number of ledger movements.

#### 2. Actor Permissions & Error Codes
- `get_state_digest` is read-only (allowed for any valid actor or omitted).
- Follow canonical error codes.

### New Operation

#### `get_state_digest`
- **Request:** `{"op": "get_state_digest"}`
- **Success data:** `{"balances": {"<bucket>|<sku_id>": <int>}, "credit_used": {"<store_id>|<supplier_id>": <int>}, "po_statuses": {"<po_id>": "<str>"}, "outbox_count": <int>, "movement_count": <int>}`
