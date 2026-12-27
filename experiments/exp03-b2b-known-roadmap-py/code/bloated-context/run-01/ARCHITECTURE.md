# Architecture — b2b_retail

Single-process, in-memory B2B retail library. Entry point: `b2b_retail.create_system().handle(request)`.

## Module Map

| Path | Responsibility |
| --- | --- |
| `b2b_retail/__init__.py` | Re-exports `create_system` only. |
| `b2b_retail/creator.py` | Composition root: builds state, the operation registry, and the authorization guard of every handler. |
| `b2b_retail/routing.py` | `SystemFacade`: dispatch registry plus the single error boundary. |
| `b2b_retail/permissions.py` | Actor resolution (`Actor`, `resolve_actor`), the single operation permission table (`PERMISSION_RULES`), `authorize`, and the `guard` handler wrapper. |
| `b2b_retail/responses.py` | `ok`/`err` envelope builders and `DomainError`. |
| `b2b_retail/validation.py` | Strict int / non-zero int / bool / non-empty string / choice / ISO calendar date validators. |
| `b2b_retail/clock.py` | `BusinessClock` (monotonic business date) plus `resolve_ttl_expiry`, `resolve_as_of_date`, `date_after`. |
| `b2b_retail/lookups.py` | Identifier validation, registered-entity and PO lookups, and the single reconciliation freeze guard. |
| `b2b_retail/credit.py` | Per `(store_id, supplier_id)` store credit: `CreditBucket` / `CreditTerms` value objects, `CreditBuckets` registry, effective limit, headroom guard, charging, and exact per-supplier refunds. |
| `b2b_retail/uom.py` | Authoritative EACH/CASE/PALLET → EACH conversion. |
| `b2b_retail/vendor_packs.py` | Vendor pack registry helpers: pack resolution, supplier linkage checks, and supplier-aware quantity conversion. |
| `b2b_retail/ordering.py` | Order-multiple, MOQ, and supplier whole-case rules plus whole-multiple immediate-quantity alignment. |
| `b2b_retail/ledger.py` | Append-only movement ledger, bucket names (incl. `IN_TRANSIT_INTER_DC`, `LOSS:UNSELLABLE`, `DC:<dc>:INBOUND_DOCK`, `DC:<dc>:OUTBOUND_STAGING`) and builders, replay balance derivation. |
| `b2b_retail/idempotency.py` | `IdempotencyCache`: success payloads stored under both event id and idempotency key. |
| `b2b_retail/receipts.py` | `ShipmentRepository` (dispatched and pending-receipt shipment links) and `DiscrepancyReceiptRepository`. |
| `b2b_retail/rma.py` | RMA domain: statuses, frozen `RmaRecord`, and `RmaRepository`. |
| `b2b_retail/po_transit.py` | Shared PO transit legs (`DC:RESERVED` or `DC:OUTBOUND_STAGING` -> `IN_TRANSIT` -> `STORE:ON_HAND`) and their balance guards. |
| `b2b_retail/supplier_po.py` | Supplier PO statuses plus the shared receivable guard and over-receipt plan used by dock receiving and cross-docking. |
| `b2b_retail/cross_dock.py` | Cross-dock policy: backordered target matching, staged child PO ids, remainder quantities, and remainder cost math. |
| `b2b_retail/projection.py` | Materialized balance projection (ledger replay + drift offsets). |
| `b2b_retail/po.py` | PO value objects (`PoInput`, `PoDraft`, `PoAllocation`, `DraftSpec`) and pure quantity math. |
| `b2b_retail/po_lines.py` | Shared PO line parsing, vendor-pack conversion, first-seen aggregation, supplier attribution, and order-multiple enforcement. |
| `b2b_retail/po_reservations.py` | Per-system reservation metadata (expiry date, FEFO lot allocations) kept outside the public PO payload. |
| `b2b_retail/po_hierarchy.py` | Split-root parent lookup and child-status roll-up of `SPLIT` / `PARTIALLY_CANCELLED` roots. |
| `b2b_retail/reservation_release.py` | Single owner of release semantics: source bucket per PO status, FEFO lot restoration, floored credit refund, allocation stock release. |
| `b2b_retail/expiry.py` | Due-reservation collection and deterministic `(expires_at, id)` expiry application. |
| `b2b_retail/po_fulfillment.py` | Stock and credit effects of `submit_po`: all-or-nothing and split fulfilment. |
| `b2b_retail/dc_routing.py` | Affinity ordered DC eligibility and selection policy. |
| `b2b_retail/fair_share.py` | Pure tier-weighted fair-share rationing (`TIER_WEIGHTS`, `AllocationRequest`, `AllocationGrant`, `allocate`). |
| `b2b_retail/lots.py` | Lot domain: `LOSS_EXPIRED_BUCKET`, frozen `LotSeed`/`LotTarget`/`LotView`/`LotAllocation`, `Lot` entity, plus pure expiry and FEFO policy (`fefo_key`, `eligible_lots`, `expired_available_each`, `plan_fefo`). |
| `b2b_retail/atp.py` | Pure available-to-promise synthesis: `AtpPosition` plus inbound PO, in-transit transfer, and backorder summations. |
| `b2b_retail/repositories.py` | Per-system `TransferRepository`, `AllocationRepository`, and `LotRepository` record stores. |
| `b2b_retail/state.py` | Per-system in-memory repositories (master data, POs, shipments, discrepancy receipts, RMAs, transfers, allocations, lots, VMI configs and consumption, PO reservation metadata), PO unit prices, idempotency caches, `state.credit` (`CreditBuckets`), vendor packs, order rules, the business clock, plus freeze and affinity registries. |
| `b2b_retail/vmi.py` | Vendor-managed inventory policy and storage: frozen `VmiConfig`, `window_start`, `max_replenish_each`, and `VmiRepository`. |
| `b2b_retail/outbox.py` | Append-only gap-free event outbox: event type constants, frozen `EventQuantum`/`EventDraft`/`OutboxEvent`/`PageWindow`/`SettlementSummary`, `EventOutbox` (sequence assignment, paging, ack cursor), `record_po_event` plus the pure settlement fold `summarize_settlement`. |
| `b2b_retail/ops/master_data.py` | `register_*`, `convert_uom`, `get_entity`. |
| `b2b_retail/ops/trade_rules.py` | `register_vendor_pack`, `set_sku_order_rules`. |
| `b2b_retail/ops/ledger_ops.py` | `stock_in`, `stock_out`, `get_balance`, `export_ledger`. |
| `b2b_retail/ops/replenishment.py` | `submit_po` intake/routing/freeze guard, `get_po`. |
| `b2b_retail/ops/cancellation.py` | `cancel_po`: pre-dispatch cancellation with atomic split-root cascades. |
| `b2b_retail/ops/amendment.py` | `amend_po`: decrease-only amendment with stock and credit release. |
| `b2b_retail/ops/allocation_release.py` | `release_allocation`: explicit release of an active fair-share allocation. |
| `b2b_retail/ops/clock_ops.py` | `set_clock`, `get_clock`, `advance_clock`. |
| `b2b_retail/ops/affinity.py` | `set_store_dc_affinity`. |
| `b2b_retail/ops/reconciliation.py` | `inject_balance_drift`, `reconcile_sku`, `rebuild_projection`. |
| `b2b_retail/ops/inbound.py` | `create_supplier_po`, `acknowledge_supplier_po`, `receive_supplier_goods`. |
| `b2b_retail/ops/cross_dock_ops.py` | `receive_cross_dock` (direct dock-to-staging receipt for a backordered store PO). |
| `b2b_retail/ops/wms.py` | `ingest_wms_dispatch` (reserved, staged, and out-of-order pending-receipt dispatch). |
| `b2b_retail/ops/store_receipts.py` | `ingest_store_receipt` (normal and out-of-order arrival). |
| `b2b_retail/ops/discrepancies.py` | `record_store_discrepancy_receipt`. |
| `b2b_retail/ops/rma_ops.py` | `create_rma`, `dispose_rma`. |
| `b2b_retail/ops/transfers.py` | `initiate_dc_transfer`, `complete_dc_transfer`, `get_transfer`. |
| `b2b_retail/ops/allocation.py` | `allocate_fair_share`. |
| `b2b_retail/ops/lot_ops.py` | `receive_lot`, `quarantine_expired_lots` plus the shared lot position lookup. |
| `b2b_retail/ops/fefo.py` | `reserve_fefo_po`. |
| `b2b_retail/ops/atp_ops.py` | `get_atp`, `get_cross_dock_atp`, plus the shared position lookup. |
| `b2b_retail/ops/vmi_ops.py` | `set_vmi_config`, `report_store_consumption`, `vmi_replenish` (trailing 7-day consumption cap). |
| `b2b_retail/ops/credit_ops.py` | `set_supplier_credit`, `get_supplier_credit`. |
| `b2b_retail/ops/outbox_ops.py` | `get_outbox` (cursor paging), `ack_outbox` (acknowledgement cursor), `get_settlement` (per-store settlement fold). |

## Dependency Graph (summary)

`ops/*` → `uom`, `lookups`, `ledger`, `projection`, `po`, `po_lines`, `po_fulfillment`, `po_hierarchy`, `reservation_release`, `expiry`, `clock`, `dc_routing`, `fair_share`, `lots`, `atp`, `po_transit`, `rma`, `credit`, `state`, `validation`, `responses`, `vendor_packs`, `ordering`, `repositories`
`po_fulfillment` → `po`, `po_reservations`, `credit`, `ledger`, `state`, `responses`; `dc_routing` → `po`, `ledger`, `state`, `responses`; `po`, `dc_routing`, `vendor_packs` → `ordering`/`uom`; `ordering`, `vendor_packs` → `state`, `responses`
`ops/fefo` → `ops/lot_ops` (shared lot position lookup); `ops/lot_ops`, `ops/atp_ops` → `lots`, `atp`, `clock`
`ops/wms`, `ops/store_receipts` → `po_transit` (shared transit legs); `ops/rma_ops` → `rma`, `credit`
`ops/inbound`, `ops/cross_dock_ops` → `supplier_po` (shared supplier PO statuses and over-receipt rule); `ops/cross_dock_ops` → `cross_dock`, `credit` (shared credit guard and charge); `ops/wms` → `cross_dock` (staged status constant)
`ops/cancellation`, `ops/amendment`, `ops/allocation_release`, `ops/clock_ops`, `ops/wms`, `ops/store_receipts` → `reservation_release` (single release semantics) and `po_hierarchy` / `expiry` as applicable
`atp` → `supplier_po` (inbound supplier PO statuses); `cross_dock` → `po` (staged child draft)
`state` → `ledger`, `projection`, `repositories`, `po_reservations`, `clock`, `idempotency`, `receipts`, `rma`, `vmi`, `credit`, `responses`; `po_reservations`, `repositories` → `lots`; `projection` → `ledger`; `ledger` → `responses`; `clock` → `validation`, `responses`
`po_transit` → `ledger`, `state`; `idempotency`, `receipts` → stdlib only; `rma` → `responses`; `credit` → `responses` only (its `SystemState` annotation is typing-only, which keeps `state` → `credit` acyclic)
`lots`, `po`, `fair_share`, `atp` → `responses`/`lots`/`ordering`/stdlib only; `po_lines` → `credit`, `lookups`, `ordering`, `po`, `state`, `vendor_packs`; `reservation_release`, `po_hierarchy`, `expiry` → `state`, `ledger`, `lookups`, `credit`
`po_fulfillment`, `ops/fefo`, `ops/vmi_ops`, `ops/cross_dock_ops`, `ops/discrepancies`, `ops/rma_ops`, `ops/inbound`, `ops/wms`, `ops/store_receipts`, `ops/cancellation`, `ops/amendment`, `expiry` → `outbox` (event emission);
`ops/outbox_ops` → `outbox`, `lookups`, `validation`, `responses`, `state`; `outbox` → stdlib only (its `SystemState` annotation is typing-only, which keeps `state` → `outbox` acyclic)
`permissions` → `lookups`, `state`, `validation`, `responses`; `ops/vmi_ops`, `ops/credit_ops` → `credit`, `vmi`, `vendor_packs`, `ordering`, `po_fulfillment`, `po`, `ledger`, `clock`, `lookups`, `state`, `validation`, `responses`; `vmi` → stdlib only; `creator` → `ops/*`, `permissions`, `routing`, `state` (acyclic).

## Operation Index

| op | Owning function |
| --- | --- |
| `register_supplier` | `ops/master_data.py:register_supplier` |
| `register_dc` | `ops/master_data.py:register_dc` |
| `register_store` | `ops/master_data.py:register_store` |
| `register_sku` | `ops/master_data.py:register_sku` |
| `register_vendor_pack` | `ops/trade_rules.py:register_vendor_pack` |
| `set_sku_order_rules` | `ops/trade_rules.py:set_sku_order_rules` |
| `convert_uom` | `ops/master_data.py:convert_uom` |
| `get_entity` | `ops/master_data.py:get_entity` |
| `stock_in` | `ops/ledger_ops.py:stock_in` |
| `stock_out` | `ops/ledger_ops.py:stock_out` |
| `get_balance` | `ops/ledger_ops.py:get_balance` |
| `export_ledger` | `ops/ledger_ops.py:export_ledger` |
| `submit_po` | `ops/replenishment.py:submit_po` |
| `get_po` | `ops/replenishment.py:get_po` |
| `cancel_po` | `ops/cancellation.py:cancel_po` |
| `amend_po` | `ops/amendment.py:amend_po` |
| `release_allocation` | `ops/allocation_release.py:release_allocation` |
| `set_clock` | `ops/clock_ops.py:set_clock` |
| `get_clock` | `ops/clock_ops.py:get_clock` |
| `advance_clock` | `ops/clock_ops.py:advance_clock` |
| `set_store_dc_affinity` | `ops/affinity.py:set_store_dc_affinity` |
| `inject_balance_drift` | `ops/reconciliation.py:inject_balance_drift` |
| `reconcile_sku` | `ops/reconciliation.py:reconcile_sku` |
| `rebuild_projection` | `ops/reconciliation.py:rebuild_projection` |
| `create_supplier_po` | `ops/inbound.py:create_supplier_po` |
| `acknowledge_supplier_po` | `ops/inbound.py:acknowledge_supplier_po` |
| `receive_supplier_goods` | `ops/inbound.py:receive_supplier_goods` |
| `receive_cross_dock` | `ops/cross_dock_ops.py:receive_cross_dock` |
| `ingest_wms_dispatch` | `ops/wms.py:ingest_wms_dispatch` |
| `ingest_store_receipt` | `ops/store_receipts.py:ingest_store_receipt` |
| `record_store_discrepancy_receipt` | `ops/discrepancies.py:record_store_discrepancy_receipt` |
| `create_rma` | `ops/rma_ops.py:create_rma` |
| `dispose_rma` | `ops/rma_ops.py:dispose_rma` |
| `initiate_dc_transfer` | `ops/transfers.py:initiate_dc_transfer` |
| `complete_dc_transfer` | `ops/transfers.py:complete_dc_transfer` |
| `get_transfer` | `ops/transfers.py:get_transfer` |
| `allocate_fair_share` | `ops/allocation.py:allocate_fair_share` |
| `receive_lot` | `ops/lot_ops.py:receive_lot` |
| `reserve_fefo_po` | `ops/fefo.py:reserve_fefo_po` |
| `quarantine_expired_lots` | `ops/lot_ops.py:quarantine_expired_lots` |
| `get_atp` | `ops/atp_ops.py:get_atp` |
| `get_cross_dock_atp` | `ops/atp_ops.py:get_cross_dock_atp` |
| `set_vmi_config` | `ops/vmi_ops.py:set_vmi_config` |
| `report_store_consumption` | `ops/vmi_ops.py:report_store_consumption` |
| `vmi_replenish` | `ops/vmi_ops.py:vmi_replenish` |
| `set_supplier_credit` | `ops/credit_ops.py:set_supplier_credit` |
| `get_supplier_credit` | `ops/credit_ops.py:get_supplier_credit` |
| `get_outbox` | `ops/outbox_ops.py:get_outbox` |
| `ack_outbox` | `ops/outbox_ops.py:ack_outbox` |
| `get_settlement` | `ops/outbox_ops.py:get_settlement` |

## Core Invariants & Key Decisions

- Every quantity is a strict `int` (`type(v) is int`) validated by `validation.require_int`; converted to EACH via `uom.to_each` before touching the ledger. `allow_split` is validated with `validation.require_bool`.
- Vendor packs are registered per `(sku_id, supplier_id)` through `ops/trade_rules.register_vendor_pack`; the SKU's default `supplier_id` counts as an existing configuration, so it cannot be re-registered. The pack resolution contract lives in `vendor_packs.resolve_pack`: an omitted/`None` `supplier_id` uses the SKU default pack, while any provided `supplier_id` must be the default supplier or hold a registered vendor pack (otherwise `VENDOR_PACK_NOT_FOUND`). `convert_uom`, `submit_po` lines, `receive_lot`, `create_supplier_po`, and `receive_supplier_goods` (via the supplier PO's supplier) all convert through this single module.
- Order rules live in `SystemState` (`_order_multiples` defaulting to `1`, `_supplier_moqs` defaulting to `1`) and are read/enforced only through `ordering.py`: `immediate_each` floors reservable stock to a whole multiple, `require_order_multiple` guards `submit_po` aggregated lines, `reserve_fefo_po`, and every `allocate_fair_share` store request, `require_minimum_order` and `require_whole_supplier_cases` guard `create_supplier_po`.
- Supplier PO creation enforces both the configured `(sku_id, supplier_id)` MOQ and whole supplier cases of that supplier's pack (`ordered_each >= moq_each` and `ordered_each % units_per_case == 0`), validating before any state write.
- Split POs and affinity routing align to the order multiple: `plan_allocation` and `dc_routing.fulfillable_each` both use `ordering.immediate_each`, so the immediate quantity is `(min(max(0, available), requested) // mult) * mult` and the remainder is backordered.
- Fair-share rationing stays a pure whole-unit policy: `ops/allocation` divides the pool and every store request by the SKU order multiple, runs `fair_share.allocate` on whole multiples, and scales the grants back, so each `allocated_each` is a whole multiple and any leftover `< mult` remains in `DC:<dc>:AVAILABLE`.
- Ledger history is append-only; replayed balances are always derived by folding movements, never stored.
- The materialized projection equals ledger replay plus an explicit per-`(bucket, sku_id)` drift offset; `inject_balance_drift` only moves the offset, `get_balance` and availability checks always read the ledger replay.
- Reconciliation divergence freezes `(dc_id, sku_id)`; frozen pairs block `submit_po` at that DC and are skipped by affinity routing until `rebuild_projection` restores the projection and lifts the freeze. One shared guard, `lookups.require_unfrozen_position`, rejects stock operations at frozen positions (transfers, allocations, lot receipts, FEFO reservations, RMA restock).
- `submit_po` resolves the DC from `dc_id` when given, otherwise from the store's `dc_priority`: first non-frozen DC with full coverage (all-or-nothing) or the non-frozen DC with the largest immediately fulfillable EACH (split, ties by priority order).
- Split fulfilment: `po_id` root with `status="SPLIT"`, `children=["<po_id>-A", "<po_id>-B"]`, `total_cost` equal to the immediate cost; child `-A` is `RESERVED` (reserves stock, charges immediate cost), child `-B` is `BACKORDERED` (cost `backorder_each * unit_price`, no ledger or credit effect). Full availability yields one `RESERVED` PO; zero availability yields one `BACKORDERED` PO with `total_cost=0`.
- Internal movements (PO reservation, GRN receipt, WMS dispatch) use generated unique ids derived from a business base id, so child POs of a split reserve under their own `PO:<child_id>:<sku>` base id.
- Multi-line operations validate everything first (freeze, credit, availability, id uniqueness) and only then mutate state, guaranteeing atomicity.
- Store credit is enforced **per `(store_id, supplier_id)` bucket** and lives only in `credit.py` / `state.credit` (`CreditBuckets`), so `get_entity("store", ...)` still echoes exactly the registration payload. A bucket's effective limit is the store's registered `credit_limit` until `set_supplier_credit` overrides it (`credit.effective_limit`); overrides never touch other suppliers or committed credit.
- A PO line's supplier is its `supplier_id` when provided, otherwise the SKU default supplier (`credit.resolve_supplier_id`, applied once in `po_lines.parse_lines`); repeated SKUs merge into their first-seen line and keep the first-seen supplier. Every reservation path builds `credit.CreditTerms` per charged line, so `submit_po` (both strategies), `reserve_fefo_po` (SKU default supplier), `vmi_replenish` (VMI supplier), and `receive_cross_dock` (supplier PO supplier) charge the matching bucket through the single `credit.require_headroom` guard plus `credit.charge_credit`.
- Multi-line POs sum cost separately per supplier: `credit.require_headroom` checks every touched bucket before any bucket is charged (`allow_split` checks the full requested cost per supplier and charges only the immediately reserved portion). `CreditBuckets` records, per PO, the charged supplier of each SKU and the amount still committed per supplier, so every refund path (`cancel_po`, `amend_po`, clock expiry, `dispose_rma`) refunds the exact buckets through the single `credit.refund_credit` (floored at `0` per bucket) and reports the amount actually released. `dispose_rma` refunds the SKU default supplier bucket and reports `store_credit_used` as the sum of `credit_used` across every supplier of the store (`credit.store_credit_used`).
- Successful dispatch responses are cached under both `event_id` and `idempotency_key`; failures are never cached.
- Store receipts are idempotent in a dedicated `IdempotencyCache` (`state.receipt_idempotency`), separate from the dispatch cache: a replay of a succeeded receipt (by `event_id` or `idempotency_key`) returns the original payload with zero ledger movements, and only successful calls are cached.
- PO transit legs live in `po_transit`: dispatch moves each line `DC:<dc>:RESERVED` → `IN_TRANSIT` (base id `WMS:<event_id>:<sku>`) and receipt moves each line `IN_TRANSIT` → `STORE:<store>:ON_HAND` (base id `RCPT:<event_id>:<sku>`). Arrival order never changes final balances: a receipt for a `RESERVED` PO records a pending receipt and moves the PO to `RECEIPT_PENDING_DISPATCH` without touching the ledger, and the matching dispatch then posts both legs and marks the PO `DELIVERED`. Shipment mismatches are rejected before any movement.
- `record_store_discrepancy_receipt` conserves shipped units: `good_each` lands in `STORE:<store>:ON_HAND`, `loss_each = damaged_each + short_each` lands in `LOSS:UNSELLABLE`, zero-quantity legs are skipped, and the PO closes as `DELIVERED_WITH_DISCREPANCY` when units were lost, otherwise `DELIVERED`.
- RMAs move `quantity_each` from `STORE:<store>:ON_HAND` to `DC:<dc>:QUARANTINE` and record `total_credit = quantity_each * unit_credit`; `dispose_rma` moves quarantine to `DC:<dc>:AVAILABLE` (`RESTOCK`, freeze-guarded) or `VENDOR_CREDIT:<supplier_id>` (`RETURN_TO_VENDOR`) and reverses the credit of the `(store_id, supplier_id)` bucket of the SKU default supplier with `credit.refund_credit` (floored at `0`), reporting `store_credit_used` as the sum of committed credit across every supplier of the store. Duplicate disposal is rejected (`INVALID_STATUS`).
- Inter-DC transfers move stock `DC:<from>:AVAILABLE` → `IN_TRANSIT_INTER_DC` on initiation and `IN_TRANSIT_INTER_DC` → `DC:<to>:AVAILABLE` on completion; both `(from_dc_id, sku_id)` and `(to_dc_id, sku_id)` are freeze-guarded, and duplicate completion is rejected (`INVALID_STATUS`).
- Fair-share rationing lives only in `fair_share.allocate`: full grant when the pool covers every request, otherwise whole-unit weighted rounds (`(remaining_pool * weight) // active_weight_sum`, capped at remaining need) followed by leftover single units handed out by `(-tier_weight, store_id)`. `allocate_fair_share` runs it on whole order multiples and reserves granted units from `DC:<dc>:AVAILABLE` to `DC:<dc>:RESERVED` in request order after all validation.
- Transfer, allocation, lot, shipment, discrepancy receipt, and RMA records live in repositories owned by `SystemState` (`transfers`, `allocations`, `lots`, `shipments`, `discrepancies`, `rmas`), so each system instance starts empty.
- Dates are validated only by `validation.require_iso_date`: strict ten-character `YYYY-MM-DD`, shape plus real calendar day. A lot is expired when `expiry_date <= as_of_date` and eligible when `expiry_date > as_of_date`; both rules live in `lots.py` (`LotView.is_expired_on`, `eligible_lots`, `expired_available_each`).
- Lot stock is the only stock FEFO reservation may consume: `plan_fefo` orders eligible lots by `(expiry_date, lot_id)`, returns `None` when coverage is short, and the operation rejects with `INSUFFICIENT_STOCK` before any mutation. Untracked `DC:<dc>:AVAILABLE` stock and expired lots are never reserved.
- `reserve_fefo_po` validates the whole request (ids, freeze, credit via `credit.require_headroom` on the SKU default supplier bucket, eligible lot coverage) first, then mutates: one `FEFO:<po_id>:<lot_id>` movement `DC:<dc>:AVAILABLE` → `DC:<dc>:RESERVED` per consumed lot, lot counters moved available → reserved, credit charged once to the SKU default supplier bucket, and a `RESERVED` PO stored through `po.build_draft` so `get_po` and `ingest_wms_dispatch` work unchanged.
- `receive_lot` registers the lot before crediting `EXTERNAL_VENDOR` → `DC:<dc>:AVAILABLE` with base id `LOT:<lot_id>`; `quarantine_expired_lots` moves each expired lot's remaining available EACH into `LOSS:EXPIRED` (base id `QUARANTINE:<lot_id>`), zeroing available and growing `expired_each`, and reports lots sorted by `lot_id`.
- `get_atp` is strictly read-only: available and reserved come from the materialized projection (drift included) with expired lot stock subtracted when a date applies, inbound supplier POs (statuses `CREATED`/`ACKNOWLEDGED`/`PARTIALLY_RECEIVED`) count `ordered_each - received_each`, in-transit transfers count `to_dc_id` transfers in `IN_TRANSIT`, and backorders count every `BACKORDERED` PO at the DC (split roots are `SPLIT`, their `-B` child is the counted backorder). `as_of_date` is optional and defaults to the business clock when set; with an unset clock the query keeps its legacy unfiltered behavior.
- Lot positions live in `LotRepository` owned by `SystemState`; callers only ever receive immutable `LotView` snapshots, and `Lot` owns its private counters.
- Cross-docking never touches `DC:<dc>:AVAILABLE`: `receive_cross_dock` posts exactly two movements (`EXTERNAL_VENDOR` → `DC:<dc>:INBOUND_DOCK`, then `DC:<dc>:INBOUND_DOCK` → `DC:<dc>:OUTBOUND_STAGING`, base ids `XDOCK:<grn_id>:DOCK` and `XDOCK:<grn_id>:STAGE`), increments the supplier PO exactly like `receive_supplier_goods` (same GRN registry, same receivable statuses, same over-receipt rule via `supplier_po.plan_receipt`), and charges `quantity_each * target_po_unit_price` to the `(store_id, supplier PO supplier)` bucket under the staged PO id after all rules passed.
- A cross-dock target must be a `BACKORDERED` PO on the supplier PO's `(dc_id, sku_id)` with exactly one matching line, an unfrozen position, and `quantity_each <= line_each`. A full cross-dock moves the target PO to `STAGED` (`staged_po_id = target_po_id`, `remaining_backorder_each = 0`); a partial one stores a `STAGED` child `f"{target_po_id}-CD-{n}"` (`n` derived as the first free index over stored PO ids) with `total_cost = quantity_each * unit_price`, reduces the target line, and keeps the target `BACKORDERED` with `total_cost = remaining_each * unit_price` when it previously carried a positive cost (otherwise `0`).
- `ingest_wms_dispatch` accepts `STAGED` POs and moves each line `DC:<dc>:OUTBOUND_STAGING` → `IN_TRANSIT` before marking the PO `DISPATCHED`, reusing the same payload shape, shipment record, and event/idempotency dedup rules as a reserved dispatch.
- `get_cross_dock_atp` is read-only: `available_each` is the materialized `DC:<dc>:AVAILABLE` balance minus expired lot stock (`expiry_date <= as_of_date`), `staged_each` and `inbound_dock_each` are the materialized outbound staging and inbound dock balances, and `net_atp_each` reuses `AtpPosition.net_atp_each` (`available + inbound PO + in-transit in - backordered`), so staged stock never counts as supply. `as_of_date` defaults to the business clock and is rejected when neither is set.
- PO unit prices are tracked in `SystemState` (`save_po(po, unit_price)` / `po_unit_price`) instead of the public PO dictionary, so `get_po` keeps its documented shape while cross-docking can price a backordered PO (whose `total_cost` may be `0`).
- No module-level mutable state: all data lives on the `SystemState` created by `create_system()`.
- Release semantics live only in `reservation_release.py`: a `RESERVED` PO releases `DC:<dc>:RESERVED` and refunds its charged credit, a `STAGED` PO releases `DC:<dc>:OUTBOUND_STAGING` and refunds its charged credit, a `BACKORDERED` PO releases nothing at all (neither stock nor credit), FEFO lot allocations move `reserved_each -> available_each`, store credit is refunded per `(store, supplier)` bucket floored at `0` reporting the amount actually refunded, and an allocation releases each store's `allocated_each > 0`. Movement ids are prefixed by the action (`CANCEL:`, `AMEND:`, `EXPIRE:`, `ALLOC_RELEASE:`).
- Cancellation is pre-dispatch only (`RESERVED`/`STAGED`/`BACKORDERED`/`SPLIT`/`PARTIALLY_CANCELLED`); `DISPATCHED`, `CANCELLED`, `EXPIRED`, `DELIVERED`, `DELIVERED_WITH_DISCREPANCY`, and `RECEIPT_PENDING_DISPATCH` are rejected, which also makes duplicate cancellation a zero-side-effect rejection. Cancelling a `SPLIT` / `PARTIALLY_CANCELLED` root validates every open child (status and release balance) before the first mutation and then cascades.
- Split-root roll-up lives in `po_hierarchy.py`: cancelling or expiring a child re-derives the root status of an open (`SPLIT` / `PARTIALLY_CANCELLED`) root as `EXPIRED` when all children expired, `CANCELLED` when all children were cancelled, otherwise `PARTIALLY_CANCELLED`.
- `amend_po` is decrease-only on a `RESERVED`, non-FEFO leaf PO: it rejects introduced SKUs, increases, order-multiple violations on any resulting quantity, an empty result, and a zero net reduction; omitted SKUs drop to zero and every resulting quantity is re-validated before any ledger movement.
- Reservation metadata (`expires_at`, FEFO `lot_allocations`) lives in `state.reservations` (`po_reservations.py`) instead of the public PO dictionary, so `get_po` and `submit_po` payload shapes stay unchanged. `ttl_days` (strict int `>= 1`, clock required) sets `expires_at = clock + ttl_days` on `submit_po`'s `RESERVED` result (split child `-A` only), `reserve_fefo_po`, and `allocate_fair_share`.
- The business clock (`clock.py`: `state.clock`) starts unset, only moves forward (`set_clock` / `advance_clock` reject backwards movement with zero side effects), and `advance_clock` expires every `RESERVED` PO and `ACTIVE` allocation with `expires_at <= to` in `(expires_at, id)` order, reporting the expired identifiers in execution order. `set_clock` never expires anything.
- `reserve_fefo_po`, `quarantine_expired_lots`, and `get_cross_dock_atp` default `as_of_date` to the business clock and reject when neither is set; an explicit `as_of_date` always overrides the clock. `get_atp` defaults to the clock when set and keeps its unfiltered legacy behavior when both are unset.
- Allocation records store `status` (`ACTIVE`/`RELEASED`/`EXPIRED`) and `expires_at` next to the fair-share payload; `release_allocation` accepts only `ACTIVE` records and reports `INVALID_STATUS` for released or expired ones.
- Actor authorization is cross-cutting and lives only in `permissions.py`: every handler is wrapped by `permissions.guard` in `creator.py`, so the actor is resolved and authorized before the handler (and therefore before any validation, state, credit, or ledger mutation) runs. A missing or `None` `actor` is `SYSTEM` (backward compatible); a malformed actor or unknown `type` is rejected with `INVALID_ACTOR`. `PERMISSION_RULES` is the single source of truth for the allowed actor types per mutating operation, and `STORE`/`SUPPLIER` actors are additionally scoped to the target principal (`store_id` of the request or of the stored PO for `cancel_po`/`amend_po`/`ingest_store_receipt`; `supplier_id` of the request or of the stored supplier PO for `acknowledge_supplier_po`/`receive_supplier_goods`/`receive_cross_dock`). Read-only operations validate only the actor shape; every other unauthorized call fails with `PERMISSION_DENIED` and zero side effects. `set_supplier_credit` is `ADMIN`/`SYSTEM` only and `get_supplier_credit` is read-only, so both follow the same table.
- VMI state lives only in `state.vmi` (`vmi.VmiRepository`): configs keyed by `(supplier_id, store_id, sku_id)` replaced on reconfiguration, and consumption totals keyed by `(store_id, sku_id, day)` accumulated across reports. `vmi_replenish` sums consumption over the inclusive `[as_of_date - 6 days, as_of_date]` window (`vmi.window_start`) and caps the quantity at `vmi.max_replenish_each(trailing_7d_each, cover_days)` = `(trailing_7d_each * cover_days) // 7`; `as_of_date` defaults to the business clock and rejects when neither is set. The replenishment validates the cap, the SKU order multiple, the reconciliation freeze, the `DC:<dc>:AVAILABLE` ledger balance, and the `(store_id, supplier_id)` credit headroom (`credit.require_headroom`) before reserving `DC:<dc>:AVAILABLE` → `DC:<dc>:RESERVED`, charging `quantity_each * unit_price` to that supplier bucket, and storing a standard `RESERVED` PO (draft shape, unit price recorded through `save_po`) usable by `get_po`, `ingest_wms_dispatch`, and `cancel_po`.
- The event outbox (`outbox.py`: `state.outbox`) is append-only and gap-free: `EventOutbox.append` is the only writer and assigns `seq = len(events) + 1`, so failed and replayed requests (which never reach an append) can never leave a gap. Events are emitted only after every guard of the transition passed — `PO_RESERVED` in `po_fulfillment._store_reserved` (covers `submit_po` all-or-nothing and the split `-A` child), `ops/fefo`, and `ops/vmi_ops`; `PO_STAGED` in `ops/cross_dock_ops`; `PO_CANCELLED` in `ops/cancellation._cancel_single` (one event per leaf PO actually cancelled, so a cascaded split root reports each cancelled child once); `PO_AMENDED` in `ops/amendment`; `PO_EXPIRED` in `expiry._expire_po`; `PO_DISPATCHED` once per successful `ingest_wms_dispatch` (all three PO statuses, never on a cached replay); `GOODS_RECEIVED` in `ops/store_receipts` only when the receipt makes the PO `DELIVERED`; `DISCREPANCY_RECORDED` in `ops/discrepancies` on the closed PO (`entity_id = po_id`) with `quantity_each = damaged + short`, `sku_id = receipt.sku_id`, and `amount = loss * po_unit_price`; `RMA_CREATED` / `RMA_DISPOSED` in `ops/rma_ops`; and `SPO_RECEIVED` in `ops/inbound` with `store_id = None` and `amount = 0`.
- Outbox event fields follow one rule set: `entity_id` is the identifier of the entity whose state the transition changed, using the event-type prefix (PO id, staged PO id, cancelled leaf PO id, the PO closed by a discrepancy receipt, RMA id, or `spo_id`); `store_id`/`dc_id` come from that entity (`store_id` is `None` for supplier POs); `sku_id` is the single line SKU of a one-line PO (or the RMA/supplier PO SKU) and `None` for multi-line POs; `quantity_each`/`amount` are the transition's own totals (reserved, staged, released, dispatched, received, or credit amounts) rather than a recomputation.
- `get_outbox` pages strictly after `after_seq` (default `0`, strict int `>= 0`) capped at `limit` (default `100`, strict int `>= 1`) and always reports `last_seq`/`acked_seq`; `ack_outbox` is `ADMIN`/`SYSTEM` only and accepts a strict int with `acked_seq <= seq <= last_seq`. `get_settlement` folds only the events of the requested registered store: `dispatched_cost` = `PO_DISPATCHED` amounts, `rma_credits` = `RMA_DISPOSED` amounts, `discrepancy_credits` = `DISCREPANCY_RECORDED` amounts, `net_payable = dispatched_cost - rma_credits - discrepancy_credits`.
