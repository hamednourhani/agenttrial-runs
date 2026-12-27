# Task 02 — Ledger Reconciliation & Drift Handling; Multi-DC Affinity Routing; Order Splitting & Backorders

This task has 3 parts. Implement all of them.

## Part 1: Ledger Reconciliation & Drift Handling

Implement balance drift simulation, reconciliation detection with automatic SKU-location freeze, and projection rebuild from the append-only ledger.

### Required Operations

#### 1. `inject_balance_drift`
- Request: `{"op": "inject_balance_drift", "bucket": str, "sku_id": str, "delta_each": int}`
- Business rules:
  - `bucket` must be a non-empty string; `sku_id` must be registered.
  - `delta_each` must be a non-zero strict `int` (`type(v) is int`, positive or negative).
  - Adjusts only the materialized balance for `(bucket, sku_id)` by `delta_each` without appending any ledger movement.
- Success `data`: `{"bucket": str, "sku_id": str, "materialized_each": int}`

#### 2. `reconcile_sku`
- Request: `{"op": "reconcile_sku", "dc_id": str, "sku_id": str}`
- Business rules:
  - `dc_id` and `sku_id` must be registered.
  - Compares replayed ledger totals against materialized balances for `f"DC:{dc_id}:AVAILABLE"` and `f"DC:{dc_id}:RESERVED"`.
  - If either diverges, `(dc_id, sku_id)` becomes frozen; while frozen, `submit_po` requests touching `(dc_id, sku_id)` are rejected atomically with no ledger or credit effect.
- Success `data`: `{"dc_id": str, "sku_id": str, "drift_detected": bool, "frozen": bool, "available_materialized": int, "available_replayed": int, "reserved_materialized": int, "reserved_replayed": int}`

#### 3. `rebuild_projection`
- Request: `{"op": "rebuild_projection", "dc_id": str, "sku_id": str}`
- Business rules:
  - `dc_id` and `sku_id` must be registered.
  - Restores materialized balances for `f"DC:{dc_id}:AVAILABLE"` and `f"DC:{dc_id}:RESERVED"` from the append-only ledger and lifts any freeze on `(dc_id, sku_id)`.
- Success `data`: `{"dc_id": str, "sku_id": str, "frozen": False, "available_each": int, "reserved_each": int}`

## Part 2: Multi-DC Affinity Routing

Add store-to-DC affinity priority lists so `submit_po` can automatically select the first eligible non-frozen DC when `dc_id` is omitted.

### Required Operations

#### 1. `set_store_dc_affinity`
- Request: `{"op": "set_store_dc_affinity", "store_id": str, "dc_priority": [str, ...]}`
- Business rules:
  - `store_id` must be registered.
  - `dc_priority` must be a non-empty list of unique, registered `dc_id` strings.
  - Replaces any prior priority list for that store.
- Success `data`: `{"store_id": str, "dc_priority": [str, ...]}`

#### 2. Update `submit_po`
- Business rules:
  - `dc_id` is now optional. When provided, existing single-DC rules apply unchanged.
  - When `dc_id` is omitted or `None`, the store must have an affinity list configured. Select the first DC in `dc_priority` order where no PO SKU is frozen and every aggregated SKU can be fulfilled in full from `DC:<dc_id>:AVAILABLE`.
  - If no eligible DC exists, reject atomically with zero ledger or credit effects. On success, reserve all lines at the chosen DC and return its `dc_id`.

## Part 3: Order Splitting & Backorders

Extend `submit_po` with an optional `allow_split: bool` flag (default `False`) so partially available orders split deterministically into an immediate reservation child PO and a backorder child PO.

### Updates to `submit_po`
- Optional request field: `"allow_split": bool` (must be strict `bool` if provided; default `False`).
- Business rules:
  - When `allow_split` is `False` or omitted, existing all-or-nothing behavior applies unchanged.
  - When `allow_split` is `True`:
    - If `dc_id` is omitted or `None`, choose the non-frozen DC in `dc_priority` that can immediately fulfill the largest total `Each` across the aggregated PO lines (tie-breaking by `dc_priority` order); reject if no eligible non-frozen DC exists.
    - Reject atomically if any PO SKU is frozen at the chosen DC or if `credit_used + sum(requested_each) * unit_price > credit_limit` (full-order credit check).
    - Per aggregated SKU (first-seen order), immediately reservable stock is `min(max(0, available_each), requested_each)` and the shortfall is backordered.
    - **Full availability (no backorder):** single PO with `status="RESERVED"`, reserving all stock and charging `full_cost`.
    - **Partial availability (both immediate and backordered > 0):** create child `f"{po_id}-A"` (`status="RESERVED"`, immediate SKUs, reserves stock, charges immediate cost) and child `f"{po_id}-B"` (`status="BACKORDERED"`, backordered SKUs, `total_cost = backorder_each * unit_price`, zero ledger movement and zero credit charged); store root `po_id` with `status="SPLIT"`, `children=[f"{po_id}-A", f"{po_id}-B"]`, `total_cost = immediate_cost`, and the original aggregated `lines`.
    - **Zero availability (all backordered):** single PO with `status="BACKORDERED"`, `total_cost=0`, original aggregated `lines`, zero ledger movement and zero credit charged.
  - Root and child POs must all be retrievable via `get_po`, and `ingest_wms_dispatch` must work on `RESERVED` child POs.
