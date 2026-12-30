# Task 08 — PO Cancellation, Amendment & Allocation Release; Business Clock & Reservation TTL

This task has 2 parts. Implement all of them.

## Part 1: PO Cancellation, Amendment & Allocation Release

Add pre-dispatch cancellation, decrease-only PO amendments, and fair-share allocation release with full stock, lot, and credit restoration.

### Required Operations & Updates

#### 1. `cancel_po`
- Request: `{"op": "cancel_po", "po_id": str, "reason": str}`
- Business rules:
  - `po_id` and `reason` must be non-empty strings; `po_id` must exist.
  - Allowed statuses: `"RESERVED"`, `"STAGED"`, `"BACKORDERED"`, `"SPLIT"`, `"PARTIALLY_CANCELLED"`. Reject `"DISPATCHED"`, `"CANCELLED"`, `"EXPIRED"`, `"DELIVERED"`, `"DELIVERED_WITH_DISCREPANCY"`, and `"RECEIPT_PENDING_DISPATCH"` (zero ledger/credit/state change).
  - Release semantics:
    - **`RESERVED`:** move each line from `"DC:<dc_id>:RESERVED"` to `"DC:<dc_id>:AVAILABLE"`, restore any lot allocations (`reserved_each -> available_each`), refund `po.total_cost` from store `credit_used` (floored at `0`), and set `status="CANCELLED"`.
    - **`STAGED`:** move each line from `"DC:<dc_id>:OUTBOUND_STAGING"` to `"DC:<dc_id>:AVAILABLE"`, refund `po.total_cost` from store `credit_used` (floored at `0`), and set `status="CANCELLED"`.
    - **`BACKORDERED`:** no stock movement or credit refund; set `status="CANCELLED"`.
    - **`SPLIT` / `PARTIALLY_CANCELLED` root:** cascade-cancel all non-cancelled child POs atomically (reject the entire cancel if any child cannot be cancelled, e.g., already `"DISPATCHED"`), set root `status="CANCELLED"`, and return total released stock and refunded credit across cancelled children.
  - When cancelling a child PO of a `"SPLIT"` or `"PARTIALLY_CANCELLED"` root: set the root status to `"CANCELLED"` if all its children are now `"CANCELLED"`, otherwise `"PARTIALLY_CANCELLED"`.
  - Reject duplicate cancellation with zero side effects.
- Success `data`: `{"po_id": str, "status": "CANCELLED", "released_each": int, "refunded_credit": int}`

#### 2. `amend_po`
- Request: `{"op": "amend_po", "po_id": str, "lines": [{"sku_id": str, "quantity": int, "unit": str}, ...]}`
- Business rules:
  - Decrease-only amendment allowed on a `"RESERVED"` non-FEFO leaf PO (reject split roots, FEFO lot-allocated POs, and any other status).
  - `lines` must be a non-empty list with valid registered SKUs, strict `int` `quantity > 0`, and valid `unit` (optional `supplier_id` allowed per line). Aggregate per SKU across lines.
  - Reject atomically if any new SKU is introduced, if any existing SKU increases quantity, if any resulting SKU quantity violates `order_multiple_each`, if total amended quantity is zero, or if the amendment makes zero net reduction. (Omitting a SKU entirely reduces it to `0`, releasing all reserved stock for that SKU, as long as at least one SKU remains with `quantity_each > 0`.)
  - On success: move each decreased SKU's delta from `"DC:<dc_id>:RESERVED"` to `"DC:<dc_id>:AVAILABLE"`, refund `delta_each * po.unit_price` from store `credit_used`, and update PO `lines` (in existing SKU order, dropping zero-quantity SKUs) and `total_cost`.
- Success `data`: `{"po_id": str, "status": "RESERVED", "released_each": int, "refunded_credit": int, "total_cost": int, "lines": [{"sku_id": str, "quantity_each": int}, ...]}`

#### 3. `release_allocation`
- Request: `{"op": "release_allocation", "allocation_id": str}`
- Business rules:
  - `allocation_id` must reference an existing active `allocate_fair_share` allocation (reject unknown or already released/expired allocations).
  - Moves each store's `allocated_each > 0` from `"DC:<dc_id>:RESERVED"` to `"DC:<dc_id>:AVAILABLE"` and marks the allocation `"RELEASED"`.
- Success `data`: `{"allocation_id": str, "dc_id": str, "sku_id": str, "released_each": int, "status": "RELEASED"}`

#### 4. Dispatch Interaction
- `ingest_wms_dispatch` rejects any new event targeting a `"CANCELLED"` PO.
- Replaying a previously succeeded dispatch `event_id` or `idempotency_key` continues to return the cached original success response with zero additional ledger effects.

## Part 2: Business Clock & Reservation TTL

Introduce a deterministic, monotonic business clock and optional reservation time-to-live (`ttl_days`) so un-dispatched reservations and fair-share allocations expire automatically when the clock advances.

### Required Operations & Updates

#### 1. Clock Operations
- **`set_clock`**
  - Request: `{"op": "set_clock", "now": "YYYY-MM-DD"}`
  - Business rules: `now` must be a strict 10-character ISO date. Sets the initial clock or moves it forward (reject backwards movement relative to current clock). Does not trigger expiry (use `advance_clock` to expire reservations).
  - Success `data`: `{"now": str}`
- **`get_clock`**
  - Request: `{"op": "get_clock"}`
  - Success `data`: `{"now": str | null}`
- **`advance_clock`**
  - Request: `{"op": "advance_clock", "to": "YYYY-MM-DD"}`
  - Business rules:
    - Requires the clock to already be set; `to` must be a strict ISO date with `to >= current_clock`.
    - Updates the clock to `to` and auto-expires every active reservation (PO with `status == "RESERVED"`) and active fair-share allocation with `expires_at <= to`.
    - Expiries execute in deterministic order `(expires_at, id)` using full release semantics: move reserved stock from `"DC:<dc_id>:RESERVED"` to `"DC:<dc_id>:AVAILABLE"`, restore any FEFO lot allocations (`reserved_each -> available_each`), refund PO `total_cost` from store `credit_used` (floored at `0`), and mark PO status `"EXPIRED"` (allocation status `"EXPIRED"`).
    - If an expired PO is a child of a `"SPLIT"` / `"PARTIALLY_CANCELLED"` root: set root status to `"EXPIRED"` if all children are `"EXPIRED"`, `"CANCELLED"` if all children are `"CANCELLED"`, else `"PARTIALLY_CANCELLED"`.
  - Success `data`: `{"now": str, "expired_ids": [str, ...], "released_each": int, "refunded_credit": int}`

#### 2. Optional `ttl_days` on Reservation Operations
- **`submit_po`**, **`reserve_fefo_po`**, and **`allocate_fair_share`** accept optional `"ttl_days": int`.
- Business rules:
  - When omitted or `null`: reservation never expires.
  - When provided: must be a strict `int >= 1`, and the business clock must be set. Sets `expires_at` to `current_clock` plus `ttl_days` calendar days in ISO `YYYY-MM-DD` format.
  - For `submit_po` with `allow_split=true` producing child `-A` (`RESERVED`) and `-B` (`BACKORDERED`), `ttl_days` applies to the `RESERVED` child `-A`.
- Dispatching an `"EXPIRED"` PO via `ingest_wms_dispatch` is rejected for new events (cached replay rules remain unchanged).

#### 3. Optional `as_of_date` Defaulting
- **`reserve_fefo_po`**, **`quarantine_expired_lots`**, and **`get_cross_dock_atp`**: `"as_of_date"` is now optional. When omitted or `null`, default to the current business clock date; reject if both `as_of_date` and business clock are unset. Explicit `as_of_date` always overrides the clock.
- **`get_atp`**: when `"as_of_date"` is omitted or `null` and the business clock is set, default to the current business clock date; when the clock is unset, preserve legacy behavior (no expiry filter).
