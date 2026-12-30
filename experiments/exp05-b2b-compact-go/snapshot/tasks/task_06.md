# Task 06 — Vendor-Specific Pack Sizes; Order Multiples, MOQ & Supplier Case Rules

This task has 2 parts. Implement all of them.

## Part 1: Vendor-Specific Pack Sizes

Multiple suppliers can now supply the same SKU using different case and pallet pack sizes. All existing single-supplier behavior must remain unchanged when optional `supplier_id` overrides are omitted.

### Required Operations & Updates

#### 1. `register_vendor_pack`
- Request: `{"op": "register_vendor_pack", "sku_id": str, "supplier_id": str, "units_per_case": int, "cases_per_pallet": int}`
- Business rules:
  - `sku_id` and `supplier_id` must be registered.
  - `units_per_case` and `cases_per_pallet` must be strict `int > 0`.
  - Reject if a pack configuration already exists for `(sku_id, supplier_id)` — including the SKU's default registered `supplier_id`.
- Success `data`: `{"sku_id": str, "supplier_id": str, "units_per_case": int, "cases_per_pallet": int}`

#### 2. Vendor Pack Resolution Contract (Applies Across Operations Below)
- When `supplier_id` is omitted or `null`: use the SKU's default registered `(units_per_case, cases_per_pallet)`.
- When `supplier_id` is provided: it must be a non-empty string equal to either the SKU's default `supplier_id` OR a registered vendor pack for `(sku_id, supplier_id)`. Reject unknown/unlinked pairs cleanly with no state or ledger changes.

#### 3. Operations Updated to Support Vendor-Specific Pack Sizes
- **`convert_uom`:** accepts optional `"supplier_id"`; converts using that supplier's pack configuration.
- **`create_supplier_po`:** accepts any supplier valid for `sku_id` (default or registered vendor pack) and converts `quantity` using that supplier's pack configuration.
- **`receive_supplier_goods`:** converts `quantity` using the supplier PO's `supplier_id` pack configuration (and validates over-receipt against `ordered_each`).
- **`receive_lot`:** accepts optional `"supplier_id"`; converts `quantity` using that supplier's pack configuration.
- **`submit_po`:** each item in `lines` accepts optional `"supplier_id"`; converts that line's `quantity` using that supplier's pack configuration (atomic rejection on any invalid/unlinked pair; must work with normal, affinity-routed, and `allow_split` orders).

## Part 2: Order Multiples, MOQ & Supplier Case Rules

Add configurable per-SKU order multiples and per-`(sku, supplier)` minimum order quantities (MOQ) enforced across all store reservation paths and supplier PO creation. Existing behavior remains unchanged at default values (`order_multiple_each = 1`, `moq_each = 1`).

### Required Operations & Updates

#### 1. `set_sku_order_rules`
- Request: `{"op": "set_sku_order_rules", "sku_id": str, "order_multiple_each"?: int, "supplier_id"?: str, "moq_each"?: int}`
- Business rules:
  - `sku_id` must be registered.
  - Must provide at least one of `order_multiple_each` or `(supplier_id, moq_each)` (reject providing only one of `supplier_id` / `moq_each`, or neither).
  - `order_multiple_each`, when provided, must be a strict `int >= 1`.
  - When `supplier_id` and `moq_each` are provided, `supplier_id` must be valid for `sku_id` (default supplier or registered vendor pack), and `moq_each` must be a strict `int >= 1`.
  - Updating one setting preserves the other existing settings for that SKU.
- Success `data`: `{"sku_id": str, "order_multiple_each": int, "supplier_moqs": {supplier_id: moq_each, ...}}`

#### 2. Store Order & Allocation Enforcement (`order_multiple_each`)
- **`submit_po`:** After aggregating `quantity_each` per SKU across lines, every aggregated SKU quantity must be an exact multiple of its `order_multiple_each` (reject atomically otherwise). When `allow_split` is `true`, the immediate reservable quantity for each SKU is floored to a multiple of `order_multiple_each`: `immediate = (min(max(0, available_each), requested_each) // mult) * mult`, and the remainder `requested_each - immediate` is backordered. Affinity selection with `allow_split=true` compares the sum of floored immediate quantities.
- **`reserve_fefo_po`:** `quantity_each` must be an exact multiple of `order_multiple_each` (reject atomically otherwise). Individual lots combined to satisfy the order do not each need to be multiples of `order_multiple_each`.
- **`allocate_fair_share`:** Each store's `requested_each` must be an exact multiple of `order_multiple_each` (reject atomically otherwise). Allocation operates in whole multiples of `mult`: `pool_units = available_each // mult` and `req_units = requested_each // mult` using the weighted proportional and `(-tier_weight, store_id)` tie-break rules on whole multiples. Each store's `allocated_each = allocated_units * mult`, and any leftover `< mult` remains in `DC:<dc_id>:AVAILABLE`.

#### 3. Supplier PO Enforcement (`create_supplier_po`)
- Converted `ordered_each` must be `>= moq_each` when an MOQ is configured for `(sku_id, supplier_id)`.
- Converted `ordered_each` must be an exact multiple of that supplier's `units_per_case` (whole supplier cases only). Reject atomically otherwise.
