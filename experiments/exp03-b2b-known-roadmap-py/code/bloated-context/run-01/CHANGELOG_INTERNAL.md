# Internal Changelog — b2b_retail

## Iteration 11 — 2024-01-11

### Added

- `b2b_retail/outbox.py` — append-only gap-free event outbox: the eleven event type constants, frozen `EventQuantum`, `EventDraft`, `OutboxEvent`, `PageWindow`, and `SettlementSummary`, `EventOutbox` (sequence assignment on `append`, `page`, `events`, `last_seq`, `acked_seq`, `acknowledge`), the shared PO field rules `po_quantum` / `po_sku` / `record_po_event`, and the pure settlement fold `summarize_settlement`.
- `b2b_retail/ops/outbox_ops.py` — `get_outbox` (strict `after_seq`/`limit` paging), `ack_outbox` (admin/system acknowledgement cursor), and `get_settlement` (per-store settlement summary).

### Changed / Refactored

- `b2b_retail/state.py` — owns `state.outbox` (`EventOutbox`) so each system instance starts with an empty outbox.
- `b2b_retail/po_fulfillment.py` — `_store_reserved` appends `PO_RESERVED` (covers `submit_po` all-or-nothing and the split `-A` child); backordered POs reserve nothing and append nothing.
- `b2b_retail/ops/fefo.py`, `b2b_retail/ops/vmi_ops.py` — append `PO_RESERVED` after the credit charge; `b2b_retail/ops/cross_dock_ops.py` appends `PO_STAGED` with the staged quantity and cost.
- `b2b_retail/ops/cancellation.py` — `_cancel_single` appends `PO_CANCELLED` per leaf PO actually cancelled; `b2b_retail/ops/amendment.py` appends `PO_AMENDED`; `b2b_retail/expiry.py` appends `PO_EXPIRED` — all three with the released quantity and refunded credit.
- `b2b_retail/ops/wms.py` — `ingest_wms_dispatch` appends one `PO_DISPATCHED` per successful dispatch (reserved, staged, and pending) and never on a cached replay; `b2b_retail/ops/store_receipts.py` appends `GOODS_RECEIVED` only when the receipt makes the PO `DELIVERED`.
- `b2b_retail/ops/discrepancies.py` — appends `DISCREPANCY_RECORDED` on the PO the receipt closes (`entity_id = po_id`) with `quantity_each = damaged + short` valued at the PO unit price; `b2b_retail/ops/rma_ops.py` appends `RMA_CREATED` / `RMA_DISPOSED`; `b2b_retail/ops/inbound.py` appends `SPO_RECEIVED` (`store_id = None`, `amount = 0`).
- `b2b_retail/permissions.py` — `get_outbox` and `get_settlement` added to the read-only set, `ack_outbox` to the admin-only operations.
- `b2b_retail/creator.py` — registers `get_outbox`, `ack_outbox`, and `get_settlement`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-036) updated for the new modules, operations, and outbox invariants.

### Tests / Verification

- Sequence numbers stay strictly `1..n` with no gaps because the only append site runs after every guard of a transition; failed calls and replayed idempotent dispatches/receipts record zero events; `get_settlement` folds only the events of the requested store, so `net_payable = dispatched_cost - rma_credits - discrepancy_credits` always matches the recorded dispatch, RMA disposal, and discrepancy history.

## Iteration 10 — 2024-01-10

### Added

- `b2b_retail/credit.py` — per `(store_id, supplier_id)` store credit: frozen `CreditBucket` (public payload, `available_credit`) and `CreditTerms` (supplier, SKU, quantity, unit price, `cost`), the `CreditBuckets` per-system registry (limit overrides, committed credit per bucket, per-PO supplier charge record), plus the policy functions `resolve_supplier_id`, `sku_default_supplier`, `effective_limit`, `bucket`, `store_credit_used`, `supplier_totals`, `require_headroom`, `charge_credit`, `po_credit_costs`, `charged_supplier`, and `refund_credit`.
- `b2b_retail/ops/credit_ops.py` — `set_supplier_credit` (ADMIN/SYSTEM override of one bucket limit) and `get_supplier_credit` (effective limit, committed credit, headroom).

### Changed / Refactored

- `b2b_retail/state.py` — replaced the store-wide `_credit_used` dict and its `credit_used` / `increase_credit_used` / `decrease_credit_used` methods with `state.credit` (`CreditBuckets`).
- `b2b_retail/po.py` — `PoInput` dropped `credit_limit` (the limit now comes from the credit policy) and gained `suppliers`, the first-seen `(sku_id, supplier_id)` pairs charged by the PO.
- `b2b_retail/po_lines.py` — `aggregate_lines` became `parse_lines`, returning the frozen `ParsedLines` (`lines` plus the charged supplier of every aggregated SKU); `parse_ordered_lines` returns the same shape.
- `b2b_retail/po_fulfillment.py` — `require_credit` / `require_credit_available` removed; both fulfilment strategies check per-supplier headroom through `credit.require_headroom`, and `_store_reserved` charges the reserved PO lines through `credit.charge_credit` with their suppliers.
- `b2b_retail/reservation_release.py` — removed the store-wide `refund_credit`; `release_po` refunds the PO's recorded per-supplier charge through `credit.refund_credit`.
- `b2b_retail/ops/amendment.py` — refunds each decreased SKU to the supplier bucket it was charged to (`credit.charged_supplier`) instead of one store-wide pool.
- `b2b_retail/ops/fefo.py`, `b2b_retail/ops/vmi_ops.py`, `b2b_retail/ops/cross_dock_ops.py` — credit checks and charges now go through `credit.require_headroom` / `credit.charge_credit` on the matching bucket (SKU default supplier, VMI supplier, supplier PO supplier); `FefoPlan`, `ReplenishPlan`, and `CrossDockPlan` build their own `CreditTerms`.
- `b2b_retail/ops/rma_ops.py` — `dispose_rma` refunds the SKU default supplier bucket, floored at zero, and reports `store_credit_used` as the sum of committed credit across every supplier of the store.
- `b2b_retail/ops/replenishment.py` — threads the charged suppliers of the parsed lines into `PoInput`.
- `b2b_retail/permissions.py` — `set_supplier_credit` added to the admin-only operations, `get_supplier_credit` to the read-only set.
- `b2b_retail/creator.py` — registers `set_supplier_credit` and `get_supplier_credit`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-035) updated for the new modules, operations, and per-supplier credit invariants.

### Tests / Verification

- A store's registered `credit_limit` remains the default limit of every supplier bucket, so single-supplier flows behave exactly as before; multi-supplier POs fail atomically with `CREDIT_LIMIT_EXCEEDED` when any touched bucket lacks headroom, and every refund path (cancellation, amendment, expiry, RMA disposal) returns credit to the buckets that were charged.

## Iteration 9 — 2024-01-09

### Added

- `b2b_retail/permissions.py` — frozen `Actor`/`OpPermission`, `resolve_actor` (missing or `None` actor defaults to `SYSTEM`; malformed shape or unknown type is `INVALID_ACTOR`), the single `PERMISSION_RULES` table, `_READ_ONLY_OPS`, `authorize`, and the `guard` handler wrapper enforcing store/supplier scoping before any mutation.
- `b2b_retail/vmi.py` — frozen `VmiConfig`, `window_start`, `max_replenish_each`, and `VmiRepository` (configs keyed by `(supplier_id, store_id, sku_id)`, consumption totals keyed by `(store_id, sku_id, day)`).
- `b2b_retail/ops/vmi_ops.py` — `set_vmi_config`, `report_store_consumption`, and `vmi_replenish` with the frozen `ReplenishPlan`.

### Changed / Refactored

- `b2b_retail/state.py` — owns `state.vmi` (`VmiRepository`) so VMI data stays isolated per system instance.
- `b2b_retail/creator.py` — registers `set_vmi_config`, `report_store_consumption`, and `vmi_replenish`; every handler is wrapped with `permissions.guard` so actor authorization runs before any handler validation or mutation.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-033, ADR-034) updated for the new modules, operations, and invariants.

### Tests / Verification

- Actor defaults (`SYSTEM` / `None`) preserve all pre-existing operation behavior; unauthorized calls and malformed actors fail with zero ledger, credit, or state side effects.

## Iteration 8 — 2024-01-08

### Added

- `b2b_retail/clock.py` — `BusinessClock` (`now`, `require_now`, `validate_forward`, `commit`), `resolve_ttl_expiry`, `resolve_as_of_date`, `date_after`, and `CLOCK_NOT_SET`.
- `b2b_retail/po_lines.py` — shared `aggregate_lines` / `parse_ordered_lines` for PO line parsing, vendor-pack conversion, and order-multiple checks.
- `b2b_retail/po_reservations.py` — frozen `PoReservation` plus `PoReservationRepository` (expiry date and FEFO lot allocations kept outside the public PO payload).
- `b2b_retail/po_hierarchy.py` — `parent_root_of`, `refresh_root_after_child_change`, and the single split-root status roll-up rule.
- `b2b_retail/reservation_release.py` — one owner of release semantics: `source_bucket_of`, `require_releasable_po`, `release_po`, `refund_credit`, `require_releasable_allocation`, `release_allocation_stock`.
- `b2b_retail/expiry.py` — frozen `ExpiryCandidate`, `due`, and `apply` implementing deterministic `(expires_at, id)` expiry.
- `b2b_retail/ops/cancellation.py` — `cancel_po` with pre-dispatch status guards, atomic split-root cascade, and full stock/lot/credit release.
- `b2b_retail/ops/amendment.py` — `amend_po` (decrease-only) with the frozen `AmendPlan`.
- `b2b_retail/ops/allocation_release.py` — `release_allocation`.
- `b2b_retail/ops/clock_ops.py` — `set_clock`, `get_clock`, `advance_clock`.

### Changed / Refactored

- `b2b_retail/lots.py` — added `Lot.release` (reserved → available) next to `Lot.reserve`.
- `b2b_retail/repositories.py` — `LotRepository.release`; `AllocationRepository` now stores `status`/`expires_at` alongside the payload, with `save(allocation, expires_at)`, `list_all`, `set_status`, and the `ALLOCATION_ACTIVE`/`RELEASED`/`EXPIRED` constants.
- `b2b_retail/state.py` — owns `state.reservations` (`PoReservationRepository`) and `state.clock` (`BusinessClock`).
- `b2b_retail/po.py` — `PoInput`/`PoDraft`/`DraftSpec` carry `expires_at`; `build_draft` threads it through without adding it to `to_dict`.
- `b2b_retail/po_fulfillment.py` — reserved drafts record reservation metadata; split child `-A` inherits the TTL while `-B` and the root keep `None`.
- `b2b_retail/ops/replenishment.py` — uses `po_lines.parse_ordered_lines` and resolves the optional `ttl_days`; removed the local line parser.
- `b2b_retail/ops/fefo.py` — optional `as_of_date` (clock default) and `ttl_days`; stores `PoReservation` with its lot allocations.
- `b2b_retail/ops/allocation.py` — accepts the optional `ttl_days` and records `expires_at` with the allocation.
- `b2b_retail/ops/lot_ops.py`, `b2b_retail/ops/atp_ops.py` — `as_of_date` defaults to the business clock (`get_atp` keeps its legacy unfiltered behavior when the clock is unset).
- `b2b_retail/creator.py` — registers `cancel_po`, `amend_po`, `release_allocation`, `set_clock`, `get_clock`, `advance_clock`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-030…ADR-032) updated for the new modules, operations, and invariants.

### Fixed

- `b2b_retail/ops/amendment.py` — an omitted SKU now drops to zero (releasing all of its reserved stock and dropping out of the resulting lines) instead of keeping its current quantity; introduced-SKU / increase checks now run before the resulting-line computation, and the no-reduction check moved into `_require_net_reduction`.

## Iteration 7 — 2024-01-07

### Added

- `b2b_retail/supplier_po.py` — supplier PO statuses (`CREATED`, `ACKNOWLEDGED`, `PARTIALLY_RECEIVED`, `RECEIVED`), `RECEIVABLE_STATUSES`, `INBOUND_PO_STATUSES`, the frozen `SpoReceiptPlan`, `require_receivable`, and the pure over-receipt planner `plan_receipt`.
- `b2b_retail/cross_dock.py` — cross-dock policy: `BACKORDERED_STATUS`, `STAGED_STATUS`, frozen `CrossDockTarget`, `require_backordered_po`, `require_single_matching_line`, `require_quantity_within_backorder`, `next_staged_po_id`, `staged_po_id_for`, `staged_child_draft`, `reduced_lines`.
- `b2b_retail/ops/cross_dock_ops.py` — `receive_cross_dock` with the frozen `CrossDockPlan`, validate-then-mutate flow, and the `XDOCK:<grn_id>:DOCK` / `XDOCK:<grn_id>:STAGE` movements.
- `b2b_retail/atp.py` — frozen `CrossDockAtp` read model plus `INBOUND_PO_STATUSES` now re-exported from `supplier_po`.

### Changed / Refactored

- `b2b_retail/ledger.py` — added `dc_inbound_dock_bucket` (`DC:<dc>:INBOUND_DOCK`) and `dc_outbound_staging_bucket` (`DC:<dc>:OUTBOUND_STAGING`).
- `b2b_retail/po_transit.py` — added `require_outbound_staging` and `post_staged_dispatch_leg`; extracted the shared `_require_bucket` guard and `_post_dispatch_lines` loop so reserved and staged dispatches cannot drift apart.
- `b2b_retail/ops/wms.py` — `ingest_wms_dispatch` now also accepts `STAGED` POs, moving each line `DC:<dc>:OUTBOUND_STAGING` → `IN_TRANSIT` and marking the PO `DISPATCHED` with the unchanged payload shape and dedup rules.
- `b2b_retail/ops/atp_ops.py` — added `get_cross_dock_atp` and the shared `_bucket_each` materialized read; `_position` became the public `position_of` reused by both ATP queries.
- `b2b_retail/state.py` — `save_po(po, unit_price)` records the unit price in a private map with `po_unit_price(po_id)`; added `update_po` for PO field changes.
- `b2b_retail/po_fulfillment.py` — added `require_credit_available` (with `require_credit` delegating to it) and threaded the unit price through `_store_reserved`/`_store_backorder`.
- `b2b_retail/lookups.py` — added `require_supplier_po` next to `require_po`.
- `b2b_retail/ops/inbound.py` — reuses `lookups.require_supplier_po` and `supplier_po` (`require_receivable`, `plan_receipt`, status constants); removed the local duplicate helper and statuses.
- `b2b_retail/ops/fefo.py` — passes the unit price when storing its PO.
- `b2b_retail/creator.py` — registers `receive_cross_dock` and `get_cross_dock_atp`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-027…ADR-029) updated for the new modules, operations, and invariants.

## Iteration 6 — 2024-01-06

### Added

- `b2b_retail/vendor_packs.py` — vendor pack resolution policy: `default_pack`, `optional_supplier_id`, `is_linked_supplier`, `require_linked_supplier`, `resolve_pack`, `convert_quantity`.
- `b2b_retail/ordering.py` — order multiple, MOQ, and supplier case rules: `immediate_each`, `require_order_multiple`, `require_minimum_order`, `require_whole_supplier_cases`.
- `b2b_retail/ops/trade_rules.py` — `register_vendor_pack` and `set_sku_order_rules`.

### Changed / Refactored

- `b2b_retail/state.py` — owns per-system vendor packs, order multiples (default `1`), and supplier MOQs (default `1`) with `save_vendor_pack`/`get_vendor_pack`, `set_order_multiple`/`get_order_multiple`, `set_supplier_moq`/`get_supplier_moq`, and `supplier_moqs`.
- `b2b_retail/ops/master_data.py` — `convert_uom` resolves the optional vendor `supplier_id` pack through `vendor_packs.convert_quantity`.
- `b2b_retail/ops/inbound.py` — `create_supplier_po` accepts default or vendor-pack suppliers, converts with that supplier's pack, and enforces `(sku_id, supplier_id)` MOQ plus whole supplier cases; `receive_supplier_goods` converts with the supplier PO's supplier pack.
- `b2b_retail/ops/lot_ops.py` — `receive_lot` accepts an optional `supplier_id` pack override.
- `b2b_retail/ops/replenishment.py` — `submit_po` lines accept an optional `supplier_id` pack override; aggregated SKU quantities must be multiples of the SKU order multiple.
- `b2b_retail/po.py`, `b2b_retail/po_fulfillment.py`, `b2b_retail/dc_routing.py` — split allocation and affinity fulfillable quantities floor to the SKU order multiple via `ordering.immediate_each`.
- `b2b_retail/ops/fefo.py` — `reserve_fefo_po` requires `quantity_each` to be a multiple of the SKU order multiple.
- `b2b_retail/ops/allocation.py` — fair-share requests must be multiples of the SKU order multiple; rationing runs on whole multiples and scales grants back to EACH.
- `b2b_retail/creator.py` — registers `register_vendor_pack` and `set_sku_order_rules`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-025, ADR-026) updated for the new modules, operations, and invariants.

## Iteration 5 — 2024-01-05

### Added

- `b2b_retail/idempotency.py` — `IdempotencyCache` storing successful payloads under both `event_id` and `idempotency_key`.
- `b2b_retail/receipts.py` — `ShipmentRepository` (dispatched and pending-receipt shipment links) and `DiscrepancyReceiptRepository`.
- `b2b_retail/rma.py` — RMA statuses, frozen `RmaRecord`, and `RmaRepository`.
- `b2b_retail/po_transit.py` — shared PO transit legs (`require_dc_reserved`, `require_in_transit`, `post_dispatch_leg`, `post_receipt_leg`).
- `b2b_retail/ops/store_receipts.py` — `ingest_store_receipt` with normal and out-of-order arrival handling.
- `b2b_retail/ops/discrepancies.py` — `record_store_discrepancy_receipt` with unit conservation into `LOSS:UNSELLABLE`.
- `b2b_retail/ops/rma_ops.py` — `create_rma` and `dispose_rma`.

### Changed / Refactored

- `b2b_retail/ledger.py` — added `LOSS_UNSELLABLE`, `store_on_hand_bucket`, `dc_quarantine_bucket`, and `vendor_credit_bucket`.
- `b2b_retail/lookups.py` — added `require_po` and the single freeze guard `require_unfrozen_position`.
- `b2b_retail/state.py` — owns `shipments`, `discrepancies`, `rmas`, `dispatch_idempotency`, and `receipt_idempotency`; added `decrease_credit_used`; removed the hand-rolled dispatch cache dicts.
- `b2b_retail/ops/wms.py` — dispatch cache moved to `IdempotencyCache`; records the dispatched shipment; new `RECEIPT_PENDING_DISPATCH` branch executing both legs and delivering the PO.
- `b2b_retail/ops/replenishment.py`, `b2b_retail/ops/lot_ops.py`, `b2b_retail/ops/fefo.py`, `b2b_retail/ops/transfers.py`, `b2b_retail/ops/allocation.py` — reuse `require_po` and `require_unfrozen_position` instead of local duplicates; removed `lot_ops.require_unfrozen_target`.
- `b2b_retail/creator.py` — registers `ingest_store_receipt`, `record_store_discrepancy_receipt`, `create_rma`, `dispose_rma`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-020…ADR-024) updated for the new modules, operations, and invariants.

## Iteration 4 — 2024-01-04

### Added

- `b2b_retail/lots.py` — `LOSS_EXPIRED_BUCKET`, frozen `LotSeed`/`LotTarget`/`LotView`/`LotAllocation`, the `Lot` entity with private counters, and the pure expiry/FEFO policy (`fefo_key`, `eligible_lots`, `expired_available_each`, `plan_fefo`).
- `b2b_retail/atp.py` — `INBOUND_PO_STATUSES`, frozen `AtpPosition` with `net_atp_each`/`to_dict`, plus pure `sum_inbound_po_each`, `sum_in_transit_in_each`, `sum_backordered_each`.
- `b2b_retail/ops/lot_ops.py` — `receive_lot`, `quarantine_expired_lots`, and the shared `require_position`/`require_unfrozen_target` lot guards.
- `b2b_retail/ops/fefo.py` — `reserve_fefo_po` with the frozen `FefoPlan` value object, atomic validate-then-mutate flow, and per-lot `FEFO:<po_id>:<lot_id>` movements.
- `b2b_retail/ops/atp_ops.py` — read-only `get_atp` with the frozen `PositionQuery` value object.

### Changed / Refactored

- `b2b_retail/validation.py` — added strict `require_iso_date` (`YYYY-MM-DD` shape plus real calendar day).
- `b2b_retail/repositories.py` — added `LotRepository` (lot positions) and `TransferRepository.list_all` for the ATP read model.
- `b2b_retail/state.py` — owns `state.lots`; added `list_pos` and `list_supplier_pos` read accessors.
- `b2b_retail/creator.py` — registers `receive_lot`, `reserve_fefo_po`, `quarantine_expired_lots`, `get_atp`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-015…ADR-019) updated for the new modules, operations, and invariants.

## Iteration 3 — 2024-01-03

### Added

- `b2b_retail/repositories.py` — `TransferRepository` and `AllocationRepository` per-system record stores with defensive copies.
- `b2b_retail/fair_share.py` — pure fair-share policy: `TIER_WEIGHTS`, frozen `AllocationRequest`/`AllocationGrant`, `allocate`, weighted rounds, and priority leftover distribution.
- `b2b_retail/ops/transfers.py` — `initiate_dc_transfer`, `complete_dc_transfer`, `get_transfer` plus the frozen `DcRoute` value object.
- `b2b_retail/ops/allocation.py` — `allocate_fair_share` with the frozen `Reservation` value object.

### Changed / Refactored

- `b2b_retail/ledger.py` — added the `IN_TRANSIT_INTER_DC` bucket constant.
- `b2b_retail/state.py` — `SystemState` now owns `transfers` and `allocations` repositories.
- `b2b_retail/creator.py` — registers `initiate_dc_transfer`, `complete_dc_transfer`, `get_transfer`, `allocate_fair_share`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-011…ADR-014) updated for the new modules, operations, and invariants.

## Iteration 2 — 2024-01-02

### Added

- `b2b_retail/projection.py` — `BalanceProjection`: materialized balances as ledger replay plus per-`(bucket, sku_id)` drift offsets.
- `b2b_retail/po.py` — frozen PO value objects (`LineQuantity`, `PoAllocation`, `PoInput`, `PoDraft`, `DraftSpec`) plus pure `plan_allocation`, `requested_each`, `as_line_quantities`, `build_draft`.
- `b2b_retail/po_fulfillment.py` — `fulfil_all_or_nothing`, `fulfil_with_split`, `require_credit`, `reject_existing_ids` and the PO persistence helpers.
- `b2b_retail/dc_routing.py` — affinity ordered DC eligibility and selection (`priority_dcs`, `is_blocked`, `fulfillable_each`, `select_full_dc`, `select_split_dc`).
- `b2b_retail/ops/reconciliation.py` — `inject_balance_drift`, `reconcile_sku`, `rebuild_projection`.
- `b2b_retail/ops/affinity.py` — `set_store_dc_affinity`.

### Changed / Refactored

- `b2b_retail/state.py` — owns a `BalanceProjection`, a `(dc_id, sku_id)` freeze registry, and per-store DC affinity lists.
- `b2b_retail/validation.py` — added `require_non_zero_int` and strict `require_bool`.
- `b2b_retail/ops/replenishment.py` — `submit_po` accepts optional `dc_id` (affinity routing) and optional strict `allow_split`; rejects frozen positions; fulfilment and credit effects moved into `po_fulfillment`.
- `b2b_retail/creator.py` — registers `set_store_dc_affinity`, `inject_balance_drift`, `reconcile_sku`, `rebuild_projection`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md` (ADR-006…ADR-010) updated for the new modules, operations, and invariants.

## Iteration 1 — 2024-01-01

### Added

- `b2b_retail/__init__.py` — exports `create_system`.
- `b2b_retail/creator.py` — composition root building `SystemState` and the handler registry.
- `b2b_retail/routing.py` — `SystemFacade` dispatch and single error boundary.
- `b2b_retail/responses.py` — `ok`/`err` envelopes and `DomainError`.
- `b2b_retail/validation.py` — strict integral, non-empty string, and choice validators.
- `b2b_retail/lookups.py` — registered-entity lookup helper shared by all operations.
- `b2b_retail/uom.py` — EACH/CASE/PALLET → EACH conversion.
- `b2b_retail/ledger.py` — append-only ledger, `Movement`, `Transfer`, `BucketStock`, bucket naming.
- `b2b_retail/state.py` — per-system repositories for master data, credit, POs, GRNs, dispatch cache.
- `b2b_retail/ops/master_data.py` — `register_supplier`, `register_dc`, `register_store`, `register_sku`, `convert_uom`, `get_entity`.
- `b2b_retail/ops/ledger_ops.py` — `stock_in`, `stock_out`, `get_balance`, `export_ledger`.
- `b2b_retail/ops/replenishment.py` — `submit_po`, `get_po`.
- `b2b_retail/ops/inbound.py` — `create_supplier_po`, `acknowledge_supplier_po`, `receive_supplier_goods`.
- `b2b_retail/ops/wms.py` — `ingest_wms_dispatch`.
- `ARCHITECTURE.md`, `DESIGN_DECISIONS.md`, `CHANGELOG_INTERNAL.md`.

### Changed / Refactored

- Extracted balance guarding into `Ledger.require_balance` and removed duplicated checks from operation handlers.
- Replaced the local movement dict builder in `ops/ledger_ops.py` with the shared `Movement`/`Transfer` value objects in `ledger.py`.
