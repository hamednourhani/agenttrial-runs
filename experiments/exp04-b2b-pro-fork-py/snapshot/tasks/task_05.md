# Task 05 — Out-of-Order Event Handling; Store Receipt Discrepancies & Reverse Logistics (RMA)

This task has 2 parts. Implement all of them.

## Part 1: Out-of-Order Event Handling

Support idempotent store receipt ingestion where `ingest_store_receipt` may arrive either **after** dispatch (normal order) or **before** `ingest_wms_dispatch` (out of order). Final ledger balances must converge to the exact same state regardless of arrival order, and `"IN_TRANSIT"` must never go negative.

### Bucket Naming
- Store on-hand bucket: `f"STORE:{store_id}:ON_HAND"`

### Required Operations

#### 1. `ingest_store_receipt`
- Request: `{"op": "ingest_store_receipt", "event_id": str, "idempotency_key": str, "po_id": str, "shipment_id": str}`
- Business rules:
  - All four identifiers must be non-empty strings.
  - **Idempotency first:** if `event_id` OR `idempotency_key` has already been successfully processed for `ingest_store_receipt`, return the exact original success response (`{"ok": True, "data": <original_data>}`) with zero additional ledger movements. Do not cache failed calls.
  - `po_id` must exist.
  - **Normal order (`po.status == "DISPATCHED"`):**
    - `shipment_id` must match the PO's dispatched `shipment_id`.
    - Move each line's `quantity_each` from `"IN_TRANSIT"` to `f"STORE:{po.store_id}:ON_HAND"`.
    - Transition PO `status` to `"DELIVERED"`.
    - Return `{"event_id": str, "idempotency_key": str, "po_id": str, "shipment_id": str, "store_id": str, "status": "DELIVERED", "total_received_each": int, "anomaly": None}`.
  - **Out-of-order (`po.status == "RESERVED"`):**
    - Do **not** append any ledger movement yet (`"IN_TRANSIT"` must never become negative).
    - Record the pending receipt `(po_id, shipment_id)` and transition PO `status` to `"RECEIPT_PENDING_DISPATCH"`.
    - Return `{"event_id": str, "idempotency_key": str, "po_id": str, "shipment_id": str, "store_id": str, "status": "RECEIPT_PENDING_DISPATCH", "total_received_each": int, "anomaly": "OUT_OF_ORDER_RECEIPT"}`.
  - Reject any other PO status (e.g., already `"DELIVERED"` or `"RECEIPT_PENDING_DISPATCH"` with a new event/key).

#### 2. Update `ingest_wms_dispatch`
- Preserve idempotency and normal `"RESERVED"` behavior.
- When `ingest_wms_dispatch` arrives for a PO with `status == "RECEIPT_PENDING_DISPATCH"`:
  - `shipment_id` must match the pending receipt's `shipment_id` (reject mismatch with zero ledger effect).
  - Execute both ledger legs for each line of the PO:
    1. `f"DC:{po.dc_id}:RESERVED"` -> `"IN_TRANSIT"`
    2. `"IN_TRANSIT"` -> `f"STORE:{po.store_id}:ON_HAND"`
  - Transition PO `status` to `"DELIVERED"`.
  - Cache the response by `event_id` and `idempotency_key`, returning `{"event_id": str, "idempotency_key": str, "po_id": str, "shipment_id": str, "dc_id": str, "status": "DELIVERED", "total_dispatched_each": int}`.

## Part 2: Store Receipt Discrepancies & Reverse Logistics (RMA)

Handle damaged/short store receipts with strict conservation of units, plus store-to-DC-to-vendor RMA returns that update both inventory and store credit.

### Bucket Naming
- Unsellable loss bucket: `"LOSS:UNSELLABLE"`
- DC quarantine bucket: `f"DC:{dc_id}:QUARANTINE"`
- Vendor credit bucket: `f"VENDOR_CREDIT:{supplier_id}"`

### Required Operations

#### 1. `record_store_discrepancy_receipt`
- Request: `{"op": "record_store_discrepancy_receipt", "receipt_id": str, "po_id": str, "sku_id": str, "good_each": int, "damaged_each": int}`
- Business rules:
  - `receipt_id` must be a non-empty unique string.
  - `po_id` must exist with `status == "DISPATCHED"`, and contain a line matching `sku_id` (let its total quantity be `shipped_each`).
  - `good_each` and `damaged_each` must be strict `int >= 0` with `good_each + damaged_each <= shipped_each`.
  - Let `short_each = shipped_each - good_each - damaged_each` and `loss_each = damaged_each + short_each`.
  - Ledger movements (append a movement **only** when its quantity is `> 0`):
    - If `good_each > 0`: `"IN_TRANSIT"` -> `f"STORE:{po.store_id}:ON_HAND"` for `good_each`.
    - If `loss_each > 0`: `"IN_TRANSIT"` -> `"LOSS:UNSELLABLE"` for `loss_each`.
  - Set PO `status` to `"DELIVERED_WITH_DISCREPANCY"` if `loss_each > 0`, else `"DELIVERED"`.
- Success `data`: `{"receipt_id": str, "po_id": str, "store_id": str, "sku_id": str, "shipped_each": int, "good_each": int, "damaged_each": int, "short_each": int, "status": str}`

#### 2. `create_rma`
- Request: `{"op": "create_rma", "rma_id": str, "store_id": str, "dc_id": str, "sku_id": str, "quantity": int, "unit": str, "unit_credit": int, "reason": str}`
- Business rules:
  - `rma_id` must be a non-empty unique string; `store_id`, `dc_id`, and `sku_id` must be registered; `reason` must be a non-empty string.
  - `quantity` must be a strict `int > 0`, `unit` valid, `unit_credit` strict `int >= 0`.
  - Store must hold sufficient `f"STORE:{store_id}:ON_HAND"` stock for `quantity_each`.
  - Move `quantity_each` from `f"STORE:{store_id}:ON_HAND"` to `f"DC:{dc_id}:QUARANTINE"`.
  - Record `total_credit = quantity_each * unit_credit` and `status = "IN_QUARANTINE"`.
- Success `data`: `{"rma_id": str, "store_id": str, "dc_id": str, "sku_id": str, "quantity_each": int, "total_credit": int, "reason": str, "status": "IN_QUARANTINE"}`

#### 3. `dispose_rma`
- Request: `{"op": "dispose_rma", "rma_id": str, "disposition": str}` (`"RESTOCK"` or `"RETURN_TO_VENDOR"`)
- Business rules:
  - `rma_id` must exist with `status == "IN_QUARANTINE"` (reject duplicate disposal).
  - If `"RESTOCK"`: `(dc_id, sku_id)` must not be frozen; move `f"DC:{dc_id}:QUARANTINE"` -> `f"DC:{dc_id}:AVAILABLE"` for `quantity_each`; set `status = "RESTOCKED"`.
  - If `"RETURN_TO_VENDOR"`: move `f"DC:{dc_id}:QUARANTINE"` -> `f"VENDOR_CREDIT:{sku.supplier_id}"` for `quantity_each`; set `status = "RETURNED_TO_VENDOR"`.
  - Reverse store credit used: `store_credit_used = max(0, store_credit_used - total_credit)`.
- Success `data`: updated RMA dictionary plus `"store_credit_used": int`.
