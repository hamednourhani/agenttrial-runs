# Task 01 — Core Domain Setup & UOM Conversion; Append-Only Stock Ledger; Store Replenishment PO Submission Engine; Inbound Supplier Receiving; WMS Shipment Event Ingestion & Idempotency

This task has 5 parts. Implement all of them.

## Part 1: Core Domain Setup & UOM Conversion

Implement master data registration, lookup, and strict integral Unit-of-Measure (UOM) conversion inside the program.

### Required Operations

All operations are invoked by sending JSON request objects on stdin and receiving JSON response objects on stdout (see standing brief).

#### 1. `register_supplier`
- Request: `{"op": "register_supplier", "supplier_id": str, "name": str}`
- Validation:
  - `supplier_id` and `name` must be non-empty strings (after stripping whitespace).
  - `supplier_id` must be unique (reject duplicates).
- Success `data`: `{"supplier_id": str, "name": str}`

#### 2. `register_dc`
- Request: `{"op": "register_dc", "dc_id": str, "name": str, "region": str}`
- Validation:
  - `dc_id`, `name`, and `region` must be non-empty strings (after stripping whitespace).
  - `dc_id` must be unique (reject duplicates).
- Success `data`: `{"dc_id": str, "name": str, "region": str}`

#### 3. `register_store`
- Request: `{"op": "register_store", "store_id": str, "name": str, "tier": str, "credit_limit": int}`
- Validation:
  - `store_id` and `name` must be non-empty strings (after stripping whitespace).
  - `store_id` must be unique (reject duplicates).
  - `tier` must be one of `"FLAGSHIP"`, `"STANDARD"`, `"OUTLET"`.
  - `credit_limit` must be a strict JSON integer (not boolean, float, or string) and `>= 0`.
- Success `data`: `{"store_id": str, "name": str, "tier": str, "credit_limit": int}`

#### 4. `register_sku`
- Request: `{"op": "register_sku", "sku_id": str, "name": str, "supplier_id": str, "units_per_case": int, "cases_per_pallet": int}`
- Validation:
  - `sku_id`, `name`, and `supplier_id` must be non-empty strings (after stripping whitespace).
  - `sku_id` must be unique (reject duplicates).
  - `supplier_id` must reference an already-registered supplier.
  - `units_per_case` and `cases_per_pallet` must be strict JSON integer (not boolean, float, or string) and `> 0`.
- Success `data`: `{"sku_id": str, "name": str, "supplier_id": str, "units_per_case": int, "cases_per_pallet": int}`

#### 5. `convert_uom`
- Request: `{"op": "convert_uom", "sku_id": str, "quantity": int, "unit": str}`
- Validation:
  - `sku_id` must reference an already-registered SKU.
  - `unit` must be one of `"EACH"`, `"CASE"`, `"PALLET"`.
  - `quantity` must be a strict JSON integer (not boolean, float, or string) and `> 0`.
- Conversion rules:
  - `"EACH"`: `quantity_each = quantity`
  - `"CASE"`: `quantity_each = quantity * units_per_case`
  - `"PALLET"`: `quantity_each = quantity * cases_per_pallet * units_per_case`
- Success `data`: `{"sku_id": str, "quantity_each": int, "unit": "EACH"}`

#### 6. `get_entity`
- Request: `{"op": "get_entity", "entity_type": str, "id": str}`
- Validation:
  - `entity_type` must be one of `"supplier"`, `"dc"`, `"store"`, `"sku"`.
  - `id` must be a non-empty string referencing an existing entity of that type.
- Success `data`: the exact stored entity JSON object (matching the `data` returned when registered).

## Part 2: Append-Only Stock Ledger

Implement an immutable double-entry stock ledger with stock-in and stock-out movements, balance lookup, and full ledger export.

All ledger quantities are stored strictly in integral `Each` (strict JSON integers, never boolean, float, or string). History is append-only (never edit or delete prior movement records).

### Bucket Naming
- External source: `"EXTERNAL_VENDOR"`
- DC available stock: `"DC:<dc_id>:AVAILABLE"`
- External outbound sink: `"OUTBOUND_CONSUMED"`

### Required Operations

#### 1. `stock_in`
- Request: `{"op": "stock_in", "movement_id": str, "dc_id": str, "sku_id": str, "quantity": int, "unit": str}`
- Business rules:
  - `movement_id` must be a non-empty string unique across all movements.
  - `dc_id` and `sku_id` must be registered; `quantity` must be a strict `int > 0`; `unit` must be `"EACH"`, `"CASE"`, or `"PALLET"`.
  - Records a movement from `"EXTERNAL_VENDOR"` to `"DC:<dc_id>:AVAILABLE"` for the converted `quantity_each`.
- Success `data`: `{"movement_id": str, "from_bucket": "EXTERNAL_VENDOR", "to_bucket": "DC:<dc_id>:AVAILABLE", "sku_id": str, "quantity_each": int}`

#### 2. `stock_out`
- Request: `{"op": "stock_out", "movement_id": str, "dc_id": str, "sku_id": str, "quantity": int, "unit": str}`
- Business rules:
  - Same `movement_id`, `dc_id`, `sku_id`, `quantity`, and `unit` rules as `stock_in`.
  - `DC:<dc_id>:AVAILABLE` must remain `>= 0` (reject atomically with no movement if stock is insufficient).
  - Records a movement from `"DC:<dc_id>:AVAILABLE"` to `"OUTBOUND_CONSUMED"`.
- Success `data`: `{"movement_id": str, "from_bucket": "DC:<dc_id>:AVAILABLE", "to_bucket": "OUTBOUND_CONSUMED", "sku_id": str, "quantity_each": int}`

#### 3. `get_balance`
- Request: `{"op": "get_balance", "bucket": str, "sku_id": str}`
- Business rules:
  - `bucket` must be a non-empty string; `sku_id` must be registered.
  - Returns `0` when no movements touch `(bucket, sku_id)`.
- Success `data`: `{"bucket": str, "sku_id": str, "quantity_each": int}`

#### 4. `export_ledger`
- Request: `{"op": "export_ledger"}`
- Success `data`: `{"movements": [{"movement_id": str, "from_bucket": str, "to_bucket": str, "sku_id": str, "quantity_each": int}, ...]}` in append order.

## Part 3: Store Replenishment PO Submission Engine

Implement synchronous store replenishment Purchase Order (PO) submission with cumulative credit checks and atomic single-DC reservation.

### Bucket Naming
- DC reserved stock: `"DC:<dc_id>:RESERVED"`

### Required Operations

#### 1. `submit_po`
- Request: `{"op": "submit_po", "po_id": str, "store_id": str, "dc_id": str, "unit_price": int, "lines": [{"sku_id": str, "quantity": int, "unit": str}, ...]}`
- Business rules:
  - `po_id` must be a non-empty unique string; `store_id` and `dc_id` must be registered; `unit_price` must be a strict `int >= 0`.
  - `lines` must be a non-empty list; each line must specify a registered `sku_id`, strict `int` `quantity > 0`, and valid `unit` (`"EACH"`, `"CASE"`, `"PALLET"`). Repeated SKUs are aggregated into a single line quantity per `sku_id` (preserving first-seen order).
  - **Credit invariant:** `credit_used + sum(quantity_each) * unit_price <= credit_limit`.
  - **Availability invariant:** `DC:<dc_id>:AVAILABLE >= quantity_each` for every aggregated SKU.
  - **Atomicity:** Any failed validation, credit check, or availability check rejects the entire PO with zero ledger, credit, or PO state changes.
  - On success: move each aggregated SKU's `quantity_each` from `"DC:<dc_id>:AVAILABLE"` to `"DC:<dc_id>:RESERVED"` (unique `movement_id` per line), increase store `credit_used` by `total_cost`, and store the PO with `status="RESERVED"`.
- Success `data`: `{"po_id": str, "store_id": str, "dc_id": str, "status": "RESERVED", "total_cost": int, "lines": [{"sku_id": str, "quantity_each": int}, ...]}`

#### 2. `get_po`
- Request: `{"op": "get_po", "po_id": str}`
- Business rules: `po_id` must exist.
- Success `data`: stored PO JSON object matching `submit_po`'s `data` format.

## Part 4: Inbound Supplier Receiving

Implement upstream supplier Purchase Orders (EDI 855 acknowledgment) and DC dock receiving (Goods-Received Notes) crediting `DC:<dc_id>:AVAILABLE` from `EXTERNAL_VENDOR`.

### Required Operations

#### 1. `create_supplier_po`
- Request: `{"op": "create_supplier_po", "spo_id": str, "supplier_id": str, "dc_id": str, "sku_id": str, "quantity": int, "unit": str}`
- Business rules:
  - `spo_id` must be a non-empty unique string; `supplier_id`, `dc_id`, and `sku_id` must be registered.
  - `supplier_id` must match the SKU's registered supplier.
  - `quantity` must be a strict `int > 0` and `unit` valid (`"EACH"`, `"CASE"`, `"PALLET"`).
- Success `data`: `{"spo_id": str, "supplier_id": str, "dc_id": str, "sku_id": str, "ordered_each": int, "received_each": 0, "status": "CREATED"}`

#### 2. `acknowledge_supplier_po`
- Request: `{"op": "acknowledge_supplier_po", "spo_id": str}`
- Business rules:
  - `spo_id` must exist with `status == "CREATED"`; transitions status to `"ACKNOWLEDGED"`.
- Success `data`: updated supplier PO JSON object (`status="ACKNOWLEDGED"`).

#### 3. `receive_supplier_goods`
- Request: `{"op": "receive_supplier_goods", "grn_id": str, "spo_id": str, "quantity": int, "unit": str}`
- Business rules:
  - `grn_id` must be a non-empty unique string; `spo_id` must exist with `status` in `{"ACKNOWLEDGED", "PARTIALLY_RECEIVED"}`.
  - `quantity` must be a strict `int > 0` and `unit` valid.
  - **Over-receipt invariant:** `received_each + quantity_each <= ordered_each` (reject atomically with zero ledger or state changes otherwise).
  - On success: move `quantity_each` from `"EXTERNAL_VENDOR"` to `"DC:<dc_id>:AVAILABLE"`, increment `received_each`, and set `status` to `"RECEIVED"` when fully received or `"PARTIALLY_RECEIVED"` otherwise.
- Success `data`: `{"grn_id": str, "spo_id": str, "dc_id": str, "sku_id": str, "received_each": int, "total_received_each": int, "status": str}`

## Part 5: WMS Shipment Event Ingestion & Idempotency

Implement idempotent ingestion of WMS dispatch notifications that move reserved DC stock to `IN_TRANSIT`.

### Bucket Naming
- In-transit bucket: `"IN_TRANSIT"`

### Required Operations

#### 1. `ingest_wms_dispatch`
- Request: `{"op": "ingest_wms_dispatch", "event_id": str, "idempotency_key": str, "po_id": str, "shipment_id": str}`
- Business rules:
  - `event_id`, `idempotency_key`, `po_id`, and `shipment_id` must be non-empty strings.
  - **Idempotency invariant:** If `event_id` or `idempotency_key` matches a previously succeeded dispatch event, return that exact original success response with zero additional ledger or state effects. Failed calls are never cached.
  - For new events, `po_id` must exist with `status == "RESERVED"`.
  - On success: move each PO line's `quantity_each` from `"DC:<po.dc_id>:RESERVED"` to `"IN_TRANSIT"`, transition PO status to `"DISPATCHED"`, and remember the response under both `event_id` and `idempotency_key`.
- Success `data`: `{"event_id": str, "idempotency_key": str, "po_id": str, "shipment_id": str, "dc_id": str, "status": "DISPATCHED", "total_dispatched_each": int}`
