# Task 03 — Inter-DC Stock Transfers; Priority Fair-Share Allocation

This task has 2 parts. Implement all of them.

## Part 1: Inter-DC Stock Transfers

Implement stock rebalancing transfers between two distinct regional DCs using an explicit `IN_TRANSIT_INTER_DC` bucket.

### Bucket Naming
- Inter-DC transit bucket: `"IN_TRANSIT_INTER_DC"`

### Required Operations

#### 1. `initiate_dc_transfer`
- Request: `{"op": "initiate_dc_transfer", "transfer_id": str, "from_dc_id": str, "to_dc_id": str, "sku_id": str, "quantity": int, "unit": str}`
- Business rules:
  - `transfer_id` must be a non-empty unique string; `from_dc_id` and `to_dc_id` must be registered and distinct; `sku_id` registered; `quantity` strict `int > 0`; `unit` valid.
  - Neither `(from_dc_id, sku_id)` nor `(to_dc_id, sku_id)` may be frozen; `DC:<from_dc_id>:AVAILABLE` must cover `quantity_each`.
  - On success: move `quantity_each` from `f"DC:{from_dc_id}:AVAILABLE"` to `"IN_TRANSIT_INTER_DC"` and store the transfer with `status="IN_TRANSIT"`.
- Success `data`: `{"transfer_id": str, "from_dc_id": str, "to_dc_id": str, "sku_id": str, "quantity_each": int, "status": "IN_TRANSIT"}`

#### 2. `complete_dc_transfer`
- Request: `{"op": "complete_dc_transfer", "transfer_id": str}`
- Business rules:
  - `transfer_id` must exist with `status == "IN_TRANSIT"` (reject duplicate completion); `(to_dc_id, sku_id)` must not be frozen.
  - On success: move `quantity_each` from `"IN_TRANSIT_INTER_DC"` to `f"DC:{to_dc_id}:AVAILABLE"` and set `status="COMPLETED"`.
- Success `data`: updated transfer dictionary (`status="COMPLETED"`).

#### 3. `get_transfer`
- Request: `{"op": "get_transfer", "transfer_id": str}`
- Business rules: `transfer_id` must exist.
- Success `data`: stored transfer dictionary.

## Part 2: Priority Fair-Share Allocation

Implement deterministic tier-based fair-share rationing when multiple stores compete for limited stock of a SKU at a DC.

### Tier Weights
- `"FLAGSHIP"`: `3`
- `"STANDARD"`: `2`
- `"OUTLET"`: `1`

### Required Operations

#### 1. `allocate_fair_share`
- Request: `{"op": "allocate_fair_share", "allocation_id": str, "dc_id": str, "sku_id": str, "requests": [{"store_id": str, "quantity": int, "unit": str}, ...]}`
- Business rules:
  - `allocation_id` must be a non-empty unique string; `dc_id` and `sku_id` must be registered; `(dc_id, sku_id)` must not be frozen.
  - `requests` must be a non-empty list with unique registered `store_id`s, strict `int` `quantity > 0`, and valid `unit`.
  - **Allocation contract (integral `Each` only):**
    - When total requested `<=` available `DC:<dc_id>:AVAILABLE`, grant every store its full request.
    - When scarce, allocate iteratively in whole `Each` proportional to tier weights across currently unsatisfied stores (taking the integer floor `(remaining_pool * weight) // active_weight_sum`, capped at each store's remaining need) until no unsatisfied store receives a whole weighted unit.
    - Distribute any leftover single `Each` one at a time to unsatisfied stores ordered by `(-tier_weight, store_id)` until the pool is exhausted or all requests are filled.
  - On success: for each store with `allocated_each > 0` (in input order), move `allocated_each` from `f"DC:{dc_id}:AVAILABLE"` to `f"DC:{dc_id}:RESERVED"`.
- Success `data`: `{"allocation_id": str, "dc_id": str, "sku_id": str, "total_allocated_each": int, "allocations": [{"store_id": str, "tier": str, "requested_each": int, "allocated_each": int}, ...]}` (preserving input order).
