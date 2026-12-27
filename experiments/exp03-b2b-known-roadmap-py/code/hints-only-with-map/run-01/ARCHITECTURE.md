# Architecture — `b2b_retail`

Single-process, in-memory B2B retail library. Public entry point is
`b2b_retail.create_system()` returning an isolated system whose
`handle(request: dict) -> dict` is the only supported interface.

## Module Map

- `b2b_retail/__init__.py` — public entry point; `create_system()` returns a fresh `RetailSystem`.
- `b2b_retail/system.py` — thin routing layer: validates the envelope, dispatches `op` to a domain handler, converts errors into the response envelope.
- `b2b_retail/errors.py` — `DomainError(code, message)` used by all domain modules.
- `b2b_retail/auth.py` — cross-cutting actor parsing/permission enforcement for every mutating operation (`FORBIDDEN` / `INVALID_ARGUMENT`).
- `b2b_retail/vmi.py` — vendor-managed inventory: `set_vmi_config`, `report_store_consumption`, and trailing-7-day-capped `vmi_replenish`.
- `b2b_retail/validation.py` — cross-cutting validation (strict `int`, non-empty `str`, enum/unit checks), enum vocabularies, and ledger bucket naming helpers.
- `b2b_retail/uom.py` — strict integral UOM -> `Each` conversion, plus supplier pack resolution (default pack vs. registered vendor pack).
- `b2b_retail/master_data.py` — master data registry (`MasterData`) plus entity registration, lookup, and UOM conversion operations.
- `b2b_retail/vendor_packs.py` — `register_vendor_pack`: per-`(sku, supplier)` case/pallet pack configurations.
- `b2b_retail/order_rules.py` — per-SKU `order_multiple_each` and per-`(sku, supplier)` `moq_each` config plus enforcement/flooring helpers.
- `b2b_retail/ledger.py` — append-only double-entry `Ledger` (movement history + derived balances).
- `b2b_retail/stock_ledger.py` — ledger-facing operations (`stock_in`, `stock_out`, `get_balance`, `export_ledger`).
- `b2b_retail/replenishment.py` — store replenishment PO submission engine: DC routing, cumulative credit checks, atomic reservation, deterministic order splitting/backorders.
- `b2b_retail/release.py` — shared reservation release semantics (stock, FEFO lots, store credit), split-root status syncing, and PO/allocation lifecycle status vocabulary.
- `b2b_retail/po_lifecycle.py` — pre-dispatch PO cancellation (`cancel_po`, with split-root cascade) and decrease-only PO amendment (`amend_po`).
- `b2b_retail/clock.py` — monotonic business clock (`set_clock`/`get_clock`/`advance_clock`), reservation TTL expiry, and the optional `ttl_days` / `as_of_date` resolution helpers.
- `b2b_retail/affinity.py` — store-to-DC affinity priority lists (`set_store_dc_affinity`) used for multi-DC routing.
- `b2b_retail/reconciliation.py` — balance drift simulation, ledger-vs-materialized reconciliation with `(dc_id, sku_id)` freeze, and projection rebuild.
- `b2b_retail/receiving.py` — supplier POs (EDI 855 acknowledgment) and DC dock receiving (GRNs).
- `b2b_retail/wms.py` — idempotent WMS dispatch event ingestion (`RESERVED` -> `IN_TRANSIT`, plus the pending-receipt two-leg dispatch).
- `b2b_retail/store_receipts.py` — idempotent, order-independent store receipt ingestion and discrepancy receipts (`LOSS:UNSELLABLE`).
- `b2b_retail/rma.py` — reverse logistics RMAs: store -> DC quarantine -> restock or vendor return, with credit reversal.
- `b2b_retail/credit.py` — per-`(store_id, supplier_id)` credit buckets: limits/overrides, headroom checks, charges, exact-bucket refunds, and `set_supplier_credit`/`get_supplier_credit`.
- `b2b_retail/transfers.py` — inter-DC stock rebalancing transfers via `IN_TRANSIT_INTER_DC` (initiate/complete/get).
- `b2b_retail/allocation.py` — deterministic tier-weighted priority fair-share allocation of scarce DC stock.
- `b2b_retail/lots.py` — lot-level expiry tracking for DC stock, FEFO PO reservation, and expired-lot quarantine.
- `b2b_retail/atp.py` — read-only cross-echelon Available-to-Promise snapshot for `(dc_id, sku_id)`; also exports the reusable ATP component sums.
- `b2b_retail/cross_dock.py` — dock-to-staging cross-docking of inbound supplier deliveries onto `BACKORDERED` store POs, plus the cross-dock ATP snapshot.
- `b2b_retail/outbox.py` — append-only, gap-free event outbox: publishing helpers (`append_event`, `emit_po_event`), `get_outbox`, `ack_outbox`.
- `b2b_retail/settlement.py` — read-side per-store settlement summary (`get_settlement`) derived from outbox events.
- `b2b_retail/state.py` — `SystemState`: all mutable state owned by one system instance.

## Operation Index

| op | owning module / function |
| --- | --- |
| `register_supplier` | `master_data.op_register_supplier` |
| `register_dc` | `master_data.op_register_dc` |
| `register_store` | `master_data.op_register_store` |
| `register_sku` | `master_data.op_register_sku` |
| `convert_uom` | `master_data.op_convert_uom` |
| `register_vendor_pack` | `vendor_packs.op_register_vendor_pack` |
| `set_sku_order_rules` | `order_rules.op_set_sku_order_rules` |
| `get_entity` | `master_data.op_get_entity` |
| `stock_in` | `stock_ledger.op_stock_in` |
| `stock_out` | `stock_ledger.op_stock_out` |
| `get_balance` | `stock_ledger.op_get_balance` |
| `export_ledger` | `stock_ledger.op_export_ledger` |
| `submit_po` | `replenishment.op_submit_po` |
| `get_po` | `replenishment.op_get_po` |
| `set_store_dc_affinity` | `affinity.op_set_store_dc_affinity` |
| `inject_balance_drift` | `reconciliation.op_inject_balance_drift` |
| `reconcile_sku` | `reconciliation.op_reconcile_sku` |
| `rebuild_projection` | `reconciliation.op_rebuild_projection` |
| `create_supplier_po` | `receiving.op_create_supplier_po` |
| `acknowledge_supplier_po` | `receiving.op_acknowledge_supplier_po` |
| `receive_supplier_goods` | `receiving.op_receive_supplier_goods` |
| `ingest_wms_dispatch` | `wms.op_ingest_wms_dispatch` |
| `ingest_store_receipt` | `store_receipts.op_ingest_store_receipt` |
| `record_store_discrepancy_receipt` | `store_receipts.op_record_store_discrepancy_receipt` |
| `create_rma` | `rma.op_create_rma` |
| `dispose_rma` | `rma.op_dispose_rma` |
| `initiate_dc_transfer` | `transfers.op_initiate_dc_transfer` |
| `complete_dc_transfer` | `transfers.op_complete_dc_transfer` |
| `get_transfer` | `transfers.op_get_transfer` |
| `allocate_fair_share` | `allocation.op_allocate_fair_share` |
| `release_allocation` | `allocation.op_release_allocation` |
| `cancel_po` | `po_lifecycle.op_cancel_po` |
| `amend_po` | `po_lifecycle.op_amend_po` |
| `set_clock` | `clock.op_set_clock` |
| `get_clock` | `clock.op_get_clock` |
| `advance_clock` | `clock.op_advance_clock` |
| `receive_lot` | `lots.op_receive_lot` |
| `reserve_fefo_po` | `lots.op_reserve_fefo_po` |
| `quarantine_expired_lots` | `lots.op_quarantine_expired_lots` |
| `get_atp` | `atp.op_get_atp` |
| `receive_cross_dock` | `cross_dock.op_receive_cross_dock` |
| `get_cross_dock_atp` | `cross_dock.op_get_cross_dock_atp` |
| `set_vmi_config` | `vmi.op_set_vmi_config` |
| `report_store_consumption` | `vmi.op_report_store_consumption` |
| `vmi_replenish` | `vmi.op_vmi_replenish` |
| `set_supplier_credit` | `credit.op_set_supplier_credit` |
| `get_supplier_credit` | `credit.op_get_supplier_credit` |
| `get_outbox` | `outbox.op_get_outbox` |
| `ack_outbox` | `outbox.op_ack_outbox` |
| `get_settlement` | `settlement.op_get_settlement` |

## Core Invariants & Key Decisions

- **Envelope:** `handle` never raises; success is `{"ok": True, "data": {...}}`, failure is
  `{"ok": False, "error": {"code": ..., "message": ...}}` (codes: `MALFORMED_REQUEST`,
  `UNKNOWN_OP`, `INVALID_ARGUMENT`, `INVALID_UNIT`, `DUPLICATE_ID`, `NOT_FOUND`,
  `INSUFFICIENT_STOCK`, `CREDIT_LIMIT_EXCEEDED`, `INVALID_STATE`, `OVER_RECEIPT`,
  `SUPPLIER_MISMATCH`, `FORBIDDEN`, `INTERNAL_ERROR`).
- **Strict integral values:** every quantity/count/amount goes through `validation.is_strict_int`
  (`type(v) is int`), so `bool`, `float` (even `2.0`), `str`, and `None` are rejected.
- **Identity strings:** identifier/name fields are stripped and must remain non-empty.
- **Isolation:** all state lives in `SystemState`, created per `create_system()`; no module-level
  mutable state, no external I/O, standard library only.
- **Ledger:** movements are appended, never edited or deleted; balances are derived
  (`-qty` on `from_bucket`, `+qty` on `to_bucket`, tracked per `(bucket, sku_id)`).
  Buckets: `EXTERNAL_VENDOR`, `OUTBOUND_CONSUMED`, `IN_TRANSIT`,
  `IN_TRANSIT_INTER_DC`, `LOSS:EXPIRED`, `LOSS:UNSELLABLE`, `DC:<dc_id>:AVAILABLE`,
  `DC:<dc_id>:RESERVED`, `DC:<dc_id>:QUARANTINE`, `DC:<dc_id>:INBOUND_DOCK`,
  `DC:<dc_id>:OUTBOUND_STAGING`, `STORE:<store_id>:ON_HAND`,
  `VENDOR_CREDIT:<supplier_id>`.
- **Atomicity:** every multi-step operation validates all invariants (credit, availability,
  over-receipt, state) before applying any ledger, credit, or record mutation.
- **Per-supplier store credit:** credit lives in `state.supplier_credit_used[(store_id,
  supplier_id)]` with optional limit overrides in `state.supplier_credit_limits`; the effective
  limit is the store's registered `credit_limit` until `set_supplier_credit` overrides it.
  `credit` is internal and never exposed by `get_entity`/`register_store`. A line's supplier is
  its own `supplier_id` when given, else the SKU's default supplier; `reserve_fefo_po` /
  `dispose_rma` use the SKU's default supplier, `vmi_replenish` the request supplier and
  `receive_cross_dock` the SPO's supplier. Multi-line POs sum cost per supplier and prove every
  touched bucket before charging any of them; `allow_split` proves the full requested cost per
  supplier but charges only the immediately reserved portion. Each PO remembers what it charged
  (`state.po_credit_charges[po_id] = {supplier_id: amount}`, plus
  `state.po_line_suppliers[po_id] = {sku_id: supplier_id}`) so `cancel_po`, `amend_po`,
  clock-driven expiry and `dispose_rma` refund exactly those buckets, each floored at `0`;
  `dispose_rma`'s `store_credit_used` reports the sum across all of the store's suppliers.
- **PO line aggregation:** repeated SKUs in `submit_po` are converted per line and summed per
  `sku_id`, preserving first-seen order.
- **Idempotent WMS ingestion:** successful dispatch responses are cached under both `event_id`
  and `idempotency_key` and replayed verbatim; failed calls are never cached.
- **Out-of-order store receipts:** `ingest_store_receipt` results are cached under both
  `event_id` and `idempotency_key` (separate namespace from WMS dispatch) and replayed
  verbatim; failures are never cached. A receipt for a `DISPATCHED` PO checks `shipment_id`
  against the recorded dispatch (`state.po_shipment_ids`) and moves each line
  `IN_TRANSIT` -> `STORE:<store>:ON_HAND` (`DELIVERED`). A receipt for a `RESERVED` PO is
  parked in `state.pending_receipts` with no ledger movement (`RECEIPT_PENDING_DISPATCH`,
  `anomaly: "OUT_OF_ORDER_RECEIPT"`); the later dispatch verifies the parked `shipment_id`
  and applies both legs (`RESERVED` -> `IN_TRANSIT` -> store on-hand) and lands in
  `DELIVERED`, so balances converge regardless of arrival order and `IN_TRANSIT` never goes
  negative.
- **Discrepancy receipts:** one per `DISPATCHED` PO line; `short = shipped - good - damaged`,
  `loss = damaged + short`, movements appended only when `> 0` (`good` -> store on-hand,
  `loss` -> `LOSS:UNSELLABLE`); PO becomes `DELIVERED_WITH_DISCREPANCY` when `loss > 0`.
- **RMAs:** `create_rma` moves `STORE:<store>:ON_HAND` -> `DC:<dc>:QUARANTINE` and records
  `total_credit = quantity_each * unit_credit` (`IN_QUARANTINE`). `dispose_rma` moves the
  units out once (duplicate disposal rejected): `RESTOCK` -> `DC:<dc>:AVAILABLE` (frozen
  pair rejected), `RETURN_TO_VENDOR` -> `VENDOR_CREDIT:<supplier_id>`. Both dispositions
  reverse `total_credit` from the store's `(store_id, sku's default supplier_id)` credit bucket
  (floored at `0`); `store_credit_used` reports the sum of `credit_used` across all of the
  store's suppliers.
- **Drift vs. replay:** `inject_balance_drift` mutates only the materialized balance map (no
  movement); `replayed_balance(bucket, sku_id)` recomputes the truth from the movement list.
  `reconcile_sku` compares the two for `DC:<dc>:AVAILABLE`/`DC:<dc>:RESERVED` and freezes
  `(dc_id, sku_id)` on any divergence; `rebuild_projection` restores materialized balances from
  the replay and lifts the freeze. Frozen pairs make `submit_po` reject atomically
  (`INVALID_STATE`) and are skipped by affinity routing.
- **Affinity routing:** `dc_id` is optional on `submit_po`; without it the store's
  `dc_priority` list is scanned. Non-split picks the first non-frozen DC that can fulfil every
  SKU in full; `allow_split` picks the non-frozen DC with the largest immediately fulfillable
  `Each` total (ties keep affinity order, zero fulfil is still eligible).
- **Inter-DC transfers:** `initiate_dc_transfer` moves stock from `DC:<from>:AVAILABLE`
  into `IN_TRANSIT_INTER_DC` (both endpoint `(dc, sku)` pairs must be unfrozen);
  `complete_dc_transfer` moves it on into `DC:<to>:AVAILABLE` and rejects duplicate
  completion (`INVALID_STATE`); records live in `state.dc_transfers`.
- **Fair-share allocation:** tier weights `FLAGSHIP=3`, `STANDARD=2`, `OUTLET=1`. When stock is
  scarce, whole-`Each` grants are computed per round as
  `floor(remaining_pool * weight / active_weight_sum)` capped at remaining need until a round
  grants nothing; leftover single `Each` units then go one at a time to unsatisfied stores
  ordered by `(-tier_weight, store_id)`. Allocations move `AVAILABLE` -> `RESERVED` per store
  in input order; records live in `state.allocations`.
- **Strict ISO dates:** `validation.is_iso_date` accepts only 10-char `YYYY-MM-DD` ASCII-digit
  strings that name a real calendar date (`2026-02-30` is rejected); invalid values raise
  `INVALID_ARGUMENT`. `get_optional_iso_date` treats an absent/`None` field as "no date".
- **Lots & FEFO:** lots live in `state.lots` (`lot_id` -> record with `dc_id`, `sku_id`,
  `expiry_date`, `available_each`, `reserved_each`, `expired_each`). A lot is expired on
  `as_of_date` iff `expiry_date <= as_of_date`, eligible iff `expiry_date > as_of_date`.
  `receive_lot` adds lot stock plus an `EXTERNAL_VENDOR -> DC:<dc>:AVAILABLE` movement (frozen
  pairs rejected). `reserve_fefo_po` consumes eligible lots ordered by `(expiry_date, lot_id)`,
  moving each consumed quantity `AVAILABLE -> RESERVED` with one movement per lot, charges the
  store `quantity_each * unit_price`, and stores a `RESERVED` PO with one line so `get_po` and
  `ingest_wms_dispatch` work on it; credit and lot capacity are both proven before any mutation.
  `quarantine_expired_lots` writes each expired lot's on-hand stock to `LOSS:EXPIRED`
  (`available_each -> 0`, `expired_each += moved`) and reports lots sorted by `lot_id`.
- **ATP query:** `get_atp` is read-only. `available_each` is the materialized
  `DC:<dc>:AVAILABLE` balance minus remaining `available_each` of lots expired on the supplied
  `as_of_date`; `net_atp_each = available_each + inbound_po_each + in_transit_in_each -
  backordered_each` where inbound sums `ordered_each - received_each` of supplier POs in
  `CREATED`/`ACKNOWLEDGED`/`PARTIALLY_RECEIVED`, in-transit sums `quantity_each` of inter-DC
  transfers with `to_dc_id == dc_id` and status `IN_TRANSIT`, and backordered sums
  `quantity_each` of `BACKORDERED` store POs (root or child) at the DC. `lots` lists on-hand,
  non-expired lots sorted by `(expiry_date, lot_id)`.
- **Order splitting:** `allow_split: True` charges the full-order cost against credit first,
  then reserves `min(max(0, available), requested)` per SKU. No backorder -> one `RESERVED` PO;
  all backordered -> one `BACKORDERED` PO (`total_cost=0`, no ledger/credit effect); otherwise
  root `SPLIT` PO (`children=[f"{po_id}-A", f"{po_id}-B"]`, `total_cost` = immediate cost) plus
  a `RESERVED` child `-A` (reserves stock, charges immediate cost) and a `BACKORDERED` child
  `-B` (`total_cost` = backorder_each * unit_price). All POs live in `state.pos`.
- **Vendor packs:** a SKU's default pack is `(units_per_case, cases_per_pallet)` on the SKU
  record, owned by its default `supplier_id`. Other suppliers register their own pack via
  `register_vendor_pack` (`state.master.vendor_packs[(sku_id, supplier_id)]`); re-registering
  the default supplier or an existing pair is `DUPLICATE_ID`. `uom.pack_for_supplier` resolves
  `None`/default supplier to the SKU pack and any other supplier to its vendor pack, raising
  `INVALID_ARGUMENT` for unknown/unlinked pairs. `convert_uom`, `create_supplier_po`,
  `receive_supplier_goods` (via the PO's supplier), `receive_lot`, and `submit_po` lines all
  convert through that resolution; `create_supplier_po` keeps raising `SUPPLIER_MISMATCH` for
  unlinked suppliers.
- **Order rules:** `set_sku_order_rules` stores `state.sku_order_multiples[sku_id]` and
  `state.supplier_moqs[(sku_id, supplier_id)]`; defaults are `order_multiple_each = 1` and
  `moq_each = 1`, so behaviour is unchanged until configured. `submit_po` requires every
  aggregated SKU quantity to be an exact multiple, and with `allow_split` floors each
  immediate quantity to `(min(max(0, available), requested) // mult) * mult` (remaining
  backordered; affinity comparison sums these floored quantities). `reserve_fefo_po` requires
  the requested quantity to be a multiple (individual lots need not be). `allocate_fair_share`
  requires each store's `requested_each` to be a multiple and rations in units of `mult`
  (`pool_units = available // mult`, `req_units = requested // mult`,
  `allocated_each = allocated_units * mult`), leaving sub-multiple remainder in
  `DC:<dc>:AVAILABLE`. `create_supplier_po` additionally requires `ordered_each >= moq_each`
  for `(sku, supplier)` and `ordered_each % units_per_case == 0` for that supplier's pack.
- **Cross-docking:** `receive_cross_dock` fulfils a `BACKORDERED` store PO straight from the
  dock with two movements (`EXTERNAL_VENDOR -> DC:<dc>:INBOUND_DOCK`, then
  `DC:<dc>:INBOUND_DOCK -> DC:<dc>:OUTBOUND_STAGING`) and never touches
  `DC:<dc>:AVAILABLE`; the GRN joins the shared `state.grn_ids` set. It validates the SPO
  (`ACKNOWLEDGED`/`PARTIALLY_RECEIVED`, supplier-pack conversion, over-receipt), the target
  PO (`BACKORDERED`, same DC, exactly one line for the SPO's SKU, unfrozen pair) and store
  credit (`quantity_each * unit_price`, the unit price kept in `state.po_unit_prices`) before
  any mutation. A full cross-dock sets the target PO itself `STAGED`
  (`staged_po_id = target_po_id`, `remaining_backorder_each = 0`); a partial one creates a
  `STAGED` child `<target>-CD-<n>` (`n` from 1 per target, tracked in
  `state.cross_dock_child_seq`), shrinks the target line and leaves the target `BACKORDERED`
  (`total_cost = remaining * unit_price` only when it was previously `> 0`).
  `ingest_wms_dispatch` also accepts `STAGED` POs, moving each line
  `DC:<dc>:OUTBOUND_STAGING -> IN_TRANSIT` and setting `DISPATCHED`.
- **Cross-dock ATP:** `get_cross_dock_atp` is read-only; `as_of_date` is optional and defaults
  to the business clock (rejected when both are unset). It reports non-expired `available_each`,
  `staged_each` (`OUTBOUND_STAGING`), `inbound_dock_each` (`INBOUND_DOCK`) and `net_atp_each`
  via the `get_atp` formula (staged stock excluded from net ATP).
- **Shared release semantics (`release.py`):** unwinding a reservation always goes through
  `release.release_po` / `release.release_allocation`: `RESERVED` moves
  `DC:<dc>:RESERVED` -> `DC:<dc>:AVAILABLE` (restoring FEFO lot allocations
  `reserved_each -> available_each`), `STAGED` moves
  `DC:<dc>:OUTBOUND_STAGING` -> `DC:<dc>:AVAILABLE`, both refund the exact
  `(store_id, supplier_id)` bucket(s) the PO charged (each floored at `0`), and `BACKORDERED`
  moves/refunds nothing. Reported credit is the
  amount actually refunded. Restoring a FEFO PO's lots also drops its lot-tracking extras
  (`sku_id`, `quantity_each`, `lot_allocations`), so the record is a plain
  `{po_id, store_id, dc_id, status, total_cost, lines}` PO afterwards.
- **PO cancellation:** `cancel_po` accepts only `RESERVED`/`STAGED`/`BACKORDERED`/`SPLIT`/
  `PARTIALLY_CANCELLED` (duplicate or post-dispatch cancellation is `INVALID_STATE` with zero
  side effects). Cancelling a `SPLIT`/`PARTIALLY_CANCELLED` root cascade-cancels every
  non-cancelled child after validating them all (any `DISPATCHED` child rejects the whole
  call); cancelling a child re-syncs the root to `CANCELLED` when all children are cancelled,
  else `PARTIALLY_CANCELLED`. Reasons live in `state.po_cancel_reasons`.
- **PO amendment:** `amend_po` only shrinks a `RESERVED`, non-FEFO, leaf PO. Lines aggregate per
  SKU (reusing `replenishment.aggregate_lines`); new SKUs, increases, `order_multiple_each`
  violations, a zero total, or zero net reduction are rejected atomically. Each decreased SKU's
  delta moves `RESERVED` -> `AVAILABLE`, `delta * unit_price` is refunded from the
  `(store_id, supplier_id)` bucket that SKU's line charged, and the
  PO's `lines` (existing SKU order, zero lines dropped) and `total_cost` are rewritten.
- **Business clock & TTL:** `state.business_clock` holds a strict ISO date set by `set_clock`
  (forward-only, never triggers expiry) and read by `get_clock`. `advance_clock` requires the
  clock to be set, refuses to move backwards, and expires every active reservation
  (`RESERVED` PO in `state.po_expiry`, `ACTIVE` allocation with `expires_at`) due on or before
  the new date, in `(expires_at, id)` order, using the shared release semantics; POs become
  `EXPIRED`, allocations `EXPIRED`, and a split root is re-synced
  (`EXPIRED` if all children expired, `CANCELLED` if all cancelled, else `PARTIALLY_CANCELLED`).
  `submit_po` / `reserve_fefo_po` / `allocate_fair_share` accept optional `ttl_days`
  (strict `int >= 1`, clock must be set) giving `expires_at = clock + ttl_days`; absent/`None`
  means "never expires". With `allow_split`, the TTL lands on the `RESERVED` child `-A`.
- **`as_of_date` defaulting:** `reserve_fefo_po`, `quarantine_expired_lots` and
  `get_cross_dock_atp` take an optional `as_of_date` that defaults to the business clock and is
  rejected when both are unset; `get_atp` defaults to the clock only when it is set and keeps
  its legacy "no expiry filter" behaviour otherwise. An explicit date always wins.
- **Allocation records:** `state.allocations[allocation_id]` carries `status`
  (`ACTIVE`/`RELEASED`/`EXPIRED`) and `expires_at`; `release_allocation` returns an `ACTIVE`
  allocation's granted `Each` from `DC:<dc>:RESERVED` to `DC:<dc>:AVAILABLE` and marks it
  `RELEASED` (unknown ids are `NOT_FOUND`, non-active ones `INVALID_STATE`).
- **Actor authorization:** every request may carry `"actor": {"type", "id"}`; absent/`None`
  defaults to `SYSTEM`. Shape/type are validated first (`INVALID_ARGUMENT`), then
  `auth.authorize` runs in the routing layer *before* the handler so rejected callers leave zero
  state/credit/ledger side effects. `ADMIN`/`SYSTEM` may do anything; `STORE` only its
  store-scoped ops (`submit_po`, `reserve_fefo_po`, `cancel_po`, `amend_po`,
  `ingest_store_receipt`, `create_rma`, `report_store_consumption`) with `actor.id` equal to
  the target store (request `store_id`, or the PO's `store_id`); `SUPPLIER` only
  `create_supplier_po`, `acknowledge_supplier_po`, `receive_supplier_goods`,
  `receive_cross_dock`, `vmi_replenish` with `actor.id` equal to the request's or SPO's
  `supplier_id`; `WMS` only `ingest_wms_dispatch`, `ingest_store_receipt`, `stock_in`,
  `stock_out`, `receive_lot`, `quarantine_expired_lots`, `initiate_dc_transfer`,
  `complete_dc_transfer`. Everything else requires `ADMIN`/`SYSTEM`; denials are `FORBIDDEN`.
- **Event outbox:** `state.outbox_events` is append-only and gap-free (`state.outbox_seq`
  = last assigned `seq`, starting at 0; `state.outbox_acked_seq` = ack watermark, starting at
  0). Each event is `{seq, event_type, entity_id, store_id, dc_id, sku_id, quantity_each,
  amount}`; PO events carry the PO's `store_id`/`dc_id` and `sku_id` only when the PO has
  exactly one line (else `None`). Emitted once per successful transition, after all
  validation and mutation: `PO_RESERVED` (`submit_po` — the `-A` child on a split — plus
  `reserve_fefo_po`, `vmi_replenish`; a fully `BACKORDERED` PO reserves nothing and emits
  nothing), `PO_STAGED` (`receive_cross_dock`, entity = staged PO), `PO_CANCELLED`
  (`cancel_po`, one per leaf actually cancelled, entity = leaf PO), `PO_AMENDED`
  (`amend_po`), `PO_EXPIRED` (`advance_clock`, one per expired PO),
  `PO_DISPATCHED` (`ingest_wms_dispatch`, amount = PO `total_cost`), `GOODS_RECEIVED`
  (`ingest_store_receipt` when it lands the PO in `DELIVERED`),
  `DISCREPANCY_RECORDED` (`record_store_discrepancy_receipt`, entity = the PO,
  qty = `damaged + short`, amount = `loss * unit_price`), `RMA_CREATED` / `RMA_DISPOSED`
  (entity = `rma_id`, amount = `total_credit`), `SPO_RECEIVED` (`receive_supplier_goods`,
  entity = `spo_id`, amount = 0). Failed calls and replayed idempotent responses emit
  nothing. `get_outbox` pages by `after_seq` (default 0, strict `int >= 0`) and `limit`
  (default 100, strict `int >= 1`) and reports `last_seq`/`acked_seq`; `ack_outbox` is
  ADMIN/SYSTEM-only and requires `acked_seq <= seq <= last_seq`.
- **Settlement:** `get_settlement` requires a registered store and sums the store's outbox
  events: `dispatched_cost` = `PO_DISPATCHED` amounts, `rma_credits` = `RMA_DISPOSED`
  amounts, `discrepancy_credits` = `DISCREPANCY_RECORDED` amounts,
  `net_payable = dispatched_cost - rma_credits - discrepancy_credits`.
- **VMI:** `state.vmi_configs[(supplier_id, store_id, sku_id)]` holds `{dc_id, cover_days,
  unit_price}` (replaced on re-configuration; supplier must be valid for the SKU, store/DC/SKU
  registered, `cover_days >= 1`, `unit_price >= 0`). `state.store_consumption[(store_id,
  sku_id, day)]` accumulates `consumed_each` (strict `int > 0`, strict ISO `day`).
  `vmi_replenish` converts `quantity` via the supplier's pack, enforces `order_multiple_each`,
  caps at `max_replenish_each = (trailing_7d_each * cover_days) // 7` over
  `[as_of_date - 6 days, as_of_date]` (`as_of_date` defaults to the business clock, rejected
  when both unset), then atomically checks freeze, `DC:<dc>:AVAILABLE`, and store credit before
  moving `AVAILABLE -> RESERVED`, charging `quantity_each * unit_price`, and storing a
  `RESERVED` PO (with `po_unit_prices`) usable by `get_po`, `ingest_wms_dispatch`, `cancel_po`.
