# Architecture

Single-process, in-memory B2B retail system. Entry point: `b2b_retail.create_system()` returns a
facade whose `handle(request) -> dict` never raises.

## Module Map

- `b2b_retail/__init__.py` → re-exports `create_system` only.
- `b2b_retail/contract.py` → `DomainError`, `ok`/`err` envelopes, `SystemFacade` dispatch boundary.
- `b2b_retail/validation.py` → shared field validators (strict `int`, strict optional `bool`, text, enums, lists).
- `b2b_retail/master_data.py` → supplier/DC/store/SKU registry, vendor pack registration + pack resolution, UOM conversion, store default credit limit, DC affinity.
- `b2b_retail/credit.py` → `CreditBook` (per-`(store_id, supplier_id)` limit overrides + usage) and `CreditService` (`set_supplier_credit`, `get_supplier_credit`, headroom checks, charges, refunds).
- `b2b_retail/order_rules.py` → per-SKU order multiples and per-(SKU, supplier) MOQ registry (`set_sku_order_rules`).
- `b2b_retail/ledger.py` → append-only double-entry stock ledger, bucket naming, replay + drift primitives.
- `b2b_retail/reconciliation.py` → balance drift injection, reconciliation detection, `FreezeRegistry`, projection rebuild.
- `b2b_retail/purchase_orders.py` → store PO value object (incl. `children`, `expires_at`) + `PurchaseOrderBook` (status owner, split-root rollup) + `parse_requested_lines`.
- `b2b_retail/clock.py` → `BusinessClock`: monotonic per-system business date, TTL expiry dates, `as_of_date` defaulting.
- `b2b_retail/clock_ops.py` → `set_clock` / `get_clock` / `advance_clock` (auto-expires due reservations in `(expires_at, id)` order).
- `b2b_retail/releases.py` → shared release semantics: held stock back to `AVAILABLE`, lot restoration, credit refund, status change.
- `b2b_retail/cancellation.py` → `cancel_po` (pre-dispatch cancel + split-root cascade) and `amend_po` (decrease-only amendment).
- `b2b_retail/replenishment.py` → `submit_po` / `get_po` (credit, DC routing, splitting/backorders, reservation).
- `b2b_retail/inbound.py` → supplier POs (855 ack) and GRN receiving.
- `b2b_retail/cross_dock.py` → dock-to-staging cross-docking of backordered store POs (`INBOUND_DOCK` → `OUTBOUND_STAGING`).
- `b2b_retail/wms.py` → idempotent WMS dispatch ingestion (RESERVED/STAGED → IN_TRANSIT, plus out-of-order completion after a pending store receipt).
- `b2b_retail/store_receipts.py` → idempotent store receipt ingestion (in-order and out-of-order) + discrepancy receiving.
- `b2b_retail/rma.py` → `Rma` value object + `RmaService` (create/store-to-DC quarantine, dispose to restock or vendor credit).
- `b2b_retail/transfers.py` → inter-DC transfers through `IN_TRANSIT_INTER_DC` (initiate/complete/get).
- `b2b_retail/fair_share.py` → tier-weighted fair-share rationing of scarce DC stock into RESERVED (+ `release_allocation`).
- `b2b_retail/lots.py` → `Lot`/`LotBook` (lot quantities) + `LotService` (receive, FEFO reserve, quarantine).
- `b2b_retail/atp.py` → read-only cross-echelon available-to-promise queries (`get_atp`, `get_cross_dock_atp`).
- `b2b_retail/auth.py` → actor parsing + cross-cutting permission policy; wraps every registered op with one pre-handler guard.
- `b2b_retail/vmi.py` → VMI configs, reported store consumption, and the trailing-7d-capped `vmi_replenish` reservation.
- `b2b_retail/outbox.py` → `EventOutbox` (append-only, gap-free `OutboxEvent` log), `OutboxService` (`get_outbox`, `ack_outbox`, `get_settlement`), settlement derivation.
- `b2b_retail/system.py` → composition root wiring collaborators and the op registry.

## Operation Index

| op | owner |
| --- | --- |
| `set_supplier_credit`, `get_supplier_credit` | `credit.CreditService` |
| `register_supplier`, `register_dc`, `register_store`, `register_sku` | `master_data.MasterData` |
| `register_vendor_pack` | `master_data.MasterData` |
| `convert_uom`, `get_entity`, `set_store_dc_affinity` | `master_data.MasterData` |
| `set_sku_order_rules` | `order_rules.OrderRules` |
| `stock_in`, `stock_out`, `get_balance`, `export_ledger` | `ledger.LedgerService` |
| `inject_balance_drift`, `reconcile_sku`, `rebuild_projection` | `reconciliation.ReconciliationService` |
| `submit_po`, `get_po` | `replenishment.ReplenishmentService` |
| `cancel_po`, `amend_po` | `cancellation.CancellationService` |
| `set_clock`, `get_clock`, `advance_clock` | `clock_ops.ClockService` |
| `create_supplier_po`, `acknowledge_supplier_po`, `receive_supplier_goods` | `inbound.InboundService` |
| `receive_cross_dock` | `cross_dock.CrossDockService` |
| `ingest_wms_dispatch` | `wms.WmsDispatchService` |
| `ingest_store_receipt`, `record_store_discrepancy_receipt` | `store_receipts.StoreReceiptService` |
| `create_rma`, `dispose_rma` | `rma.RmaService` |
| `initiate_dc_transfer`, `complete_dc_transfer`, `get_transfer` | `transfers.InterDcTransferService` |
| `allocate_fair_share`, `release_allocation` | `fair_share.FairShareService` |
| `receive_lot`, `reserve_fefo_po`, `quarantine_expired_lots` | `lots.LotService` |
| `get_atp`, `get_cross_dock_atp` | `atp.AtpService` |
| `set_vmi_config`, `report_store_consumption`, `vmi_replenish` | `vmi.VmiService` |
| `get_outbox`, `ack_outbox`, `get_settlement` | `outbox.OutboxService` |

Every registered op passes through `auth.Authorizer.guard` (single permission layer); read-only
ops (`convert_uom`, `get_entity`, `get_balance`, `export_ledger`, `get_po`, `get_transfer`, `get_atp`,
`get_cross_dock_atp`, `get_clock`, `get_supplier_credit`, `get_outbox`, `get_settlement`) ignore the
`actor` field entirely, while `ack_outbox` falls under the default deny and needs `ADMIN`/`SYSTEM`.

## Core Invariants & Key Decisions

- Strict integral values: `type(value) is int` only (`bool`/`float`/`str`/`None` rejected); all
  quantities are stored in integral `EACH`. Flags such as `allow_split` are strict `bool`.
- Store credit is enforced per `(store_id, supplier_id)` bucket (`credit.CreditBook`): a bucket's
  limit is the store's registered `credit_limit` until `set_supplier_credit` overrides it (override
  never touches usage or other suppliers); `get_supplier_credit` reports the effective limit,
  `credit_used`, and `available_credit = credit_limit - credit_used`. A PO line's supplier is its
  own `supplier_id` when provided, else the SKU's default supplier; every reservation
  (`submit_po`, `reserve_fefo_po`, `receive_cross_dock`, `vmi_replenish`) charges the buckets of
  the lines it reserves (multi-supplier POs sum cost per supplier and check every bucket's headroom
  before charging any; `allow_split` charges only the immediate portion), and every refund
  (`cancel_po`, `amend_po`, expiry, `dispose_rma`) refunds the exact bucket(s) originally charged,
  each floored at `0`. `PurchaseOrder.supplier_quantities` records the
  `(sku_id, supplier_id, quantity_each)` breakdown behind the PO (its `lines` stay one line per
  SKU, whatever the suppliers), so `charged_by_supplier()` = `quantity * unit_price` per bucket;
  `dispose_rma` refunds the SKU-default supplier bucket and reports `store_credit_used` as the sum
  of `credit_used` across all suppliers of the store.
- UOM conversion (`master_data.MasterData.to_each`) is the single source of truth for EACH math;
  pack sizes resolve via `pack_sizes(sku_id, supplier_id)` — default SKU pack when `supplier_id` is
  omitted, otherwise the registered vendor pack (unlinked pairs reject with `SKU_SUPPLIER_MISMATCH`).
- Order rules (`order_rules.OrderRules`): `order_multiple_each` (default 1) constrains aggregated
  `submit_po` quantities, `reserve_fefo_po` quantities, and every `allocate_fair_share` request;
  fair-share rations whole multiples (`available // mult` units) and leaves any remainder `< mult`
  in `DC:<id>:AVAILABLE`. `allow_split` floors each immediate quantity to a multiple of the SKU's
  order multiple. MOQ per `(sku, supplier)` (default 1) and whole-supplier-case ordering are
  enforced in `create_supplier_po`.
- Bucket names (`ledger.py`): `EXTERNAL_VENDOR`, `DC:<id>:AVAILABLE`, `DC:<id>:RESERVED`,
  `DC:<id>:QUARANTINE`, `DC:<id>:INBOUND_DOCK`, `DC:<id>:OUTBOUND_STAGING`, `STORE:<id>:ON_HAND`,
  `VENDOR_CREDIT:<supplier>`, `OUTBOUND_CONSUMED`, `IN_TRANSIT`, `IN_TRANSIT_INTER_DC`,
  `LOSS:UNSELLABLE`, `LOSS:EXPIRED`. Every non-`EXTERNAL_VENDOR` source bucket must stay `>= 0`.
- Inter-DC transfers move EACH out of `DC:<from>:AVAILABLE` into `IN_TRANSIT_INTER_DC` and back into
  `DC:<to>:AVAILABLE` on completion; both endpoints must be unfrozen, and completion is once-only.
- Ledger history is append-only; `StockLedger.post` is the only writer of movements, while
  `adjust_materialized`/`overwrite_materialized` touch only the derived projection (drift / rebuild)
  and `replayed_balance` recomputes a bucket purely from movements.
- Drift (`reconcile_sku`) freezes the `(dc_id, sku_id)` location in `FreezeRegistry`; `rebuild_projection`
  restores both DC buckets from the ledger and lifts the freeze. Frozen locations reject `submit_po`
  lines atomically (`LOCATION_FROZEN`).
- Store DC affinity (`MasterData.set_store_dc_affinity`) drives `dc_id`-less routing: first non-frozen
  DC that can fulfill the whole order (all-or-nothing), or the non-frozen DC maximizing immediately
  fulfillable `Each` (tie-break by priority order) when `allow_split=True`.
- `allow_split` splits partially available orders into `"<po_id>-A"` (RESERVED, immediate, charged) and
  `"<po_id>-B"` (BACKORDERED, rest, zero movement/credit) under a `SPLIT` root PO; credit is always
  checked against the full order (per touched supplier) before any effect, and only the immediate
  portion is charged per supplier.
- Mutations are pre-validated then applied so failures leave zero state changes (PO, credit, GRN).
- Fair-share allocation (`fair_share.py`) is integral-EACH only: full grant when the pool covers all
  requests, otherwise iterative `(pool * weight) // active_weight_sum` floors capped at each store's
  remaining need, then leftover single EACH to `(-tier_weight, store_id)` order.
- PO status transitions live only in `PurchaseOrderBook.transition`.
- All state is instantiated inside `create_system()`; no module-level mutable state.
- WMS dispatch replays the original success response for repeated `event_id`/`idempotency_key`;
  failures are never cached. Dispatch records the PO's `shipment_id` so a later store receipt can
  be matched against it.
- Store receipts are order-independent: after a dispatch (`DISPATCHED`) they move `IN_TRANSIT` →
  `STORE:<id>:ON_HAND` and end `DELIVERED`; before a dispatch (`RESERVED`) they park the PO in
  `RECEIPT_PENDING_DISPATCH` (recording the pending `shipment_id`) with zero ledger movements, and a
  matching dispatch then posts both legs (`RESERVED` → `IN_TRANSIT` → store on-hand) and ends
  `DELIVERED`. Both paths converge on identical balances and never overdraw `IN_TRANSIT`.
- Discrepancy receipts conserve units: `shipped = good + damaged + short`, `loss = damaged + short`;
  good units go to store on-hand, loss to `LOSS:UNSELLABLE`, each movement only when `> 0`.
- RMA moves store on-hand into `DC:<id>:QUARANTINE`; disposal either restocks to
  `DC:<id>:AVAILABLE` (requires an unfrozen location) or returns to `VENDOR_CREDIT:<supplier>`,
  and reverses `total_credit` from the SKU-default supplier's `(store_id, supplier_id)` credit
  bucket (floored at `0`); `store_credit_used` reports that store's usage summed over all
  suppliers.
- Dates are strict 10-character `YYYY-MM-DD` calendar dates (`validation.parse_iso_date`). A lot is
  expired on `as_of` iff `expiry_date <= as_of`, eligible for reservation iff `expiry_date > as_of`.
- Lots (`lots.py`): `receive_lot` posts `EXTERNAL_VENDOR` → `DC:<id>:AVAILABLE`; FEFO reservation
  consumes eligible lots by `(expiry_date, lot_id)` and moves each allocation
  `AVAILABLE` → `RESERVED`, recharching store credit and storing a `RESERVED` PO line;
  `quarantine_expired_lots` moves expired lot stock to the `LOSS:EXPIRED` bucket. All three
  pre-validate so failures leave zero lot, ledger, credit, or PO changes.
- `get_atp` is read-only: ledger `AVAILABLE`/`RESERVED` balances (minus expired lot stock when
  `as_of_date` is given) plus open supplier-PO remainder, inbound `IN_TRANSIT` transfers, and
  backordered PO lines: `net_atp_each = available + inbound_po + in_transit_in - backordered`.
  Query accessors (`InboundService.inbound_remaining_each`, `InterDcTransferService.in_transit_in_each`,
  `PurchaseOrderBook.backordered_each`, `LotBook.lots_at`) are the only read paths it uses.
  `get_cross_dock_atp` (explicit or clock-defaulted `as_of_date`) reuses the same `_available_each` and
  `_net_atp_each` helpers and reports `INBOUND_DOCK` / `OUTBOUND_STAGING` balances; staged stock is
  excluded from `net_atp_each`.
- Cross-docking (`cross_dock.py`): `receive_cross_dock` posts `EXTERNAL_VENDOR` →
  `DC:<id>:INBOUND_DOCK` → `DC:<id>:OUTBOUND_STAGING` (never `DC:<id>:AVAILABLE`), advances the SPO
  receipt via `InboundService.apply_receipt`, claims the GRN via `InboundService.register_grn`
  (shared GRN namespace with `receive_supplier_goods`), and charges the target line's supplier
  `(store_id, supplier_id)` credit bucket at the target PO's `unit_price` cost basis. A full
  cross-dock moves the target PO `BACKORDERED` → `STAGED`; a partial
  one adds `"<target>-CD-<n>"` (STAGED, `n` counted per target PO), shrinks the target line, and keeps
  the target `BACKORDERED` with `total_cost = remaining * unit_price` only when it was previously
  `> 0`. Everything is pre-validated, so failures leave zero ledger/credit/SPO/PO changes.
- `ingest_wms_dispatch` accepts `STAGED` POs by moving lines `DC:<id>:OUTBOUND_STAGING` →
  `IN_TRANSIT` and ending `DISPATCHED`; the response shape and the `event_id`/`idempotency_key`
  replay rules are shared with the `RESERVED` path. New events targeting a `CANCELLED`/`EXPIRED`
  PO are rejected (cached replays still return the original success).
- Release semantics live only in `releases.ReleaseService`: a `RESERVED` PO returns
  `DC:<id>:RESERVED` stock (plus any FEFO lot allocations via `LotBook.release_reservation`) to
  `AVAILABLE` and refunds the exact `(store_id, supplier_id)` buckets from `PurchaseOrder.supplier_quantities`
  (each floored at `0`); a `STAGED` PO returns `DC:<id>:OUTBOUND_STAGING` stock the same way; a
  `BACKORDERED` PO moves nothing and refunds nothing. Cancellation, amendment, and expiry all go
  through it.
- `cancel_po` accepts only `RESERVED`/`STAGED`/`BACKORDERED`/`SPLIT`/`PARTIALLY_CANCELLED`;
  cancelling a split root cascade-cancels every live child atomically (rejecting the whole
  request when a child cannot be cancelled); cancelling a child rolls the root up to `CANCELLED`
  when all children are `CANCELLED`, `EXPIRED` when all are `EXPIRED`, else `PARTIALLY_CANCELLED`
  (`PurchaseOrderBook.rollup_parent_status`).
- `amend_po` is decrease-only on a `RESERVED`, non-FEFO, childless PO: existing SKU order is
  preserved, omitted SKUs drop to `0`, `order_multiple_each` still applies, and the amendment
  releases `delta` from `RESERVED` and refunds `delta * unit_price`.
- Business clock (`clock.BusinessClock`) is per-system and monotonic: `set_clock` sets or moves
  forward (never expires anything), `advance_clock` moves forward and expires due reservations.
  `ttl_days` (strict `int >= 1`, requires a set clock) stamps `expires_at` on the `RESERVED` PO
  (the `-A` child of a split) or fair-share allocation; expiry runs in `(expires_at, id)` order,
  marking POs `EXPIRED` and allocations `EXPIRED` with full release semantics.
- `as_of_date` remains authoritative when given; otherwise `reserve_fefo_po`,
  `quarantine_expired_lots`, and `get_cross_dock_atp` fall back to the business clock (rejecting
  when both are unset) and `get_atp` falls back to the clock or to its legacy no-filter behaviour.
- Actor permissions (`auth.py`) are the single source of truth and run **before** the owning
  handler, so a denied call leaves zero ledger, credit, or state effects. `actor` is
  `{"type": STORE|SUPPLIER|WMS|ADMIN|SYSTEM, "id": <non-empty str>}`; absent/`None` means
  `SYSTEM`. Malformed actors fail with `INVALID_ACTOR`; denials with `UNAUTHORIZED`.
  `STORE` is scoped to the target `store_id` (or the target PO's `store_id`), `SUPPLIER` to the
  request's or supplier PO's `supplier_id`, `WMS` is op-scoped only, and every unlisted mutating
  op (default deny) needs `ADMIN`/`SYSTEM`.
- VMI (`vmi.py`): `set_vmi_config` replaces the config keyed by `(supplier_id, store_id, sku_id)`
  (supplier must be the SKU's default or a registered vendor pack); `report_store_consumption`
  accumulates EACH per `(store_id, sku_id, day)`; `vmi_replenish` converts `quantity`/`unit` with
  the supplier's pack, caps at `max_replenish_each = (trailing_7d_each * cover_days) // 7` where
  `trailing_7d_each` sums `[as_of_date - 6 days, as_of_date]`, then (pre-validated, atomically)
  reserves `DC:<config.dc_id>:AVAILABLE` → `RESERVED`, charges `quantity_each * unit_price`
  credit, and stores a `RESERVED` PO in the shared `PurchaseOrderBook`.
- Event outbox (`outbox.EventOutbox`): one per system, the only writer of events, appending
  `{"seq", "event_type", "entity_id", "store_id", "dc_id", "sku_id", "quantity_each", "amount"}`
  with `seq = len(events) + 1` (1-based, gapless). Each owning service appends exactly one event
  per successful transition, after its state change and never on a failure or an idempotent
  replay: `PO_RESERVED` (`submit_po` immediate portion — the `-A` child when split —,
  `reserve_fefo_po`, `vmi_replenish`), `PO_STAGED` (`receive_cross_dock`), `PO_CANCELLED` (one per
  leaf actually cancelled), `PO_AMENDED`, `PO_EXPIRED`, `PO_DISPATCHED`, `GOODS_RECEIVED`
  (`ingest_store_receipt` reaching `DELIVERED`), `DISCREPANCY_RECORDED` (loss = `damaged + short`,
  `amount = loss * unit_price`), `RMA_CREATED`, `RMA_DISPOSED`, `SPO_RECEIVED` (`amount = 0`).
  `sku_id` is the event's single SKU, or `None` when it spans several; `PO_*` events carry the
  PO's `store_id`/`dc_id`. `acked_seq` only ever grows and must satisfy
  `acked_seq <= seq <= last_seq`; `get_settlement` is derived purely from the store's events
  (`dispatched_cost - rma_credits - discrepancy_credits`), summing `PO_DISPATCHED`,
  `RMA_DISPOSED`, and `DISCREPANCY_RECORDED` amounts.
