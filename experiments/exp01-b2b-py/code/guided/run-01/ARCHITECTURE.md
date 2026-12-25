# Architecture — b2b_retail

Single-process, in-memory library. `b2b_retail.create_system()` returns a fresh
`SystemFacade` (one per instance, no module-level mutable state) exposing
`handle(request: dict) -> dict`.

## Module Map

| Path | Responsibility |
| --- | --- |
| `b2b_retail/__init__.py` | Minimal public entry point: re-exports `create_system` only. |
| `b2b_retail/system.py` | Composition root wiring master data, ledger, PO book, services + handlers into a facade. |
| `b2b_retail/facade.py` | `SystemFacade` dispatch plus `ok`/`err` response-envelope builders; single error boundary. |
| `b2b_retail/handlers.py` | One handler per operation: validates the request, delegates, returns `data`. |
| `b2b_retail/master_data.py` | Frozen entity records (`Supplier`, `Dc`, `Store`, `Sku`) and the `MasterData` registry, including the `dcs_in_region` region query. |
| `b2b_retail/clock.py` | `BusinessClock` (the one monotonic business date: `set`/`advance`/`require_now` and the single `ttl_days` -> `expires_at` rule), the as-of-date resolution helpers (`resolve_as_of_date`, `resolve_optional_as_of_date`) and `ClockService` (the clock operations, `advance_clock` running the expiry sweep, and `resolve_occurred_at` resolving a movement timestamp). |
| `b2b_retail/expiry.py` | `ReservationExpiry` + frozen `ExpirySweep`: the clock-driven sweep that expires every due `RESERVED` PO and active fair-share allocation in `(expires_at, id)` order through the services that own them. |
| `b2b_retail/ledger.py` | Append-only ledger: frozen `Movement` (with its `occurred_at`/`cause` metadata), `MovementCause`/`MovementMeta`/`MovementStamp` attribution values, `LineageTrace`, bucket names (`EXTERNAL_VENDOR`, `EXTERNAL_ADJUSTMENT`, `DC:<dc>:AVAILABLE`, `DC:<dc>:RESERVED`, `DC:<dc>:QUARANTINE`, `STORE:<store>:ON_HAND`, `VENDOR_CREDIT:<supplier>`, `IN_TRANSIT`, `IN_TRANSIT_INTER_DC`, `OUTBOUND_CONSUMED`, `LOSS:EXPIRED`, `LOSS:UNSELLABLE`), `StockLedger` balances (including the as-of replay, movement lookup and lineage, the append-order `entries` snapshot a `seq` counts from, the `movement_count`/`page` reads the paged export slices with, and the `bucket_total` roll-up) plus the indexes `_append` maintains for them (`_positions`, `_by_cause`, `_bucket_sku_deltas`), movement-id minting (receipts, reservations, dispatches, DC transfers, RMAs, adjustments), atomic bucket transfers, and the `AvailableStockConsumer` port with its one `_append` hook (`available_dc_id` reverses a `DC:<dc>:AVAILABLE` bucket name) that reports every deduction from a DC's available stock. |
| `b2b_retail/bins.py` | Bins & zones sub-ledger: `BinBook` (registered `Bin` records plus per-`(bin, sku)` holdings, and the ledger's `AvailableStockConsumer` that draws bins down in ascending `bin_id` order), frozen `BinDraft`/`PutAwayDraft`/`PutAway`/`BinBalance`/`BinSummaryEntry`/`DcBinsSummary`, and `BinService` (`register`, `put_away`, `get_balance`, `get_summary`). |
| `b2b_retail/credit.py` | `CreditBook` (per-`(store, supplier)` `credit_used` buckets, limit overrides, `require_charges`/`charge_all`/`refund_all`), frozen `CreditCharge`, and `CreditService` (`set_supplier_credit`/`get_supplier_credit`). |
| `b2b_retail/currency.py` | Multi-currency pricing: `StoreCurrencyBook` (each store's order currency, `USD` until `set_store_currency`), `FxRateBook` (PPM rates plus the one effective-rate rule), `PriceListBook` (per-`(sku, supplier, currency)` unit prices), frozen `StoreCurrency`/`FxRate`/`PriceListEntry`/`PoMoney` (a PO's currency and locked FX rate), `convert_to_base` (the only conversion arithmetic, strict floor division) and `CurrencyService` (`set_store_currency`, `set_fx_rate`, `register_price_list`, `money_for`, `unit_prices`). |
| `b2b_retail/affinity.py` | `AffinityService` + frozen `StoreDcAffinity`: per-store DC priority lists used for automatic DC selection. |
| `b2b_retail/replenishment.py` | `ReplenishmentService` + `PurchaseOrderBook`: PO submission (line aggregation, DC resolution via explicit `dc_id` or store affinity, credit + availability checks, atomic reservation, optional split into `-A`/`-B` children, optional `ttl_days`), PO lookup and the due-for-expiry query. |
| `b2b_retail/replenishment_planning.py` | Automated replenishment planning: `ReplenishmentPolicyBook` (per-`(dc_id, sku_id)` min/max/safety stock), `SupplierLeadTimeBook` (per-`(supplier_id, sku_id)` lead days), the one `planned_order_each` whole-case/MOQ arithmetic, `replenishment_spo_id`, and `ReplenishmentPlanningService` (`set_policy`, `set_lead_time`, the deterministic `run` that nets the inventory position and raises `REPL-<dc>-<sku>-<date>` supplier POs). |
| `b2b_retail/inbound.py` | `InboundService` + `SupplierPoBook` + `GoodsReceiptBook`: supplier PO creation/acknowledgment and dock receiving against `EXTERNAL_VENDOR`. |
| `b2b_retail/dispatch.py` | `DispatchService` + `StoreReceiptService` with `DispatchEventBook` / `StoreReceiptBook`: idempotent, order-independent WMS dispatch and store receipt ingestion (`RESERVED -> IN_TRANSIT -> STORE:<store>:ON_HAND`). |
| `b2b_retail/reconciliation.py` | `ReconciliationService` + `FreezeRegistry`: drift injection, materialized-vs-replayed reconciliation with location freeze, and projection rebuild from the ledger. |
| `b2b_retail/transfers.py` | `DcTransferService` + `DcTransferBook`: inter-DC stock rebalancing through `IN_TRANSIT_INTER_DC` (initiate, complete, lookup). |
| `b2b_retail/regions.py` | Regional partitioning: `StoreRegionBook` (each store's optional region), `RegionService` (`set_store_region`) and the one regional access rule (`region_conflicts`, `require_store_region_access`) plus the DC-pair region guards (`require_distinct_dc_regions`, `require_shared_dc_region`). |
| `b2b_retail/region_transfers.py` | `RegionTransferService` + `RegionTransferBook`: two-phase inter-region transfers through `IN_TRANSIT_REGION:<from_dc>:<to_dc>` (initiate, complete, in-transit region queries). |
| `b2b_retail/region_summary.py` | `RegionSummaryService` + frozen `RegionSummary`: read-only aggregation of one region's DC stock and in-transit totals. |
| `b2b_retail/discrepancies.py` | `DiscrepancyReceiptService` + `DiscrepancyReceiptBook`: damaged/short store receipts splitting a dispatched PO into `STORE:<store>:ON_HAND` and `LOSS:UNSELLABLE`. |
| `b2b_retail/rma.py` | `RmaService` + `RmaBook`: store-to-DC-to-vendor returns through `DC:<dc>:QUARANTINE` (create, dispose to `AVAILABLE` or `VENDOR_CREDIT:<supplier>`, credit reversal). |
| `b2b_retail/tiers.py` | Store tier policy: the `STORE_TIERS` enum and the fair-share `TIER_WEIGHTS` (both from one mapping), plus `tier_weight`. |
| `b2b_retail/allocation.py` | `FairShareService`: priority fair-share rationing of one SKU's scarce DC stock across competing stores (`ration_each` is the only fair-share arithmetic), the two weighting policies (`TIER_WEIGHTED`, `PROPORTIONAL_TO_CONSUMPTION`) with the `ConsumptionWindow` port they weigh by, plus release, expiry and due-for-expiry of active allocations. |
| `b2b_retail/policies.py` | Allocation policy: the `ALLOCATION_POLICIES` enum, the one `parse_scope` rule (`GLOBAL` / `DC:<dc_id>`) and `AllocationPolicyBook` (global default plus per-DC overrides) that `place_order` dispatches on. |
| `b2b_retail/po_changes.py` | `PoChangeService`: pre-dispatch PO cancellation and clock-driven expiry (reserved/staged/backordered leaf release, split-root cascade, FEFO lot restore) and decrease-only amendment. |
| `b2b_retail/uom.py` | UOM conversion rule (`PackConfig`, `sku_pack`, `units_per_measure`, `convert_to_each`) and the `UOM_UNITS` enum. |
| `b2b_retail/vendor_packs.py` | `VendorPackService` + frozen `VendorPack`/`VendorPackDraft`: per-`(sku_id, supplier_id)` pack sizes and the single pack-resolution contract. |
| `b2b_retail/order_rules.py` | `OrderRuleBook` + `OrderRulesService` + frozen `SkuOrderRules`/`SkuOrderRulesDraft`: per-SKU `order_multiple_each` (default 1) and per-`(sku_id, supplier_id)` `moq_each` (default 1), plus the shared `floor_to_multiple`, `require_exact_multiple` and `require_minimum` enforcement arithmetic. |
| `b2b_retail/lots.py` | `LotBook` + `LotService` + frozen `Lot`/`LotTrace`/`LotRecall`: lot receipts, FEFO PO reservation against credit (`allocate_fefo` is the only FEFO ordering, optional `ttl_days`), lifecycle identity tracking (`available -> reserved -> in_transit -> store on-hand`, `quarantined`, `expired`), expiry quarantine into `LOSS:EXPIRED`, `get_lot_trace` and `recall_lot`. |
| `b2b_retail/cycle_counts.py` | `CycleCountService` + `CycleCountBook`: physical count reconciliation that adjusts available stock, active lots and (when a loss outruns available stock) the newest active reservations, refunding their credit and parking them `SHORT_PICKED`. |
| `b2b_retail/atp.py` | `AtpService` + frozen `AtpQueryDraft`/`AtpLot`/`AtpSnapshot` and `net_atp_each` (the only ATP arithmetic): read-only cross-echelon availability view over the ledger, supplier POs, transfers, store POs and lots, with `as_of_date` defaulting to the business clock, plus the substitute-inclusive `get_substitutable_atp` read. |
| `b2b_retail/lifecycle.py` | SKU lifecycle & substitution: `SkuLifecycleBook` (discontinued SKUs and their replacement), `SubstitutionBook` (each SKU's ordered `Substitute` priority list), `LifecycleService` (`discontinue_sku`, `set_substitution`, the one `tradable_available_each` rule and the `plan_substitution` arithmetic a substitute-aware PO applies). |
| `b2b_retail/auth.py` | Actor identity (`Actor`, `ACTOR_TYPES`, `parse_actor`) and the one `OP_POLICIES` table (`OpPolicy`, `Authorizer`) that decides who may run each mutating operation and which store/supplier a scoped actor must match. |
| `b2b_retail/vmi.py` | `VmiService` + `VmiConfigBook` + `ConsumptionBook`: per-`(supplier, store, sku)` VMI configs, accumulated daily store consumption and consumption-capped `vmi_replenish` (reserve, charge credit, store a `RESERVED` PO). |
| `b2b_retail/batch.py` | Deterministic seeded batch execution: `execution_order` (the one 31-bit-LCG Fisher-Yates permutation), `require_batch_requests` (list shape plus the no-nested-batch rule), `BatchBook` (submitted batch ids) and `BatchService` (replays each request through the facade boundary the late-bound `BatchDispatcher` port points at). |
| `b2b_retail/outbox.py` | `EventOutbox` (append-only, gap-free event log plus the acknowledged cursor), frozen `OutboxEvent`/`OutboxPage`/`SettlementSummary`, the `EVENT_*` type names, `single_sku_id`, and `OutboxService` (`get_outbox`, `ack_outbox`, `get_settlement`). |
| `b2b_retail/queries.py` | Read-only query surface: frozen drafts (`PoQueryDraft`, `MovementQueryDraft`), pages (`PoPage`, `MovementPage`, `LedgerExportPage`) and roll-up groups (`DcStockGroup`, `RegionStockGroup`, `SkuStockGroup`, `LotStockGroup`, `InventorySummary`), the one keyset-cursor rule per paged query (`_po_cursor_of`/`_po_cursor_key`, `_movement_cursor_seq`), the two sort keys (`PO_SORT_KEYS`) and `QueryService` (`query_pos`, `query_movements`, `export_ledger_paged`, `inventory_summary`). |
| `b2b_retail/stats.py` | Scale readouts: frozen `SystemStats` and `SystemStatsService.get`, which reports the store/DC/SKU, PO, movement and outbox counts straight from the books that own them (every figure O(1)). |
| `b2b_retail/digest.py` | Canonical state digest: `digest_key` (the one `<a>|<b>` mapping-key join), frozen `StateDigest` and `StateDigestService.get`, reporting the sorted non-zero internal `balances`, the sorted non-zero `credit_used` buckets, the sorted `po_statuses` plus the outbox and movement counts straight from the books that own them. |
| `b2b_retail/checkpoints.py` | Full-state checkpoints: `CheckpointStore` (registered state owners, one deep snapshot per checkpoint id, `capture`/`reinstate` through the `_OwnerRef` token that maps a shared owner back to its live object), frozen `CheckpointSummary` and `CheckpointService` (`create`, `restore`). |
| `b2b_retail/validation.py` | Authoritative request validation helpers (strict text, optional text, optional strict bool, optional `int >= 1`, text-list, choice, strict-int bounds, non-zero strict int, strict ISO calendar date). |
| `b2b_retail/errors.py` | The nine canonical error codes (`VALIDATION`, `NOT_FOUND`, `CONFLICT`, `INSUFFICIENT_STOCK`, `INSUFFICIENT_CREDIT`, `FROZEN`, `FORBIDDEN`, `INVALID_STATE`, `IDEMPOTENCY_CONFLICT`), `DomainError` and the one constructor per rejection kind; no other module spells a code out. |
| `smoke_check.py` | Standalone wiring check: `python smoke_check.py`. |

## Operation Index

| op | Owner |
| --- | --- |
| `register_supplier` | `handlers.register_supplier` |
| `register_dc` | `handlers.register_dc` |
| `register_store` | `handlers.register_store` |
| `register_sku` | `handlers.register_sku` |
| `set_supplier_credit` | `handlers.set_supplier_credit` (rules in `credit.CreditService.set_limit`) |
| `get_supplier_credit` | `handlers.get_supplier_credit` (reads in `credit.CreditService.get`) |
| `register_vendor_pack` | `handlers.register_vendor_pack` (rules in `vendor_packs.VendorPackService.register`) |
| `register_bin` | `handlers.register_bin` (rules in `bins.BinService.register`, registry in `bins.BinBook.add`) |
| `put_away` | `handlers.put_away` (rules in `bins.BinService.put_away`, holdings in `bins.BinBook.add_quantity`) |
| `get_bin_balance` | `handlers.get_bin_balance` (reads in `bins.BinService.get_balance`) |
| `get_dc_bins_summary` | `handlers.get_dc_bins_summary` (reads in `bins.BinService.get_summary`) |
| `set_store_dc_affinity` | `handlers.set_store_dc_affinity` (rules in `affinity.AffinityService.set`) |
| `set_sku_order_rules` | `handlers.set_sku_order_rules` (rules in `order_rules.OrderRulesService.set`) |
| `set_clock` | `handlers.set_clock` (rules in `clock.BusinessClock.set`) |
| `get_clock` | `handlers.get_clock` (reading from `clock.BusinessClock.now`) |
| `advance_clock` | `handlers.advance_clock` (transition in `clock.ClockService.advance_clock`, sweep in `expiry.ReservationExpiry.expire_due`) |
| `convert_uom` | `handlers.convert_uom` (rule in `uom.convert_to_each`, pack from `vendor_packs.VendorPackService.resolve`) |
| `get_entity` | `handlers.get_entity` (lookup in `master_data.MasterData.require_entity`) |
| `stock_in` | `handlers.stock_in` (movement appended by `ledger.StockLedger.record_stock_in`) |
| `stock_out` | `handlers.stock_out` (movement appended by `ledger.StockLedger.record_stock_out`) |
| `get_balance` | `handlers.get_balance` (balance read from `ledger.StockLedger.balance`) |
| `get_balance_as_of` | `handlers.get_balance_as_of` (business-date replay in `ledger.StockLedger.as_of_balance`) |
| `export_ledger` | `handlers.export_ledger` (append-order snapshot from `ledger.StockLedger.movements`) |
| `export_ledger_paged` | `handlers.export_ledger_paged` (seq-cursor paging in `queries.QueryService.export_ledger_paged`, page slice from `ledger.StockLedger.page`, total from `ledger.StockLedger.movement_count`) |
| `get_movement_meta` | `handlers.get_movement_meta` (lookup in `ledger.StockLedger.require`, shape from `ledger.Movement.meta_dict`) |
| `trace_movement` | `handlers.trace_movement` (lineage in `ledger.StockLedger.lineage`, shape from `ledger.LineageTrace`) |
| `submit_po` | `handlers.submit_po` (rules in `replenishment.ReplenishmentService.submit`, DC choice in `_resolve_dc` / `_resolve_split_dc` over the region-filtered `_candidate_dcs`, split in `_submit_split`, optional `ttl_days` resolved by `clock.BusinessClock.expires_at`, optional `allow_cross_region`) |
| `place_order` | `handlers.place_order` (policy resolution in `_resolve_place_order_policy` over `policies.AllocationPolicyBook.policy_for_dc`, dispatch to `submit_po`'s or `reserve_fefo_po`'s rules) |
| `set_allocation_policy` | `handlers.set_allocation_policy` (scope rule in `policies.parse_scope`, storage in `policies.AllocationPolicyBook.set_policy`) |
| `get_allocation_policy` | `handlers.get_allocation_policy` (resolution in `policies.AllocationPolicyBook.get_policy`) |
| `get_po` | `handlers.get_po` (lookup in `replenishment.PurchaseOrderBook.require`) |
| `get_po_pricing` | `handlers.get_po_pricing` (FX lock in `replenishment.PurchaseOrder.pricing_dict`) |
| `set_store_currency` | `handlers.set_store_currency` (rules in `currency.CurrencyService.set_store_currency`) |
| `set_fx_rate` | `handlers.set_fx_rate` (registration in `currency.CurrencyService.set_fx_rate`) |
| `register_price_list` | `handlers.register_price_list` (rules in `currency.CurrencyService.register_price_list`) |
| `cancel_po` | `handlers.cancel_po` (rules in `po_changes.PoChangeService.cancel`) |
| `amend_po` | `handlers.amend_po` (rules in `po_changes.PoChangeService.amend`) |
| `create_supplier_po` | `handlers.create_supplier_po` (rules in `inbound.InboundService.create`) |
| `acknowledge_supplier_po` | `handlers.acknowledge_supplier_po` (transition in `inbound.InboundService.acknowledge`) |
| `receive_supplier_goods` | `handlers.receive_supplier_goods` (rules in `inbound.InboundService.receive`) |
| `ingest_wms_dispatch` | `handlers.ingest_wms_dispatch` (rules in `dispatch.DispatchService.ingest`) |
| `ingest_store_receipt` | `handlers.ingest_store_receipt` (rules in `dispatch.StoreReceiptService.ingest`) |
| `inject_balance_drift` | `handlers.inject_balance_drift` (rules in `reconciliation.ReconciliationService.inject_drift`) |
| `reconcile_sku` | `handlers.reconcile_sku` (rules in `reconciliation.ReconciliationService.reconcile`) |
| `rebuild_projection` | `handlers.rebuild_projection` (rules in `reconciliation.ReconciliationService.rebuild`) |
| `initiate_dc_transfer` | `handlers.initiate_dc_transfer` (rules in `transfers.DcTransferService.initiate`, same-region guard in `regions.require_shared_dc_region`) |
| `complete_dc_transfer` | `handlers.complete_dc_transfer` (transition in `transfers.DcTransferService.complete`) |
| `get_transfer` | `handlers.get_transfer` (lookup in `transfers.DcTransferBook.require`) |
| `set_store_region` | `handlers.set_store_region` (assignment in `regions.RegionService.set_store_region`) |
| `initiate_region_transfer` | `handlers.initiate_region_transfer` (rules in `region_transfers.RegionTransferService.initiate`, region guard in `regions.require_distinct_dc_regions`) |
| `complete_region_transfer` | `handlers.complete_region_transfer` (transition in `region_transfers.RegionTransferService.complete`) |
| `get_region_summary` | `handlers.get_region_summary` (totals in `region_summary.RegionSummaryService.get`, queries in `master_data.MasterData.dcs_in_region` and `region_transfers.RegionTransferBook.in_transit_out_of`/`in_transit_into`) |
| `allocate_fair_share` | `handlers.allocate_fair_share` (rules in `allocation.FairShareService.allocate`, weights resolved in `FairShareService._weights` from the optional `policy`/`as_of_date`, arithmetic in `allocation.ration_each`, optional `ttl_days`, regional guard in `_require_regional_access`) |
| `release_allocation` | `handlers.release_allocation` (rules in `allocation.FairShareService.release`) |
| `receive_lot` | `handlers.receive_lot` (rules in `lots.LotService.receive`) |
| `reserve_fefo_po` | `handlers.reserve_fefo_po` (rules in `lots.LotService.reserve_fefo_po`, order in `lots.allocate_fefo`, optional `as_of_date`/`ttl_days`, regional guard in `regions.require_store_region_access`) |
| `quarantine_expired_lots` | `handlers.quarantine_expired_lots` (rules in `lots.LotService.quarantine_expired_lots`, optional `as_of_date`) |
| `get_lot_trace` | `handlers.get_lot_trace` (read in `lots.LotService.get_trace`) |
| `recall_lot` | `handlers.recall_lot` (rules in `lots.LotService.recall_lot`, `ADMIN`/`SYSTEM` only via `auth.OP_POLICIES`) |
| `get_atp` | `handlers.get_atp` (reads in `atp.AtpService.get`, arithmetic in `atp.net_atp_each`) |
| `receive_cross_dock` | `handlers.receive_cross_dock` (rules in `cross_dock.CrossDockService.receive`) |
| `get_cross_dock_atp` | `handlers.get_cross_dock_atp` (reads in `atp.AtpService.get_cross_dock`, optional `as_of_date`) |
| `record_store_discrepancy_receipt` | `handlers.record_store_discrepancy_receipt` (rules in `discrepancies.DiscrepancyReceiptService.record`, split in `ledger.StockLedger.record_discrepancy_receipt`) |
| `create_rma` | `handlers.create_rma` (rules in `rma.RmaService.create`) |
| `dispose_rma` | `handlers.dispose_rma` (rules in `rma.RmaService.dispose`, credit reversal in `credit.CreditBook.release`) |
| `set_vmi_config` | `handlers.set_vmi_config` (rules in `vmi.VmiService.set_config`) |
| `report_store_consumption` | `handlers.report_store_consumption` (rules in `vmi.VmiService.report_consumption`, accumulation in `vmi.ConsumptionBook.add`) |
| `vmi_replenish` | `handlers.vmi_replenish` (rules in `vmi.VmiService.replenish`, cap in `vmi.VmiService._max_replenish_each`, window sum in `vmi.ConsumptionBook.trailing_each`) |
| `get_outbox` | `handlers.get_outbox` (paging in `outbox.OutboxService.get_outbox`, defaults in `outbox`) |
| `ack_outbox` | `handlers.ack_outbox` (cursor move in `outbox.EventOutbox.ack`, `ADMIN`/`SYSTEM` only via `auth.OP_POLICIES`) |
| `get_settlement` | `handlers.get_settlement` (sums in `outbox.OutboxService.get_settlement`) |
| `submit_cycle_count` | `handlers.submit_cycle_count` (rules in `cycle_counts.CycleCountService.submit`, short-pick plans in `_short_pick_plans`/`_apply_short_pick`) |
| `submit_batch` | `handlers.submit_batch` (rules in `batch.BatchService.submit`, permutation in `batch.execution_order`, id claim in `batch.BatchBook.claim`, request shape in `batch.require_batch_requests`) |
| `discontinue_sku` | `handlers.discontinue_sku` (rules in `lifecycle.LifecycleService.discontinue`) |
| `set_substitution` | `handlers.set_substitution` (rules in `lifecycle.LifecycleService.set_substitution`) |
| `get_substitutable_atp` | `handlers.get_substitutable_atp` (reads in `lifecycle.LifecycleService.tradable_available_each` / `substitute_available_equiv_each` via `atp.AtpService.get_substitutable`) |
| `set_replenishment_policy` | `handlers.set_replenishment_policy` (rules in `replenishment_planning.ReplenishmentPlanningService.set_policy`) |
| `set_supplier_lead_time` | `handlers.set_supplier_lead_time` (rules in `replenishment_planning.ReplenishmentPlanningService.set_lead_time`) |
| `run_replenishment` | `handlers.run_replenishment` (rules in `replenishment_planning.ReplenishmentPlanningService.run`, position in `position_each`, quantity in `planned_order_each`, id in `replenishment_spo_id`) |
| `query_pos` | `handlers.query_pos` (filters, sort keys and keyset paging in `queries.QueryService.query_pos`, orders from `replenishment.PurchaseOrderBook.all_orders`) |
| `query_movements` | `handlers.query_movements` (filters and `seq` keyset paging in `queries.QueryService.query_movements`, rows from `ledger.StockLedger.entries` / `Movement.query_dict`) |
| `inventory_summary` | `handlers.inventory_summary` (roll-ups in `queries.QueryService.inventory_summary` over `ledger.StockLedger.bucket_total`/`balance`, `lots.LotBook.all_lots`, `region_transfers.RegionTransferBook.in_transit_into_each`/`in_transit_out_of_each`) |
| `create_checkpoint` | `handlers.create_checkpoint` (snapshot in `checkpoints.CheckpointStore.capture`, counts in `checkpoints.CheckpointService.create`) |
| `restore_checkpoint` | `handlers.restore_checkpoint` (reinstate in `checkpoints.CheckpointStore.reinstate`, counts in `checkpoints.CheckpointService.restore`) |
| `get_system_stats` | `handlers.get_system_stats` (counts in `stats.SystemStatsService.get` over `master_data.MasterData.entity_counts`, `replenishment.PurchaseOrderBook.count`, `ledger.StockLedger.movement_count` and `outbox.EventOutbox.count`) |
| `get_state_digest` | `handlers.get_state_digest` (snapshot in `digest.StateDigestService.get` over `ledger.StockLedger.non_zero_balances` filtered by `ledger.is_internal_bucket`, `credit.CreditBook.non_zero_used`, `replenishment.PurchaseOrderBook.all_orders`, `outbox.EventOutbox.count` and `ledger.StockLedger.movement_count`) |

## Core Invariants & Key Decisions

- **Envelope:** every `handle` call returns `{"ok": True, "data": ...}` or
  `{"ok": False, "error": {"code": ..., "message": ...}}`; it never raises.
  `DomainError` is the only error type handlers raise; the facade translates it.
- **Canonical error codes:** `errors.CANONICAL_CODES` is the closed set every
  rejection is drawn from, and `errors` holds the only constructors that name
  one (the facade's frame rejections included, so an unknown `op` and a
  non-dict request are `VALIDATION`). The mapping is: malformed input, unknown
  op, non-strict int, invalid amount/enum/unit/date, order-multiple/MOQ/
  whole-case violation, wrong vendor pack (`supplier_mismatch`), VMI cap
  (`vmi_cap_exceeded`), an omitted `dc_id` with no affinity
  (`dc_affinity_required`), a dc/sku or shipment mismatch
  (`shipment_mismatch`, cross-dock and discrepancy line mismatches) ->
  `VALIDATION`; an unknown entity or missing VMI config -> `NOT_FOUND`; a
  repeated id for a new record (`duplicate_id`) -> `CONFLICT`; an overdraw or
  uncovered FEFO lots -> `INSUFFICIENT_STOCK` (and `no_eligible_dc`, since no
  candidate DC can serve the PO); a credit limit -> `INSUFFICIENT_CREDIT`; a
  frozen `(dc_id, sku_id)` -> `FROZEN`; an actor the policy does not admit ->
  `FORBIDDEN`; an existing entity that cannot make the transition (status
  lists, `over_receipt`/`over_receipt_line`, `fefo_allocated`, the
  same-region/cross-region transfer pair via
  `transfer_region_mismatch`) -> `INVALID_STATE`; a disagreeing event replay
  -> `IDEMPOTENCY_CONFLICT`.
- **Business clock:** `clock.BusinessClock` is the single owner of "today" (one
  per system, unset until `set_clock`). It is monotonic: `set_clock` sets it or
  moves it forward and `advance_clock` requires it to be set, both rejecting any
  backwards move with `VALIDATION`; only `advance_clock` expires anything.
  `clock.resolve_as_of_date` (explicit date wins, else the clock, else reject)
  backs `reserve_fefo_po`, `quarantine_expired_lots` and `get_cross_dock_atp`
  (and the consumption window of `allocate_fair_share`'s
  `PROPORTIONAL_TO_CONSUMPTION` policy),
  and `clock.resolve_optional_as_of_date` backs `get_atp`, which therefore keeps
  its legacy unfiltered read while the clock is unset.
- **Reservation TTL:** `submit_po`, `reserve_fefo_po` and `allocate_fair_share`
  take an optional `ttl_days` validated once by `validation.optional_positive_int`
  (omitted/`None` means "never expires"). `BusinessClock.expires_at` is the only
  place a TTL becomes an `expires_at` (`current_clock + ttl_days`), so a supplied
  TTL with an unset clock rejects the whole request before any state changes.
  `expires_at` lives on the `PurchaseOrder` / `FairShareAllocation` records and,
  like the per-line prices, is kept out of `to_dict` so every serialized shape stays
  unchanged. On a split `submit_po` only the `RESERVED` `-A` child carries it.
- **Expiry sweep:** `expiry.ReservationExpiry` is the only owner of "what is due
  on this date": it merges `PurchaseOrderBook.due_for_expiry` (a `RESERVED` PO
  whose `expires_at <= date`) with `FairShareService.due_for_expiry` (an `ACTIVE`
  allocation), executes them in deterministic `(expires_at, id)` order and
  reports `expired_ids`, `released_each` and `refunded_credit`. Expiry reuses the
  cancellation path: `PoChangeService.expire` applies the very same
  `_plan_leaf`/`_apply_plans` release (RESERVED -> AVAILABLE, FEFO lots restored,
  `total_cost` refunded) and parks the PO `EXPIRED`, and
  `FairShareService.expire` reuses `_release_grants`. An `EXPIRED` PO is absent
  from `CANCELLABLE_STATUSES`, `AMENDABLE_STATUSES` and
  `DISPATCHABLE_STATUSES`, so cancelling, amending or newly dispatching it
  rejects with `INVALID_STATE`. `_refresh_root_status` is the one split-root rule
  shared by cancellation and expiry: all children `CANCELLED` -> `CANCELLED`, all
  `EXPIRED` -> `EXPIRED`, any other mix -> `PARTIALLY_CANCELLED`.
- **Base currency & FX lock:** every settled figure (credit limits, credit
  usage, a PO's `total_cost`, its refunds, the outbox `amount` and settlement)
  is in `currency.BASE_CURRENCY` (`USD`); a store only chooses the currency it
  *prices* its own orders in (`set_store_currency`, `USD` until set).
  `CurrencyService.money_for` is the one place an order resolves that currency
  and the rate converting it to USD (`FxRateBook.effective_rate`: the latest
  rate effective on or before the request date — `occurred_at`, else the
  business clock, else the most recently registered rate — with
  `from == to` always `1_000_000`), rejecting a non-USD store with no effective
  rate as `NOT_FOUND` before any state changes; `currency.convert_to_base` is
  the only conversion arithmetic (`(amount * rate_ppm) // 1_000_000`). Each PO
  stores its `money` (currency + locked `fx_rate_ppm`) and
  `original_total_cost`, so `get_po_pricing` reports them and no later FX move
  can rewrite a refund: cancellation, expiry, recall backorder and amendment
  refund exactly the `(store, supplier)` buckets the PO charged (`amend_po`
  converts its reduced total at the *locked* rate, leaving a zero residual when
  a line is reduced to nothing). `submit_po`, `reserve_fefo_po` and
  `place_order` accept an optional `unit_price`; when it is omitted each line
  takes its `(sku_id, supplier_id)` price list entry in the store currency
  (`CurrencyService.unit_prices`), and a missing entry rejects the order with
  `NOT_FOUND` before any reservation, charge or book write.
- **Strict integrals:** `validation.require_int` accepts only `type(v) is int`
  (rejects `bool`, `float`, `str`, `None`); bound checks layer on top of it.
  No operation performs its own numeric type checks.
- **Text checks:** `require_text` rejects non-strings and strings that are empty
  after `str.strip()`; the original string is stored and echoed back.
- **Enums:** store tiers live in `tiers.TIER_WEIGHTS` (its keys are
  `tiers.STORE_TIERS`, so a tier cannot exist without a fair-share weight), UOM
  units in `uom.UOM_UNITS`, entity types in `master_data.ENTITY_TYPES` and
  store-PO statuses in `replenishment` (`PO_STATUS_RESERVED`,
  `PO_STATUS_DISPATCHED`, `PO_STATUS_RECEIPT_PENDING_DISPATCH`,
  `PO_STATUS_DELIVERED`, `PO_STATUS_BACKORDERED`, `PO_STATUS_SPLIT`,
  `PO_STATUS_STAGED`, `PO_STATUS_CANCELLED`, `PO_STATUS_PARTIALLY_CANCELLED`,
  `PO_STATUS_EXPIRED`, `PO_STATUS_SHORT_PICKED`), allocation statuses in `allocation`
  (`ALLOCATION_STATUS_ACTIVE`, `ALLOCATION_STATUS_RELEASED`,
  `ALLOCATION_STATUS_EXPIRED`), the allocation policies in
  `policies.ALLOCATION_POLICIES` and the fair-share weighting policies in
  `allocation.FAIR_SHARE_POLICIES`
  — each has one owner; dispatchable source statuses live in
  `dispatch.DISPATCHABLE_STATUSES`, receipt-accepting ones in
  `dispatch.RECEIVABLE_STATUSES` and cancellation/expiry/amendment source
  statuses in `po_changes` (`CANCELLABLE_STATUSES`, `CANCELLABLE_LEAF_STATUSES`,
  `CASCADING_STATUSES`, `AMENDABLE_STATUSES`, `EXPIRABLE_STATUSES`, plus
  `ALLOCATION_RELEASABLE_STATUSES` / `ALLOCATION_EXPIRABLE_STATUSES` in
  `allocation`).
- **Registry ownership:** `MasterData` alone holds the four entity buckets; it
  enforces uniqueness (`CONFLICT`) and existence (`NOT_FOUND`). Records are
  frozen dataclasses and always leave the module as fresh dicts from `to_dict()`.
- **Isolation:** all state is created inside `create_system()`; nothing is shared
  between instances and no external I/O or third-party dependency is used.
- **Append-only ledger:** `StockLedger` owns the movement list, the used
  `movement_id` index (`_positions`, `CONFLICT`) and the balances derived from
  the movements; movements are frozen `Movement` records and are never edited or
  removed.
- **Bins & zones sub-ledger:** `BinBook` alone owns every registered `Bin`
  (`(dc_id, bin_id)` unique, `CONFLICT`; the DC must exist, `NOT_FOUND`) and the
  per-`(dc_id, bin_id, sku_id)` holdings, so a put-away is a split *inside*
  `DC:<dc>:AVAILABLE` and never appends a movement or changes that bucket's
  total (`put_away` rejects an unknown DC/bin/SKU or a `lot_id` that does not
  belong to that `(dc_id, sku_id)` with `NOT_FOUND`, an overfilled bin with
  `VALIDATION` and a request above the unassigned pool with
  `INSUFFICIENT_STOCK`, before any holding changes). For every `(dc_id, sku_id)`
  `assigned_each` is the sum of that SKU's holdings over the DC's bins and
  `unassigned_each` is `total_available_each - assigned_each`, so
  `assigned_each + unassigned_each == total_available_each` always holds.
  `BinBook` is the ledger's single `AvailableStockConsumer`
  (`StockLedger.__init__(available_consumer=...)`), reported by the one
  `_append` hook through `ledger.available_dc_id`: every deduction from
  `DC:<dc>:AVAILABLE` — reservation, FEFO, fair-share, `stock_out`, DC/region
  transfer, cycle-count loss, expiry quarantine, lot recall — therefore draws
  the bins holding that SKU down in ascending `bin_id` order first and leaves
  only the remainder to UNASSIGNED, while everything arriving or returning in
  AVAILABLE (receipts, releases, cancellations, TTL expiry, amendments, RMA
  restocks, count gains, completed transfers) lands in UNASSIGNED untouched.
- **Movement metadata (as-of audit & lineage):** every `Movement` also carries
  `occurred_at: str | None` and a `MovementCause(op, id)`, kept out of
  `to_dict` so `export_ledger` keeps its exact five-key schema (`meta_dict` and
  `lineage_dict` are the only shapes that reveal them). Each request resolves
  its timestamp once, at the boundary, through
  `handlers._movement_stamp` + `ClockService.resolve_occurred_at` (an optional
  strict-ISO request `occurred_at` wins, else the business clock, else `None`)
  and hands the resulting `ledger.MovementStamp` to the owning service, which
  names the primary entity at the ledger call site via `stamp.for_entity(...)`
  (`movement_id` for stock in/out, `po_id`, `grn_id`, `rma_id`, `transfer_id`,
  `allocation_id`, `lot_id` per quarantined lot, `count_id`). Every ledger
  `record_*` method takes a required keyword-only `meta`, so a movement can
  never be appended without attribution, and the expiry sweep is stamped by the
  `advance_clock` request that caused it.
- **Point-in-time & lineage queries:** `StockLedger._replay` is the single
  replay loop: `replayed_balance` replays the whole log while `as_of_balance`
  counts only movements whose `occurred_at` is on or before the queried date
  (an untimestamped movement belongs to no date, so it is never counted).
  `StockLedger.lineage` returns every movement sharing the traced movement's
  `cause.id` up to and including it, in append order. Both read the indexes
  `StockLedger._append` maintains — `_bucket_sku_deltas` (dated deltas per
  `(bucket, sku_id)`, so an as-of replay never scans unrelated movements),
  `_by_cause` and `_positions` — rather than the whole log.
- **Scale & paging budget:** `get_balance` is a single projection lookup,
  `get_system_stats` reads only the lengths each owning book already keeps
  (`MasterData.entity_counts`, `PurchaseOrderBook.count`,
  `StockLedger.movement_count`, `EventOutbox.count`), and
  `export_ledger_paged` slices just the requested page off the log
  (`StockLedger.page(start, limit)`) and reports `total_movements` from
  `movement_count`. Its cursor is the same strict non-negative `seq` cursor
  `query_movements` parses (`queries._movement_cursor_seq`: `"0"` and any
  omitted cursor start at the beginning, anything non-numeric or negative is
  `VALIDATION`), `next_cursor` is the `seq` of the last movement handed out and
  `None` once nothing follows; each movement keeps `export_ledger`'s exact
  five-key `Movement.to_dict` shape. `get_system_stats`,
  `export_ledger_paged` and `get_state_digest` are reads, so they carry no
  `OP_POLICIES` entry and are allowed for any valid actor.
- **State digest:** `get_state_digest` is the canonical convergence snapshot
  built only from the books that own each figure, so replaying the same events
  in another order yields the same digest. `balances` maps `<bucket>|<sku_id>`
  to its non-zero `quantity_each` for the internal buckets only
  (`ledger.is_internal_bucket`: the `DC:`, `IN_TRANSIT*` and `STORE:` prefixes)
  and `credit_used` maps `<store_id>|<supplier_id>` to its non-zero base-currency
  amount; both omit zero entries, as `po_statuses` omits nothing; every mapping
  is emitted in sorted key order, and `outbox_count`/`movement_count` are the
  owning books' lengths.
- **Buckets:** names come only from `ledger` — `EXTERNAL_VENDOR`,
  `OUTBOUND_CONSUMED`, `LOSS:EXPIRED`, `IN_TRANSIT`, `IN_TRANSIT_INTER_DC`,
  `dc_available_bucket(dc_id) == f"DC:{dc_id}:AVAILABLE"`,
  `dc_reserved_bucket(dc_id) == f"DC:{dc_id}:RESERVED"`,
  `dc_quarantine_bucket(dc_id) == f"DC:{dc_id}:QUARANTINE"`,
  `store_on_hand_bucket(store_id) == f"STORE:{store_id}:ON_HAND"`,
  `vendor_credit_bucket(supplier_id) == f"VENDOR_CREDIT:{supplier_id}"`,
  `region_transit_bucket(from_dc_id, to_dc_id) ==
  f"IN_TRANSIT_REGION:{from_dc_id}:{to_dc_id}"` and
  `LOSS_UNSELLABLE` (`LOSS:UNSELLABLE`).
  Stock-in and dock receipts credit a DC bucket from the external vendor;
  stock-out debits it to the outbound sink; a PO moves stock from AVAILABLE to
  RESERVED; a dispatch moves it from RESERVED to `IN_TRANSIT`; a store receipt
  moves it from `IN_TRANSIT` to the store's ON_HAND bucket; an inter-DC
  transfer moves it AVAILABLE -> `IN_TRANSIT_INTER_DC` -> destination AVAILABLE;
  an inter-region transfer moves it AVAILABLE ->
  `IN_TRANSIT_REGION:<from>:<to>` -> destination AVAILABLE;
  an expired lot's remaining stock moves AVAILABLE -> `LOSS:EXPIRED`; a
  discrepant store receipt splits `IN_TRANSIT` into the store's ON_HAND bucket
  and `LOSS:UNSELLABLE`; an RMA moves the store's ON_HAND into
  `DC:<dc>:QUARANTINE` and from there either back to AVAILABLE or out to
  `VENDOR_CREDIT:<supplier>`.
- **Atomic bucket transfers:** `StockLedger._record_transfer` is the single
  implementation of "aggregate lines per SKU, check every balance, mint movement
  ids, append" used by `record_reservations`, `record_dispatch`,
  `record_store_receipt` and both legs of
  an inter-DC transfer (`record_dc_transfer_dispatch` /
  `record_dc_transfer_arrival`). Coverage checks live in `_require_coverage` and
  the append itself in `_append_transfer_movements`; `_record_transfer_by_line`
  reuses both but keeps one movement per line (never aggregated), which is what
  `record_reservations_by_line` needs for per-store grants and per-lot
  reservations and `record_expiry_quarantine` for per-lot write-offs.
  `_append_sourced_legs` is the one append loop underneath `_append_leg_movements`,
  letting each leg leave its own source bucket, which is what a cycle count loss
  needs to draw from available and reserved stock in one step.
- **Atomic stock-out:** the ledger checks the DC balance before appending, so an
  overdraw raises `INSUFFICIENT_STOCK` with no movement and no balance change.
- **Quantities in EACH:** every conversion multiplies a strict-int quantity by
  the `EACH` count of one `uom.PackConfig` (`uom.convert_to_each`, the only
  conversion arithmetic). Operations with no vendor dimension use the SKU's own
  pack (`uom.sku_pack`); the operations below resolve it through
  `vendor_packs.VendorPackService.resolve`.
- **Vendor-specific pack sizes:** `vendor_packs.VendorPackService` owns the
  registered `(sku_id, supplier_id) -> (units_per_case, cases_per_pallet)`
  overrides and the one resolution rule: an omitted/`None` `supplier_id` (or the
  SKU's default `supplier_id`) converts with the SKU's own pack, any other
  supplier must carry a registered vendor pack for that SKU, and an unknown or
  unlinked pair raises `VALIDATION` (`supplier_mismatch`) before any state,
  ledger or credit change.
  `register_vendor_pack` requires a registered SKU and supplier, strict
  `int > 0` pack sizes, and rejects a second pack for the same pair
  (`CONFLICT`, including the SKU's default supplier, whose pack already
  exists). `convert_uom`, `receive_lot` and each `submit_po` line accept an
  optional `supplier_id` (validated once by `validation.optional_text`);
  `create_supplier_po` accepts any supplier linked to the SKU and converts with
  that supplier's pack, and `receive_supplier_goods` converts with the supplier
  PO's own `supplier_id` pack.
- **Order multiples & MOQ:** `order_rules.OrderRuleBook` alone holds the
  configured per-SKU `order_multiple_each` (default 1) and per-`(sku_id,
  supplier_id)` `moq_each` (default 1); `OrderRulesService` validates and
  exposes them, and its helpers are the only enforcement arithmetic
  (`floor_to_multiple`, `require_exact_multiple`, `require_minimum`).
  `set_sku_order_rules` requires a registered SKU, at least one of
  `order_multiple_each` or `(supplier_id, moq_each)` (one without the other
  rejects), a strict `int >= 1` for every provided value, and an MOQ supplier
  that passes `VendorPackService.resolve` (the SKU's default supplier or a
  registered vendor pack); updating one setting preserves the other, and the
  response echoes `sku_id`, `order_multiple_each` and only the configured
  `supplier_moqs`. `submit_po` rejects (atomically, before any DC/credit/ledger
  work) any aggregated per-SKU EACH that is not an exact multiple, and with
  `allow_split` floors each SKU's immediate quantity to a whole multiple
  (`floor_to_multiple(min(available, requested), mult)`), backordering the
  remainder and scoring affinity DCs by the sum of those floored immediates.
  `reserve_fefo_po` requires its EACH to be an exact multiple (individual lots
  need not be), and `allocate_fair_share` requires every `requested_each` to be
  an exact multiple and rations in whole units (`available_each // mult`,
  `requested_each // mult`) with the same weighted rounds and priority
  tie-break, so grants are multiples of `mult` and any remainder `< mult` stays
  in `DC:<dc>:AVAILABLE`. `create_supplier_po` requires the converted
  `ordered_each` to be `>= moq_each` for its `(sku_id, supplier_id)` and an
  exact multiple of that supplier's `units_per_case` (whole supplier cases),
  rejecting atomically.
- **Per-supplier credit policy:** credit is enforced per `(store_id,
  supplier_id)` bucket, never as one pool per store. A PO line's supplier is
  `line.supplier_id` when the request names one, else the SKU's registered
  `supplier_id` (`replenishment.line_supplier_id`, resolved once by
  `aggregate_requested_lines`, which sums lines per `(sku_id, supplier_id)` so a
  PO can carry one SKU from two suppliers without mixing buckets;
  `replenishment.serialized_lines` is the one owner of the serialized line shape
  and merges those supplier-split lines back per SKU, so every reported `lines`
  list still holds one entry per SKU with the summed EACH).
  `replenishment.supplier_charges` is the only place a PO's cost is split per
  supplier; `CreditBook.require_charges` checks every touched bucket before any
  is charged, `charge_all` charges them and `refund_all` reverses them (each
  bucket floored at 0), so a multi-supplier PO is atomic in both directions.
  `submit_po` (whole requested cost per supplier even under `allow_split`, while
  only the immediate child's sellers are charged), `reserve_fefo_po` (the SKU's
  registered supplier), `vmi_replenish` (the config's supplier) and
  `receive_cross_dock` (the supplier PO's supplier) all charge through it, and
  each `PurchaseOrder` remembers the exact `CreditCharge`s it booked (kept out
  of `to_dict`, like the per-line prices) so `cancel_po`, `amend_po`, expiry and
  `dispose_rma` refund the very buckets that were charged. `dispose_rma` still
  reports `store_credit_used` as `CreditBook.total_used`, the sum of every
  supplier bucket of that store. `set_supplier_credit` (`ADMIN`/`SYSTEM` only)
  overrides one pair's limit without touching other pairs or existing usage;
  `get_supplier_credit` reports the effective limit, `credit_used` and
  `available_credit = credit_limit - credit_used`.
- **PO submission:** `handlers._require_po_draft` checks request shape only;
  `ReplenishmentService.submit` owns every business rule. Repeated lines are
  aggregated in first-seen order per `(sku_id, supplier_id)` (each line
  converted with its own optional line `supplier_id` pack; `serialized_lines`
  reports them merged per SKU) before pricing
  (`lines_original_cost`, every EACH at its own line price, then converted to
  USD at the locked rate), the per-supplier credit check
  (`CreditBook.require_charges` over `supplier_charges`, cumulative and atomic
  across every touched bucket) and availability check. All checks run before
  any mutation, and the ledger's
  `record_reservations` validates every SKU before appending, so a rejected PO
  changes nothing. Movement ids for reservations are minted by the ledger.
- **Split / backorder submission:** `submit_po` accepts an optional strict-bool
  `allow_split` (validated once by `validation.optional_bool`, default `False`).
  With it, `ReplenishmentService._submit_split` is the single owner of the
  behaviour: the DC is the explicit one or the non-frozen affinity DC that can
  serve the most EACH now (ties by affinity order, else `INSUFFICIENT_STOCK`),
  any frozen PO SKU at the chosen DC rejects with `FROZEN`, and credit is
  checked against the whole order per supplier (`charges_of(lines, money)`)
  while only the immediately reservable EACH (`charges_of` of the immediate
  lines) is ever charged. `_partition` divides the
  aggregated lines per SKU into `min(max(0, available), requested)` immediate and
  the shortfall as backordered, so: all available -> one `RESERVED` PO charging
  `full_cost`; partially available -> children `<po>-A` (`RESERVED`, immediate
  lines/cost) and `<po>-B` (`BACKORDERED`, shortfall lines priced at their own
  line prices, no ledger or credit effect) stored under a root `SPLIT` PO whose
  `children` lists both ids, `total_cost` is the immediate cost and `lines` stay
  the original aggregated lines; nothing available -> one `BACKORDERED` PO with
  `total_cost = 0`. `children` appears in a PO's serialized dict only when the PO
  actually has children (a split root), so every other PO keeps the plain shape.
  Child ids are checked free before any mutation, and every PO
  (root and child) lives in `PurchaseOrderBook`, so `get_po` and
  `ingest_wms_dispatch` treat `RESERVED` children like any other PO.
- **DC affinity routing:** `AffinityService` alone owns the per-store
  `dc_priority` lists (replaced wholesale by `set_store_dc_affinity`, which
  requires a registered store and a non-empty list of unique registered DCs).
  `submit_po` takes `dc_id` as optional: when provided (non-`None`) the single-DC
  rules are unchanged; when omitted or `None`, `ReplenishmentService._resolve_dc`
  picks the first DC of the store's priority list with no frozen PO SKU and
  enough `DC:<dc>:AVAILABLE` stock for every aggregated line, else rejects with
  `INSUFFICIENT_STOCK` before any ledger or credit effect. `AffinityService` is
  shared by `ReplenishmentService` and the handlers through the composition root.
- **Supplier PO lifecycle:** `CREATED -> ACKNOWLEDGED -> PARTIALLY_RECEIVED* ->
  RECEIVED`. Allowed source statuses live once in `inbound`
  (`ACKNOWLEDGEABLE_STATUSES`, `RECEIVABLE_STATUSES`); any other transition
  raises `INVALID_STATE`. `create` requires the request supplier to supply the
  SKU — the SKU's registered supplier or one with a registered vendor pack
  (`VALIDATION`, decided by `VendorPackService.resolve`) — and stores
  `ordered_each`.
- **Receipts:** `InboundService.receive` checks the duplicate `grn_id`, the PO
  status and the over-receipt invariant (`received_each + quantity_each <=
  ordered_each`, else `INVALID_STATE`) before touching anything, then credits
  `EXTERNAL_VENDOR -> DC:<dc>:AVAILABLE` via `StockLedger.record_receipt`, which
  mints the movement id (`RECEIPT-<n>`) so the ledger stays the only owner of
  movement-id uniqueness. A rejected receipt changes no state.
- **Ownership of state:** `CreditBook` alone holds `credit_used` per
  `(store_id, supplier_id)` bucket and the per-pair limit overrides (effective
  limit = override if set, else the store's registered `credit_limit`);
  `PurchaseOrderBook` alone holds store POs, `SupplierPoBook` alone holds
  supplier POs, `GoodsReceiptBook` alone holds dock receipts and
  `DispatchEventBook` / `StoreReceiptBook` alone hold remembered dispatch and
  store-receipt successes — all frozen
  records, replaced wholesale on transition and handed out as fresh dicts.
- **Materialized vs replayed balances:** `StockLedger` exposes both views of a
  bucket total — `balance` (the materialized projection every rule reads) and
  `replayed_balance` (the total implied by replaying the append-only movement
  log). `inject_drift` moves only the materialized side and appends nothing;
  `rebuild_balance` overwrites the materialized side with the replayed total.
  Net-delta arithmetic per bucket lives once in `replayed_balance`.
- **Reconciliation:** `ReconciliationService` compares the materialized and
  replayed totals of `DC:<dc>:AVAILABLE` and `DC:<dc>:RESERVED`
  (`BucketComparison.diverges`). Any divergence freezes the `(dc_id, sku_id)`
  location in `FreezeRegistry`; `rebuild_projection` restores both buckets from
  the ledger and lifts the freeze. `FreezeRegistry` is the single owner of
  frozen locations, shared with `ReplenishmentService` through the composition
  root, and `submit_po` rejects (`FROZEN`) any PO touching a frozen
  location before credit is checked or stock is reserved, so the rejection is
  atomic.
- **Idempotent outbound events (dispatch & store receipt):** the two ops share
  the `ShipmentEventDraft` shape (`event_id`, `idempotency_key`, `po_id`,
  `shipment_id`, all validated once by `handlers._require_shipment_event_draft`)
  and one `EventBook` implementation keyed by *both* `event_id` and
  `idempotency_key`; each op owns its own book (`DispatchEventBook`,
  `StoreReceiptBook`), so replaying a remembered event returns the original
  result with zero ledger or state effects, only successes are remembered, and a
  rejection never is. `EventBook.find` is the one replay rule: a replay is
  honoured only when *both* keys resolve to the very same remembered event and
  its `po_id`/`shipment_id` payload matches, so reusing a seen `event_id` or
  `idempotency_key` with the other key new, with a different event's key or
  with a different payload raises `IDEMPOTENCY_CONFLICT` before any lookup or
  mutation (zero state change). `DispatchEventBook` also remembers the shipment
  each PO left on and `StoreReceiptBook` the receipt still awaiting its
  dispatch, so no module reaches into another's state. Arrival order never
  matters: a dispatch
  on a `RESERVED` PO moves `RESERVED -> IN_TRANSIT` and parks the PO in
  `DISPATCHED`, and the later receipt moves `IN_TRANSIT -> STORE:<store>:ON_HAND`
  and parks it in `DELIVERED`; a receipt on a `RESERVED` PO appends nothing,
  remembers `(po_id, shipment_id)` and parks the PO in
  `RECEIPT_PENDING_DISPATCH` (`anomaly: "OUT_OF_ORDER_RECEIPT"`), and the later
  dispatch runs both legs in shipment order and ends in `DELIVERED`. Every
  receipt and dispatch checks the `shipment_id` against the one its counterpart
  pinned (`shipment_mismatch`, `VALIDATION`, zero ledger effect), `IN_TRANSIT`
  can never go
  negative, and both paths converge on the same balances and movement sequence.
  `PurchaseOrderBook` is shared by `ReplenishmentService`, `DispatchService` and
  `StoreReceiptService` through the composition root, keeping the book the sole
  owner of PO records.
- **Inter-DC transfers:** `DcTransferService` + `DcTransferBook` own the
  `IN_TRANSIT -> COMPLETED` lifecycle (`COMPLETABLE_STATUSES` holds the only
  allowed source status). `initiate` checks the duplicate `transfer_id`, both
  registered and distinct DCs, the registered SKU and both frozen locations
  before the ledger moves the quantity out of `DC:<from_dc>:AVAILABLE` into
  `IN_TRANSIT_INTER_DC` (insufficient source stock raises `INSUFFICIENT_STOCK`
  with no movement appended); `complete` re-checks the transfer status and the
  destination freeze before moving the same quantity into
  `DC:<to_dc>:AVAILABLE`, so a rejected transfer leaves the ledger and the book
  untouched. The stored transfer serializes to exactly
  `transfer_id`/`from_dc_id`/`to_dc_id`/`sku_id`/`quantity_each`/`status`.
- **Priority fair-share allocation:** `allocate_fair_share` is the only rationer
  of scarce stock. `FairShareService.allocate` checks the duplicate
  `allocation_id`, the registered DC and SKU, the `(dc_id, sku_id)` freeze and
  the unique registered stores of `requests` (duplicates raise
  `VALIDATION`) before anything is reserved; every demand is converted to
  EACH with `uom.convert_to_each`. `allocation.ration_each` owns the arithmetic
  and nothing else computes it: the full request is granted whenever the pool
  covers it, otherwise the pool is handed out in whole-Each weighted rounds
  (`(pool * weight) // active_weight_sum`, floored, capped at remaining need,
  over the still-unsatisfied stores) until a round grants nothing, and the
  leftover EACH are then given one at a time walking the unsatisfied stores in
  `(-weight, store_id)` order. Only positive grants move stock, each as its
  own `AVAILABLE -> RESERVED` movement in request order
  (`StockLedger.record_reservations_by_line`), and the response lists one entry
  per requested store — satisfied or not — in request order.
- **Fair-share weighting policies:** `allocate_fair_share` takes an optional
  `policy` from `allocation.FAIR_SHARE_POLICIES`: `TIER_WEIGHTED` (the default)
  weighs every demand by `tiers.tier_weight`, and `PROPORTIONAL_TO_CONSUMPTION`
  weighs it by `max(1, trailing_7d_consumed_each)` — that store's consumption of
  the SKU over `[as_of_date - 6, as_of_date]` read through the shared
  `vmi.ConsumptionBook.trailing_each` (`allocation.ConsumptionWindow` is the
  narrow port the service sees, and `vmi.CONSUMPTION_WINDOW_DAYS` the one
  7-day window). The window ends on the request's `as_of_date`, else the
  business clock (`clock.resolve_as_of_date`, rejecting when both are unset);
  the tier-weighted default never needs a date. Both policies feed the very same
  `ration_each`, whose leftover order uses the resolved weights.
- **Allocation policies & `place_order`:** `policies.AllocationPolicyBook` alone
  owns the allocation policy of the system: one global policy, defaulting to
  `ALL_OR_NOTHING`, plus per-DC overrides. `policies.parse_scope` is the only
  scope rule (`GLOBAL`, or `DC:<dc_id>` whose DC must be registered, else
  `NOT_FOUND`), and a DC resolves to its own policy when it has one, else to the
  global one — which is what `get_allocation_policy("DC:<id>")` reports.
  `place_order` is the one store-order entry point: the request's optional
  `policy` wins, otherwise the policy of the `dc_id` it names, otherwise the
  global one. `ALL_OR_NOTHING` submits the PO with `allow_split=False`,
  `SPLIT_ALLOWED` with `allow_split=True` (both through the very same
  `ReplenishmentService.submit` the legacy `submit_po` uses), and `FEFO_STRICT`
  reserves it through `LotService.reserve_fefo_po` from a single-line `lines`
  entry or direct `sku_id`/`quantity`/`unit` fields. The response is that
  underlying data plus `policy_applied`. `submit_po`, `reserve_fefo_po` and
  `allocate_fair_share` keep their own behaviour untouched, so the legacy ops
  never consult the book.
- **Lot expiry & FEFO:** dates are validated once by `validation.require_iso_date`
  (strict 10-character `YYYY-MM-DD`, calendar-checked, canonical rendering
  required). `lots.is_expired` / `lots.is_eligible` are the only owners of the
  boundary rule: a lot is expired on `as_of_date` when `expiry_date <=
  as_of_date` and reservable only while `expiry_date > as_of_date`. `LotBook`
  alone owns lot records (`available_each`, `reserved_each`, `expired_each`),
  always handed out as frozen `Lot` records. `receive_lot` credits
  `EXTERNAL_VENDOR -> DC:<dc>:AVAILABLE` under a ledger-minted movement id
  (`StockLedger.record_lot_receipt`) and stores the lot at that EACH quantity.
  `reserve_fefo_po` checks the duplicate PO id, registration, freeze, credit and
  eligible lot coverage (`lots.allocate_fefo` walks `(expiry_date, lot_id)`,
  never touching expired or untracked stock) before anything is written; it then
  appends one `AVAILABLE -> RESERVED` movement per consumed lot, shifts each
  lot's EACH from available to reserved, charges the reservation's base-currency
  cost (`quantity_each * unit price`, converted at the locked FX rate)
  to the SKU's registered supplier bucket through the shared `CreditBook` and
  stores a `RESERVED` single-line PO in the
  shared `PurchaseOrderBook` so `get_po` and `ingest_wms_dispatch` treat it like
  any other PO. `quarantine_expired_lots` writes every expired lot with
  `available_each > 0` off to `LOSS:EXPIRED` (`StockLedger.record_expiry_quarantine`,
  one movement per lot), zeroing its available and growing `expired_each`; lots
  already at zero available are omitted from the response, which is sorted by
  `lot_id`.
- **Lot identity & recall:** `Lot` tracks the whole lifecycle in EACH —
  `available_each`, `reserved_each`, `in_transit_each`, the per-store
  `store_balances`, `quarantined_each`, `expired_each` and a `status`
  (`ACTIVE` -> `RECALLED`) — so `get_lot_trace` always conserves the quantity
  received (`store_breakdown` is the positive store balances, sorted by store).
  `LotBook` is the only owner of that state: `dispatch_po` shifts a FEFO PO's
  remembered lot allocations from reserved to in-transit,
  `receive_po` lands them on the PO's store on-hand balance (and consumes the
  allocations), and `LotService._reserve_lot`/`release_po_allocations` keep them
  in step with the ledger. `DispatchService` and `StoreReceiptService` call
  those hooks after the ledger moves, so lot identity follows exactly the
  `RESERVED -> IN_TRANSIT -> STORE:<store>:ON_HAND` path (including the
  out-of-order receipt path). Only an `ACTIVE` lot is allocatable
  (`lots.is_allocatable`, shared by `reserve_fefo_po` and recall re-picks), and
  a recalled lot never appears as available in `get_atp`. `recall_lot`
  (`ADMIN`/`SYSTEM` only) marks the lot `RECALLED`, moves its available stock,
  each `RESERVED` FEFO PO's holding and every store's on-hand into
  `DC:<dc>:QUARANTINE` (store stock under the auto-created RMA
  `RCL-<lot_id>-<store_id>`), and leaves in-transit stock in `IN_TRANSIT`
  (`in_transit_flagged_each`) until its store receipt. Each affected PO is
  re-picked in FEFO order from other eligible `ACTIVE` lots (expired against the
  business clock when it is set) or, when those cannot cover it, has its
  remaining non-recalled allocations released, its credit refunded and is parked
  `BACKORDERED` with `total_cost = 0`; one `LOT_RECALLED` outbox event is
  published. A missing or unknown `lot_id` is `NOT_FOUND`, a second recall
  `INVALID_STATE` and an empty `reason` `VALIDATION`.
- **Available-to-promise:** `get_atp` is a pure read: `atp.AtpService` shares the
  very books the owning services write to (ledger, `PurchaseOrderBook`,
  `SupplierPoBook`, `DcTransferBook`, `LotBook`) and mutates none of them.
  `available_each` is the materialized `DC:<dc>:AVAILABLE` balance minus the
  `available_each` of lots expired on `as_of_date` (the boundary rule is
  `lots.is_expired`; `as_of_date` is optional via `validation.optional_iso_date`,
  which reuses `require_iso_date`, and defaults to the business clock through
  `clock.resolve_optional_as_of_date` \u2014 so it stays unfiltered while the clock
  is unset). `inbound_po_each` is `SupplierPoBook.open_remaining_each`
  (`ordered_each - received_each` over supplier POs at the location in
  `inbound.INBOUND_STATUSES`), `in_transit_in_each` is
  `DcTransferBook.in_transit_to_each` (transfers whose destination is the
  location and whose status is `transfers.TRANSFER_STATUS_IN_TRANSIT`), and
  `backordered_each` is `PurchaseOrderBook.backordered_each` (the SKU's line EACH
  over `BACKORDERED` POs at the DC \u2014 a split root is `SPLIT`, so only its
  `-B` child counts, no double-count). `reserved_each` is reported but
  never folded into `atp.net_atp_each` because reserved stock has already left
  the available bucket. The `lots` list keeps lots with `available_each > 0` that
  still count on `as_of_date`, sorted by `(expiry_date, lot_id)`. Each book
  owns the location query behind those figures (`SupplierPoBook.orders_at` /
  `open_remaining_each`, `PurchaseOrderBook.orders_at` / `backordered_each`,
  `DcTransferBook.transfers_to` / `in_transit_to_each`), so neither the ATP query
  nor a replenishment run reaches into another module's private state.
- **Store receipt discrepancies:** `record_store_discrepancy_receipt` closes the
  dispatch it was shipped on, so the PO must be `DISPATCHED`
  (`discrepancies.DISCREPANCY_RECEIVABLE_STATUSES` holds the only allowed source
  status) and carry a line for the SKU; `replenishment.line_quantity_each` is
  the only reader of a PO line's EACH for one SKU (zero means the SKU is not on
  the order at all). `short_each = shipped_each - good_each - damaged_each` and
  `loss_each = damaged_each + short_each`, so `good_each + loss_each ==
  shipped_each` — units are conserved exactly.
  `StockLedger.record_discrepancy_receipt` checks `IN_TRANSIT` coverage on the
  combined quantity before appending and writes one movement per positive leg
  (good -> the store's ON_HAND bucket, loss -> `LOSS:UNSELLABLE`), never a
  zero-quantity movement; it reuses the shared `_append_leg_movements` that
  single-destination transfers also use. The PO parks in
  `DELIVERED_WITH_DISCREPANCY` when `loss_each > 0`, else `DELIVERED`, and
  `DiscrepancyReceiptBook` is the sole owner of used `receipt_id`s
  (`CONFLICT`), checked before any other rule.
- **RMAs:** `create_rma` (`RmaService.create`) checks the duplicate `rma_id`,
  the registered store/DC/SKU, converts to EACH with `uom.convert_to_each` and
  lets the ledger move the store's `STORE:<store>:ON_HAND` into
  `DC:<dc>:QUARANTINE` (insufficient store stock raises `INSUFFICIENT_STOCK`
  with no movement appended), booking `total_credit = quantity_each *
  unit_credit` and `status = IN_QUARANTINE`. `dispose_rma` resolves the
  disposition through one table (`RmaService._dispositions`, its keys are
  `rma.ALLOWED_DISPOSITIONS`) after checking `rma.DISPOSABLE_STATUSES`, so a
  second disposal always rejects with `INVALID_STATE`: `RESTOCK` re-checks the
  `(dc_id, sku_id)` freeze in `FreezeRegistry` (`FROZEN`) and moves the
  stock back to `DC:<dc>:AVAILABLE`, `RETURN_TO_VENDOR` moves it to
  `VENDOR_CREDIT:<sku.supplier_id>`. Either way `CreditBook.release` reverses
  the booked credit from the SKU's supplier bucket (floored at zero) and the
  response reports `store_credit_used` as `CreditBook.total_used`, the sum of
  every supplier bucket of that store. `RmaBook` alone owns RMA
  records, always handed out as frozen `Rma` records serializing to exactly
  `rma_id`/`store_id`/`dc_id`/`sku_id`/`quantity_each`/`total_credit`/`reason`/`status`
  (plus `store_credit_used` on a disposal).
- **PO cancellation & amendment:** `po_changes.PoChangeService` owns both.
  `cancel_po` rejects any status outside `CANCELLABLE_STATUSES` (so a duplicate
  cancel, a dispatched/delivered/receipt-pending PO and any frozen/legacy state
  change nothing): a `RESERVED` leaf releases `DC:<dc>:RESERVED ->
  DC:<dc>:AVAILABLE`, restores its FEFO lot allocations through
  `LotBook.release_po_allocations`, refunds the `CreditCharge`s the PO recorded
  via `CreditBook.refund_all` and parks `CANCELLED`; a `STAGED` leaf releases
  `DC:<dc>:OUTBOUND_STAGING -> DC:<dc>:AVAILABLE` and refunds its recorded
  charge; a `BACKORDERED` leaf changes no stock or credit. A `SPLIT` or
  `PARTIALLY_CANCELLED` root validates every non-cancelled child, checks the
  aggregate source-bucket coverage once and only then cancels all children and
  the root, so a single un-cancellable child (e.g. `DISPATCHED`) rejects the
  whole cascade. Cancelling a split child rewrites the root to `CANCELLED` when
  every child is cancelled, else `PARTIALLY_CANCELLED` (`PurchaseOrderBook.parent_of`
  is the only root lookup). `amend_po` accepts only a `RESERVED` leaf with no
  FEFO lot allocations (`LotBook.has_po_allocations`), aggregates request lines
  through the shared `replenishment.aggregate_requested_lines`, rejects new
  SKUs, increases, order-multiple violations, an empty result and zero net
  reduction before any mutation, then releases the per-SKU deltas from RESERVED
  (movement prefix `AMENDMENT`), refunds the per-supplier reductions
  (`replenishment.charge_reductions`) and rewrites the lines in existing SKU
  order (each keeping its supplier) plus the recalculated `total_cost` and
  `credit_charges`.
- **Allocation release & dispatch interaction:** `FairShareService.release`
  only accepts an existing `ACTIVE` allocation (`NOT_FOUND` / `INVALID_STATE`
  otherwise), moves every positive grant from `DC:<dc>:RESERVED` back to
  `DC:<dc>:AVAILABLE` as one movement per grant (`StockLedger.record_allocation_release`)
  and marks it `RELEASED`. A `CANCELLED` PO is absent from
  `dispatch.DISPATCHABLE_STATUSES`, so only a new dispatch event is rejected
  (`INVALID_STATE`); replaying a remembered dispatch event still returns its
  cached result from the event book before the status check, with zero ledger
  effect.
- **Actor authorization:** `auth.OP_POLICIES` is the single table of who may run
  each mutating operation, and `auth.Authorizer.guard_all` wraps every
  registered handler with its op's check at the composition root, so the check
  always runs before a handler can read further or mutate anything (an op
  absent from the table is a read and is never authorized). `auth.parse_actor`
  validates the optional `actor` (`{"type", "id"}`, `ACTOR_TYPES`) once: an
  omitted or `None` actor is `SYSTEM`, and a malformed shape or unknown type is
  `VALIDATION`. `ADMIN` and `SYSTEM` may run everything; `WMS` actors are
  admitted unscoped by the warehouse ops; `STORE` and `SUPPLIER` actors are
  admitted only by their ops and must match the identity named by the policy's
  scope, resolved through the books that own the records (`store_id` /
  `supplier_id` of the request, the PO's `store_id`, or the supplier PO's
  `supplier_id`). A rejected actor raises `FORBIDDEN` with zero state,
  ledger or credit effect. `guard_all` fails loudly when a policy names an
  unregistered op, so the table and the registration stay in step.
- **Vendor-managed inventory:** `VmiConfigBook` alone owns configs keyed by
  `(supplier_id, store_id, sku_id)` (`set_vmi_config` replaces any prior one) and
  `ConsumptionBook` alone owns accumulated consumption per
  `(store_id, sku_id, day)`; `VmiService.set_config` requires the registered SKU,
  supplier, store and DC and validates the supplier/SKU link with the one pack
  resolution rule (`VendorPackService.resolve`, `VALIDATION`).
  `report_store_consumption` adds one day's `consumed_each` and reports that
  day's running total. `vmi_replenish` resolves `as_of_date` from the request or
  the business clock (`clock.resolve_as_of_date`, rejecting when both are unset),
  converts the quantity with the config supplier's pack, and caps it at
  `ConsumptionBook.trailing_each(...) * cover_days // 7` over the inclusive
  7-day window ending on `as_of_date` (the only place the cap is computed).
  Every rule (unique `po_id`, configured triple, cap, order multiple, freeze,
  `DC:<dc>:AVAILABLE` coverage, the config supplier's credit bucket) is checked
  before anything moves, then the reservation, the credit charge and a
  `RESERVED` single-line store PO in `PurchaseOrderBook` make it
  indistinguishable from a `submit_po` PO for `get_po`, `ingest_wms_dispatch`
  and `cancel_po`.
- **Event outbox & settlement:** `outbox.EventOutbox` alone owns the append-only
  event log and the acknowledged cursor: `append` mints the next `seq`
  (`1, 2, 3, ...`, strictly gap-free) and every event is an immutable
  `OutboxEvent` (`seq`/`event_type`/`entity_id`/`store_id`/`dc_id`/`sku_id`/
  `quantity_each`/`amount`). Exactly one event is appended per successful
  transition, by the service that owns the transition and only after its state,
  ledger and credit effects have all been applied, so a rejected call and a
  replayed idempotent dispatch/receipt event append nothing: `PO_RESERVED`
  (`ReplenishmentService._reserve_and_store` \u2014 the plain PO or its `-A` child,
  `LotService.reserve_fefo_po`, `VmiService.replenish`), `PO_STAGED`
  (`CrossDockService.receive`), `PO_CANCELLED` (one per leaf PO
  `PoChangeService` cancelled), `PO_AMENDED` (`PoChangeService.amend`),
  `PO_EXPIRED` (`PoChangeService.expire`), `PO_DISPATCHED` (`DispatchService`),
  `GOODS_RECEIVED` (`StoreReceiptService._receive`, i.e. only when the status
  becomes `DELIVERED`), `DISCREPANCY_RECORDED` (`DiscrepancyReceiptService.record`,
  `quantity_each = damaged + short`, `amount = loss * unit_price`),
  `RMA_CREATED`/`RMA_DISPOSED` (`RmaService`), `SPO_RECEIVED`
  (`InboundService.receive`, `amount = 0`) and `LOT_RECALLED`
  (`LotService.recall_lot`, `quantity_each` = the EACH quarantined by that
  recall, `amount = 0`). `outbox.single_sku_id` is the one
  rule for the single `sku_id` field: set when every line of the record agrees
  on one SKU, else `None`. `get_outbox` pages `seq > after_seq` (default 0) by
  `limit` (default 100) and reports `last_seq`/`acked_seq`; `ack_outbox` (an
  `ADMIN`/`SYSTEM` op) moves the cursor within `acked_seq <= seq <= last_seq`;
  `get_settlement` requires a registered store and derives `dispatched_cost`
  (`PO_DISPATCHED` amounts), `rma_credits` (`RMA_DISPOSED`), `discrepancy_credits`
  (`DISCREPANCY_RECORDED`) and `net_payable = dispatched_cost - rma_credits -
  discrepancy_credits` from that store's events.
- **Cycle counts:** `cycle_counts.CycleCountService` alone owns count
  reconciliation (`CycleCountBook` alone owns the used `count_id`s, checked
  before any other rule, and a count is recorded only on success).
  `expected_each` is the sum of the *materialized* `DC:<dc>:AVAILABLE` and
  `DC:<dc>:RESERVED` balances, each floored at zero, so a count always corrects
  the projection the ledger exposes rather than the replayed one; the op is
  deliberately allowed on a frozen `(dc_id, sku_id)` because that is exactly how
  physical reality is put back into a diverged projection. A zero variance moves
  nothing and appends no event; a gain stocks in from `EXTERNAL_ADJUSTMENT`
  (an external, unbounded bucket like `EXTERNAL_VENDOR`) via
  `StockLedger.record_adjustment_gain`. A loss first writes off
  `take_avail = min(max(0, available), loss)` from `DC:<dc>:AVAILABLE` and the
  location's `available_each > 0` lots in the one shared FEFO order
  (`lots.allocate_fefo`), then writes the remaining loss off `DC:<dc>:RESERVED`
  through the single `StockLedger.record_adjustment_loss` call and shortens the
  newest active reservations (`PurchaseOrderBook.reserved_with_sku_newest_first`,
  reverse creation order): `CycleCountService._short_pick_plans` divides the
  remaining loss across those `RESERVED` POs, and each one is cut by
  `min(line EACH, still needed)`, re-priced
  (`total_cost = total EACH * unit_price`), re-charged
  (`supplier_charges(new lines, unit_price)`), refunded through
  `CreditBook.refund_all` over `replenishment.charge_reductions` (each bucket
  floored at zero, reporting what was actually reversed), has its FEFO lot
  reservations dropped newest-lot-first by `LotBook.short_pick_po_allocations`
  and parks `SHORT_PICKED`. A `SHORT_PICKED` PO is absent from every
  cancelling/amending/dispatching status list. A non-zero variance appends one
  `CYCLE_COUNT_ADJUSTED` event (`entity_id = count_id`, `store_id = None`,
  `quantity_each = abs(variance_each)`, `amount = 0`).
- **Regional partitioning:** every DC carries its registered `region`; a store's
  region is optional and lives only in `regions.StoreRegionBook`
  (`set_store_region`, `ADMIN`/`SYSTEM` only), so a store with no assignment
  stays unrestricted and every pre-regional behaviour is unchanged. The one
  access rule is `regions.require_store_region_access`, enforced on `submit_po`
  (against an explicit `dc_id`), `reserve_fefo_po` and `allocate_fair_share`
  (checked for every requested store before a single grant is reserved, so a
  cross-region allocation rejects atomically); each is skipped when the request
  carries `allow_cross_region: true`, a strict bool validated once by
  `validation.optional_bool`. Automatic DC selection
  (`ReplenishmentService._candidate_dcs`) narrows the store's affinity list to
  the store's own region unless cross-region is allowed, and reports the
  narrowed list when no candidate can serve (`INSUFFICIENT_STOCK`). A regional
  access rejection carries `VALIDATION`.
- **Inter-region transfers:** `region_transfers.RegionTransferService` +
  `RegionTransferBook` own the `IN_TRANSIT -> COMPLETED` lifecycle
  (`REGION_TRANSFER_COMPLETABLE_STATUSES` holds the only allowed source status)
  through the per-pair `IN_TRANSIT_REGION:<from_dc>:<to_dc>` bucket, so only a
  pair's own shipments share a transit bucket. `initiate` checks the duplicate
  `transfer_id`, both registered DCs in *different* regions
  (`regions.require_distinct_dc_regions`, `INVALID_STATE`), the registered SKU
  and both frozen locations before the ledger moves the quantity out of
  `DC:<from>:AVAILABLE`
  (insufficient source stock raises `INSUFFICIENT_STOCK` with no movement
  appended); `complete` re-checks the status and the destination freeze before
  moving the same quantity into `DC:<to>:AVAILABLE`. `initiate_dc_transfer`
  keeps plain rebalancing inside one region and rejects a cross-region pair
  through `regions.require_shared_dc_region` (`INVALID_STATE` too), so crossing
  regions always goes through the two-phase pair. Both ops are
  `WMS`/`ADMIN`/`SYSTEM`.
- **Region summary:** `get_region_summary` is a pure read over the very ledger
  and region transfer book their owners write to
  (`region_summary.RegionSummaryService`): `dc_available_each` /
  `dc_reserved_each` sum `DC:<dc>:AVAILABLE` / `DC:<dc>:RESERVED` over every DC
  of the region (`MasterData.dcs_in_region`), and
  `in_transit_outbound_each` / `in_transit_inbound_each` sum `quantity_each`
  over the region's still-`IN_TRANSIT` transfers of the SKU
  (`RegionTransferBook.in_transit_out_of` / `in_transit_into`, which ignore a
  completed transfer). An unknown region reads zero; the SKU must be registered.
  Any actor (or none) may read it, so the op is absent from `auth.OP_POLICIES`.
- **Seeded batch execution:** `submit_batch` (`ADMIN`/`SYSTEM` only, like every
  administrative op) validates the whole batch before running anything:
  non-empty `batch_id`, a non-empty list of plain-dict `requests` (none of them
  another `submit_batch`, so execution cannot recurse) and a strict-int `seed`.
  `batch.execution_order` is the single permutation rule — a descending
  Fisher-Yates shuffle driven by a 31-bit LCG seeded with `seed & 0x7FFFFFFF` —
  and `BatchService.submit` claims the `batch_id` in `BatchBook` before replaying
  the requests one by one in that order through the system's own `handle`
  (bound after composition via `BatchDispatcher`), so each inner request keeps
  its own actor check, atomicity and domain rules. A failing inner request is
  recorded as a failed `results` entry and never rolls back the requests that
  already succeeded.
- **SKU lifecycle & substitution:** `lifecycle.SkuLifecycleBook` alone owns
  which SKUs are `DISCONTINUED` (and the replacement each names);
  `SubstitutionBook` alone owns each SKU's ordered substitute priority list, so
  `set_substitution` replaces a list wholesale. `discontinue_sku` rejects a
  second discontinuation, a self replacement and an already-discontinued
  replacement (`INVALID_STATE`); `set_substitution` rejects an empty list, a
  self/duplicate substitute, an unknown substitute (`NOT_FOUND`) and a
  discontinued one (`INVALID_STATE`), and the handler validates the strict-`int`
  positive `ratio`. `LifecycleService.require_active` is the one gate a *new*
  order passes — `submit_po`, `reserve_fefo_po` (hence `place_order`'s FEFO
  path), `create_supplier_po` — raising `INVALID_STATE`; POs already stored,
  dispatches, receipts, cancellations and RMAs are untouched, so existing work
  on a retired SKU continues normally. `tradable_available_each` is the single
  owner of "can this stock be promised" (zero while the SKU is discontinued or
  the `(dc, sku)` location is frozen), backing both
  `get_substitutable_atp` (`direct_available_each`,
  `substitute_available_equiv_each = sum(available // ratio)`) and
  `plan_substitution`. `submit_po` takes an optional strict-bool
  `allow_substitution` (default `False`, validated by `validation.optional_bool`)
  which replaces the all-or-nothing reservation with that plan: with an explicit
  `dc_id`, each line takes its own SKU's tradable stock floored to its
  `order_multiple_each`, then its substitutes in priority order, where a
  substitute with `ratio` and `order_multiple_each = m` takes
  `take_equiv = min(rem_equiv, available // ratio)` floored so
  `take_sub = take_equiv * ratio` is a multiple of `m`. Every piece is priced at
  the requested unit price for the original-equivalent EACH it covers and
  charges the supplier that ships it (`lifecycle.plan_charges`), the PO's
  `lines` report the SKUs actually reserved, and an uncovered shortage or
  exceeded credit rejects atomically (`INSUFFICIENT_STOCK` /
  `INSUFFICIENT_CREDIT`) before any ledger, credit or book change. A PO stores
  the substitutions it made (kept out of every other PO's serialized shape), so
  `cancel_po` and expiry refund exactly the buckets a substitution charged.
- **Automated replenishment planning:** `replenishment_planning` owns the
  per-`(dc_id, sku_id)` policy (`0 <= min_each <= max_each`,
  `safety_stock_each >= 0`, all strict ints) and the per-`(supplier_id, sku_id)`
  contracted lead time (strict `int > 0`), both validated against master data
  (`NOT_FOUND`) and overwritten wholesale. A run resolves its date once through
  `clock.resolve_as_of_date` (an explicit date wins, else the clock, else
  reject), then walks the DC's policies in ascending `sku_id` order: a
  discontinued SKU or one frozen at the DC is skipped silently (no PO, no
  `skipped_count`); otherwise the deterministic
  `replenishment_spo_id` (`REPL-<dc>-<sku>-<date>`) is tested **first**, and a
  SKU whose supplier PO already exists is counted in `skipped_count` instead of
  being planned again (the idempotency test has to precede the reorder-point
  gate: the PO the earlier run raised has already lifted the position to
  `max_each + safety_stock_each`, so a repeat would otherwise be invisible).
  The net position
  (`available + open_spo_remaining + inbound_transfer + staged - backordered`)
  is read from the books that own each figure
  (`SupplierPoBook.open_remaining_each`, `DcTransferBook.in_transit_to_each`,
  `RegionTransferBook.in_transit_to_each`, `PurchaseOrderBook.backordered_each`,
  the AVAILABLE and OUTBOUND_STAGING balances) and compared against
  `min_each + safety_stock_each`. A shortfall is covered by
  `needed = (max_each + safety_stock_each) - position_each`, ordered from the
  best-ranked eligible supplier (the SKU's primary supplier plus every supplier
  holding a vendor pack, ranked by
  `(lead_time_days or 999999, base_price_list_price or 999999999, supplier_id)`),
  rounded by `planned_order_each` to whole cases of that supplier's resolved
  pack and up to its `(sku, supplier)` MOQ; the raised PO is stored `CREATED`
  with `received_each = 0` through the book that owns supplier POs.
- **Query & read models:** `queries.QueryService` holds no state and only reads
  `PurchaseOrderBook.all_orders`, `StockLedger.entries`/`bucket_total`,
  `LotBook.all_lots`, `RegionTransferBook.in_transit_*_each` and `MasterData`,
  so a read can never disagree with the books their owners write. Both paged
  queries are keyset-paged in `queries` — the cursor names the sort key of the
  last row handed out, never an offset, so an insert between two fetches cannot
  shift a page: `query_pos` sorts ascending on `po_id` (default) or
  `total_cost`, always tie-breaking on ascending `po_id`, with a
  `<total_cost>:<po_id>` cursor for the cost order and the bare `po_id` for the
  `po_id` order; `query_movements` walks the ledger's append order, where the
  1-based `seq` is the row's position in `StockLedger.entries` and the cursor is
  that `seq` as a string. Cursor segments are parsed strictly (a malformed
  cursor, an unknown `sort_by`, a non-positive or non-strict-int `limit` are all
  `VALIDATION`). `total_matched` always counts every match *before* the cursor
  and `limit`; `next_cursor` is the last returned row's cursor only while more
  matches follow. A movement with `occurred_at = None` matches no date filter,
  the movement-cause filter is read from `cause_op` (because `op` names the
  request's own operation), and `bucket` matches either `from_bucket` or
  `to_bucket`. `inventory_summary` groups over the registered entities (DCs,
  the regions its DCs name, SKUs) and the stored lots, one group per entity in
  ascending id order, with `sku_id` narrowing balances/lots to one SKU
  (`NOT_FOUND` when unknown) and an active `IN_TRANSIT` region transfer counting
  only as `in_transit_inbound_each`/`in_transit_outbound_each`. All three
  operations are reads, so `auth.OP_POLICIES` names none of them and every
  actor is admitted.
- **Checkpoints:** `checkpoints.CheckpointStore` is the one owner of the
  checkpoint namespace and of every saved snapshot; `system.create_system`
  registers every state-carrying object (master data, the ledger, every book,
  the clock, the outbox, the consumption record, and the state-holding services
  — currency, affinity, vendor packs, order rules, fair share) exactly once.
  `capture` deep-copies all their `__dict__`s in one `copy.deepcopy` pass, with
  every reference to a registered owner replaced by a frozen `_OwnerRef` token,
  so cross-owner wiring (the ledger's bin consumer, a service's books) is never
  duplicated; `reinstate` deep-copies that snapshot again (the saved snapshot
  stays intact, so it can be restored any number of times) mapping each token
  back to its live owner and replacing each owner's attributes in place, so
  every collaborator still points at the same owner it was wired to while the
  state it sees is the captured one. Checkpoints are meta-state and survive a
  restore; a repeated id is `CONFLICT`, an unknown one `NOT_FOUND`, and both
  operations report `{"checkpoint_id", "movement_count", "outbox_last_seq"}` read
  from the ledger and the outbox that hold the state (so the counts are the
  live ones after the capture or the reinstate). Both are administrative
  (`ADMIN`/`SYSTEM` via `auth.OP_POLICIES`).
