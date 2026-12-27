# Task 04 — Batch & FEFO Lot Management; Cross-Echelon Available-to-Promise (ATP) Query

This task has 2 parts. Implement all of them.

## Part 1: Batch & FEFO Lot Management

Add lot-level expiry tracking and First-Expired-First-Out (FEFO) reservation for DC inventory. Earlier non-lot operations must continue to work unchanged.

### Bucket & Date Rules
- Expired stock bucket: `"LOSS:EXPIRED"`
- Dates must be strict 10-character ISO calendar dates in `"YYYY-MM-DD"` format (reject malformed or impossible dates such as `"2026-02-30"`).
- A lot is **expired** on `as_of_date` iff `expiry_date <= as_of_date`. A lot is **eligible** for reservation iff `expiry_date > as_of_date`.

### Required Operations

#### 1. `receive_lot`
- Request: `{"op": "receive_lot", "lot_id": str, "dc_id": str, "sku_id": str, "quantity": int, "unit": str, "expiry_date": str}`
- Business rules:
  - `lot_id` must be a non-empty unique string.
  - `dc_id` and `sku_id` must be registered, and `(dc_id, sku_id)` must not be frozen.
  - `quantity` must be a strict `int > 0`, `unit` must be valid (`"EACH"`, `"CASE"`, `"PALLET"`), and `expiry_date` must be a valid ISO date.
  - Records a ledger movement from `"EXTERNAL_VENDOR"` to `f"DC:{dc_id}:AVAILABLE"` for the converted `quantity_each`.
- Success `data`: `{"lot_id": str, "dc_id": str, "sku_id": str, "expiry_date": str, "available_each": int, "reserved_each": 0, "expired_each": 0}`

#### 2. `reserve_fefo_po`
- Request: `{"op": "reserve_fefo_po", "po_id": str, "store_id": str, "dc_id": str, "sku_id": str, "quantity": int, "unit": str, "unit_price": int, "as_of_date": str}`
- Business rules:
  - `po_id` must be a non-empty unique string; `store_id`, `dc_id`, and `sku_id` must be registered; `(dc_id, sku_id)` must not be frozen.
  - `quantity` must be a strict `int > 0`, `unit` valid, `unit_price` strict `int >= 0`, and `as_of_date` a valid ISO date.
  - Credit invariant: `credit_used + quantity_each * unit_price <= credit_limit`.
  - Lot invariant: fulfill exclusively from eligible (non-expired, `expiry_date > as_of_date`) lots at `(dc_id, sku_id)` with `available_each > 0`, consuming earliest `expiry_date` first (tie-break by `lot_id` ascending). Never reserve expired or untracked stock.
  - Atomicity: if eligible lot stock or credit is insufficient, reject with zero ledger, lot, credit, or PO changes.
  - On success:
    - Deduct allocated units from each consumed lot's `available_each` and add them to its `reserved_each`.
    - Append one ledger movement per consumed lot from `f"DC:{dc_id}:AVAILABLE"` to `f"DC:{dc_id}:RESERVED"` for that lot's allocated `quantity_each`.
    - Increase store `credit_used` by `total_cost = quantity_each * unit_price`.
    - Store the PO with `status="RESERVED"` and `lines=[{"sku_id": sku_id, "quantity_each": quantity_each}]` so `get_po` and `ingest_wms_dispatch` work on it.
- Success `data`: `{"po_id": str, "store_id": str, "dc_id": str, "sku_id": str, "status": "RESERVED", "total_cost": int, "quantity_each": int, "lot_allocations": [{"lot_id": str, "expiry_date": str, "quantity_each": int}, ...]}`

#### 3. `quarantine_expired_lots`
- Request: `{"op": "quarantine_expired_lots", "dc_id": str, "sku_id": str, "as_of_date": str}`
- Business rules:
  - `dc_id` and `sku_id` must be registered and `as_of_date` must be a valid ISO date.
  - Every expired lot (`expiry_date <= as_of_date`) at `(dc_id, sku_id)` with `available_each > 0` has all remaining `available_each` moved to `"LOSS:EXPIRED"` (one ledger movement per quarantined lot from `f"DC:{dc_id}:AVAILABLE"` to `"LOSS:EXPIRED"`), setting its `available_each` to `0` and increasing its `expired_each` by the moved quantity.
  - Lots already at `available_each == 0` are omitted from the returned `lots` list.
- Success `data`: `{"dc_id": str, "sku_id": str, "as_of_date": str, "quarantined_each": int, "lots": [{"lot_id": str, "quarantined_each": int}, ...]}` (with `lots` sorted by `lot_id` ascending).

## Part 2: Cross-Echelon Available-to-Promise (ATP) Query

Provide a read-only availability query that synthesizes consistent inventory figures across ledger balances, supplier POs, inter-DC transfers, backordered POs, and lot tracking without double-counting or drift.

### Required Operation

#### `get_atp`
- Request: `{"op": "get_atp", "dc_id": str, "sku_id": str}` (optional `"as_of_date": str`)
- Validation:
  - `dc_id` and `sku_id` must be registered.
  - If `as_of_date` is provided and not `None`, it must be a valid strict 10-character ISO calendar date (`"YYYY-MM-DD"`).
- Business contract (read-only — zero side effects):
  - `available_each`: materialized `DC:<dc_id>:AVAILABLE` balance for `sku_id`; if `as_of_date` is provided, subtract remaining `available_each` of expired lots (`expiry_date <= as_of_date`) at `(dc_id, sku_id)`.
  - `reserved_each`: materialized `DC:<dc_id>:RESERVED` balance for `sku_id`.
  - `inbound_po_each`: sum of `ordered_each - received_each` across supplier POs targeting `(dc_id, sku_id)` whose status is in `{"CREATED", "ACKNOWLEDGED", "PARTIALLY_RECEIVED"}`.
  - `in_transit_in_each`: sum of `quantity_each` across inter-DC transfers targeting `to_dc_id == dc_id` and `sku_id` with `status == "IN_TRANSIT"`.
  - `backordered_each`: sum of `quantity_each` for `sku_id` across POs (root or child) at `dc_id` with `status == "BACKORDERED"`.
  - `net_atp_each`: `available_each + inbound_po_each + in_transit_in_each - backordered_each`.
  - `lots`: all lots at `(dc_id, sku_id)` with `available_each > 0` (excluding lots with `expiry_date <= as_of_date` when `as_of_date` is provided), sorted by `(expiry_date, lot_id)` ascending, each as `{"lot_id": str, "expiry_date": str, "available_each": int}`.
- Success `data`:
  ```json
  {
    "dc_id": str,
    "sku_id": str,
    "available_each": int,
    "reserved_each": int,
    "inbound_po_each": int,
    "in_transit_in_each": int,
    "backordered_each": int,
    "net_atp_each": int,
    "lots": [{"lot_id": str, "expiry_date": str, "available_each": int}]
  }
  ```
