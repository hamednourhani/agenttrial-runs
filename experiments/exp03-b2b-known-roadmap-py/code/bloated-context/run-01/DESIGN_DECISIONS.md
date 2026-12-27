# Design Decisions — b2b_retail

Append-only Architecture Decision Record log.

## ADR-001 — Derive balances from an append-only movement list

- **Context:** The ledger must be immutable and auditable while exposing balances per `(bucket, sku_id)`.
- **Decision:** `Ledger` stores only movement records; `balance()` folds movements on demand.
- **Alternatives Considered:** Maintaining a mutable balance dictionary alongside movements (risk of drift), or storing snapshots (extra invalidation logic).
- **Consequences:** Balances can never disagree with history; cost is O(n) over movements, acceptable for an in-memory system.

## ADR-002 — Validate-then-mutate for atomic multi-line operations

- **Context:** `submit_po`, `receive_supplier_goods`, and `ingest_wms_dispatch` mutate stock, credit, and status together and must fail atomically.
- **Decision:** Each operation performs all validation (`_require_credit`, `_require_availability`, over-receipt check, status check) before the first mutation.
- **Alternatives Considered:** Applying mutations and rolling back on failure.
- **Consequences:** Rejected requests leave zero trace; no rollback machinery is required.

## ADR-003 — System generated movement ids for internal transitions

- **Context:** PO reservation, GRN receiving, and WMS dispatch create movements without a caller supplied `movement_id`, yet movement ids must stay unique across all movements.
- **Decision:** `Transfer.base_id` encodes the business key (`PO:<po_id>:<sku>`, `GRN:<grn_id>`, `WMS:<event_id>:<sku>`); `Ledger._generate_id` appends `#n` when the base id is already taken.
- **Alternatives Considered:** A global counter (opaque ids) or exposing the ids to callers.
- **Consequences:** Movement ids stay traceable to their cause and can never collide with user supplied ids.

## ADR-004 — Store credit usage kept outside the store entity dict

- **Context:** `get_entity("store", id)` must return exactly the registration payload, yet `submit_po` needs running credit usage.
- **Decision:** `SystemState` keeps a separate `store_id -> credit_used` map.
- **Alternatives Considered:** Storing `credit_used` in the entity dict (leaks into `get_entity` output).
- **Consequences:** Entity payloads stay stable; credit checks read the dedicated map.

## ADR-005 — Idempotency cache keyed by both event_id and idempotency_key

- **Context:** Replays may repeat either identifier and must return the exact original success response.
- **Decision:** `SystemState.remember_dispatch` stores the same payload under both keys; `find_dispatch_response` checks `event_id` first.
- **Alternatives Considered:** A single composite key `(event_id, idempotency_key)` (a replay with a fresh second key would re-apply the movement).
- **Consequences:** Replays never double-dispatch; failed calls are never written to the cache.

## ADR-006 — Model drift as an offset on top of the ledger replay

- **Context:** `inject_balance_drift` must corrupt only the materialized balance, `reconcile_sku` must compare materialized against replayed totals, and `rebuild_projection` must restore from the ledger.
- **Decision:** `BalanceProjection` keeps a `(bucket, sku_id) -> drift offset` map; `materialized = ledger.balance() + offset`, `replayed = ledger.balance()`. Injection accumulates into the offset, rebuild clears it.
- **Alternatives Considered:** Storing an independent materialized balance map updated on every movement (drift would then be silently absorbed by later movements, and every movement path would have to remember to update the map).
- **Consequences:** Materialized balances stay correct after later movements, `rebuild_projection` is a single map removal, and the ledger is provably untouched by drift.

## ADR-007 — `get_balance` and availability checks keep reading the ledger replay

- **Context:** The projection can now disagree with the ledger after a drift injection.
- **Decision:** `get_balance`, `submit_po` availability, and affinity routing all read `ledger.balance`; the projection is only observed through `reconcile_sku`/`rebuild_projection`.
- **Alternatives Considered:** Serving `get_balance` and availability from the materialized projection.
- **Consequences:** A drifted position can never silently block or authorise stock; the ledger remains the single source of truth, and divergence is surfaced exclusively by reconciliation.

## ADR-008 — Freeze registry and affinity lists live on `SystemState`

- **Context:** Freeze state is keyed by `(dc_id, sku_id)` and affinity by `store_id`; both must be per-system and isolated.
- **Decision:** `SystemState` owns `freeze_pair`/`unfreeze_pair`/`is_frozen` and `set_dc_affinity`/`get_dc_affinity`, returning copies so callers cannot mutate internal lists.
- **Alternatives Considered:** A separate module-level registry (violates isolation), or embedding the flags in the entity dicts (leaks into `get_entity` payloads, as in ADR-004).
- **Consequences:** Master-data payloads stay untouched and every system instance starts empty.

## ADR-009 — DC selection and PO fulfilment split into policy modules

- **Context:** `submit_po` now combines intake, routing, freeze guarding, credit checks, and three fulfilment shapes; keeping it in one module mixed unrelated concerns.
- **Decision:** `dc_routing` owns DC eligibility/selection, `po_fulfillment` owns stock and credit effects (`fulfil_all_or_nothing`, `fulfil_with_split`), `po` owns immutable PO value objects and pure quantity math, and `ops/replenishment` owns intake, routing choice, and the freeze guard.
- **Alternatives Considered:** Growing `ops/replenishment.py` into one large module, or duplicating the credit/availability helpers per path.
- **Consequences:** Each rule has one owner, the split paths share `require_credit`, `reject_existing_ids`, and `requested_each`, and dependency direction stays acyclic.

## ADR-010 — Split POs are stored as root plus two independent children

- **Context:** A partially available PO must be retrievable in parts and its immediate part must be dispatchable through WMS.
- **Decision:** Build a `SPLIT` root holding the original aggregated lines and `children=["<po_id>-A", "<po_id>-B"]`; child `-A` is a real `RESERVED` PO that reserves stock, charges the immediate cost, and can be dispatched; child `-B` is a `BACKORDERED` PO with `total_cost = backorder_each * unit_price` and no ledger or credit effect. Root `total_cost` equals the immediate cost.
- **Alternatives Considered:** Storing only the children, or reserving partially inside one PO with mixed statuses (would break the `RESERVED` dispatch contract).
- **Consequences:** Store credit is charged exactly once (the immediate cost), dispatch works unchanged on child `-A`, and `get_po` serves root and children uniformly.

## ADR-011 — Inter-DC transit lives in one explicit `IN_TRANSIT_INTER_DC` bucket

- **Context:** Stock rebalancing between two regional DCs must not be counted at either DC while it is on the road, and the in-flight quantity must stay auditable.
- **Decision:** `initiate_dc_transfer` posts one movement `DC:<from>:AVAILABLE` → `IN_TRANSIT_INTER_DC` (base id `DCT:<transfer_id>:OUT`) and stores the transfer with `status="IN_TRANSIT"`; `complete_dc_transfer` posts `IN_TRANSIT_INTER_DC` → `DC:<to>:AVAILABLE` (base id `DCT:<transfer_id>:IN`) and sets `status="COMPLETED"`. The bucket constant lives in `ledger.py` next to the other bucket names.
- **Alternatives Considered:** A per-transfer bucket (`IN_TRANSIT:<transfer_id>`) or a dedicated transit table outside the ledger.
- **Consequences:** `get_balance("IN_TRANSIT_INTER_DC", sku_id)` aggregates all in-flight stock for a SKU, duplicate completion is blocked by the status guard, and no stock is double counted by availability checks at either DC.

## ADR-012 — Fair-share rationing is a pure policy in `fair_share.py`

- **Context:** The allocation contract (full grant, weighted whole-EACH rounds, leftover distribution) must be deterministic and identical for every caller, without touching ledger or repositories.
- **Decision:** `fair_share.allocate(pool, requests)` returns frozen `AllocationGrant` value objects preserving input order; `ops/allocation` only validates, computes the pool from the ledger replay, calls the policy, and then reserves the granted units.
- **Alternatives Considered:** Computing grants inside the operation handler (mixes validation, math, and mutation), or using fractional/largest-remainder apportionment (would allocate fractional EACH, violating the integral contract).
- **Consequences:** The rationing math is directly testable without a system instance, every round recomputes `active_weight_sum` from the currently unsatisfied stores, and each round's shares are computed from the round-start pool so results never depend on dict iteration order.

## ADR-013 — Leftover units are handed out by cycling the priority order

- **Context:** After the weighted rounds stop producing whole units, the remaining pool (typically one Each, but larger when many equally weighted stores compete for a tiny pool) must still be distributed deterministically.
- **Decision:** `_apply_leftover` sorts the still unsatisfied stores by `(-tier_weight, store_id)` and hands out one Each per store per pass, repeating passes until the pool is exhausted or every request is filled.
- **Alternatives Considered:** Always giving the whole leftover to the head of the ordering (starves the next equally weighted store when the pool exceeds one unit), or random/rotating starts (non-deterministic).
- **Consequences:** Results depend only on tier weights, store ids, and the pool; equal-tier stores are treated symmetrically; with a single leftover unit the behaviour is identical to a single greedy pass.

## ADR-014 — Transfer and allocation records in dedicated repository objects

- **Context:** `SystemState` already carries master data, POs, GRNs, credit, and the dispatch cache; adding two more record families as methods would keep growing an already broad module.
- **Decision:** `repositories.py` provides `TransferRepository` and `AllocationRepository`, instantiated as `state.transfers` and `state.allocations`. Both return deep copies so stored records can never be mutated by callers.
- **Alternatives Considered:** Extending `SystemState` with more `save_*`/`get_*` methods, or module-level dictionaries (violates per-instance isolation).
- **Consequences:** Each record family has one owner, `state.py` grows by two lines, and the allocation id uniqueness rule reads the allocation repository instead of a separate registry.

## ADR-015 — Lot expiry and FEFO ordering rules live in `lots.py`

- **Context:** `receive_lot`, `reserve_fefo_po`, `quarantine_expired_lots`, and `get_atp` all need the same two predicates (expired when `expiry_date <= as_of_date`, eligible when `expiry_date > as_of_date`) and the same `(expiry_date, lot_id)` FEFO ordering; repeating them per operation would let the operations drift apart.
- **Decision:** `lots.py` owns `LotView.is_expired_on`, `fefo_key`, `eligible_lots`, `expired_available_each`, and the pure `plan_fefo` planner. Operations only validate requests and apply the resulting plan.
- **Alternatives Considered:** Inline expiry comparisons per operation, or a stateful lot service that both plans and mutates (harder to reason about atomicity).
- **Consequences:** Every consumer of expiry agrees on the boundary day (`expiry_date == as_of_date` is already expired), the ATP lot list and the FEFO candidate list are produced by the same helper, and `plan_fefo` can be exercised without a system instance.

## ADR-016 — Mutable `Lot` entity hidden behind immutable snapshots in `LotRepository`

- **Context:** Lot counters change on reserve and quarantine, but operations must not be able to corrupt stored positions, and the workspace forbids touching another module's private state.
- **Decision:** `Lot` keeps private counters with `view()`/`reserve()`/`quarantine()` accessors; `LotRepository` stores the entities and exposes only `LotView` snapshots plus `reserve`/`quarantine` transitions. The repository lives in `repositories.py` next to the transfer and allocation stores.
- **Alternatives Considered:** Storing plain dicts and mutating them from operations (no encapsulation, easy to desynchronise), or returning live `Lot` entities to operations (callers could bypass repository methods).
- **Consequences:** `state.lots` is the only holder of lot state, every read is a frozen snapshot, and lot position mutation flows through exactly two transitions.

## ADR-017 — ISO date validation in one strict validator

- **Context:** `expiry_date` and `as_of_date` must be ten-character `YYYY-MM-DD` strings that are also real calendar days; `date.fromisoformat` alone accepts shapes like `20260101` and `2026-W01-1` on newer Pythons.
- **Decision:** `validation.require_iso_date` first matches the strict `YYYY-MM-DD` pattern and then confirms the value parses as a calendar date, rejecting `bool`/`int`/`None` and impossible days such as `2026-02-30`.
- **Alternatives Considered:** `datetime.strptime` per operation (repeated parsing rules), or accepting any `date.fromisoformat` input (would silently accept non-canonical shapes).
- **Consequences:** One rule guards every date in the system, and validated dates are safe to compare as strings, which is what the expiry and FEFO policies rely on.

## ADR-018 — `reserve_fefo_po` reuses the PO draft and credit helpers

- **Context:** A FEFO reservation stores a PO that `get_po` and `ingest_wms_dispatch` must accept, and it must respect the same store credit invariant as `submit_po`.
- **Decision:** `ops/fefo.py` builds a single-line `PoInput` and a `RESERVED` `DraftSpec`, stores the PO through `po.build_draft`, and enforces credit with `po_fulfillment.require_credit`; only the lot side (FEFO plan, lot counters, `DC:AVAILABLE` → `DC:RESERVED` movements) is new code.
- **Alternatives Considered:** Hand-rolling the PO dictionary (would drift from the PO shape WMS dispatch expects), or duplicating the credit arithmetic.
- **Consequences:** FEFO POs are indistinguishable from other reserved POs once stored, credit accounting has one implementation, and one movement per consumed lot keeps the ledger traceable.

## ADR-019 — ATP reads the materialized projection and never mutates

- **Context:** `get_atp` must reconcile ledger balances, lot expiry, supplier POs, in-flight transfers, and backorders into one consistent read model, and the contract states the balances are the materialized ones.
- **Decision:** `ops/atp_ops.py` reads `state.projection.materialized` for available and reserved, subtracts expired lot stock only when `as_of_date` is supplied, and delegates the three supply sums to the pure helpers in `atp.py` fed by `SystemState.list_supplier_pos`, `TransferRepository.list_all`, and `SystemState.list_pos`. The operation appends no movement, lot change, or credit change.
- **Alternatives Considered:** Reading the ledger replay only (ignores an injected drift that the contract asks to reflect), or recomputing ATP from the ledger in a single query loop (would duplicate the bucket naming and PO status rules).
- **Consequences:** `get_atp` is side-effect free, each echelon rule has one owner, split roots (`SPLIT`) and their `-B` children never double count because only `BACKORDERED` records contribute backorders, and the payload mirrors the documented field order.

## ADR-020 — Out-of-order store receipts are parked, not posted

- **Context:** `ingest_store_receipt` can arrive before `ingest_wms_dispatch`. Posting the receipt leg immediately would drive `IN_TRANSIT` negative, and the final balances must converge regardless of arrival order.
- **Decision:** A receipt for a `RESERVED` PO records the pending shipment in `state.shipments` and moves the PO to `RECEIPT_PENDING_DISPATCH` with `anomaly="OUT_OF_ORDER_RECEIPT"` and zero ledger movements. The later dispatch sees that status, checks the shipment against the pending one, posts both legs (`DC:<dc>:RESERVED` → `IN_TRANSIT`, then `IN_TRANSIT` → `STORE:<store>:ON_HAND`) and marks the PO `DELIVERED`.
- **Alternatives Considered:** Posting the receipt leg into a per-PO suspense bucket, or letting `IN_TRANSIT` go negative and repairing it (violates the non-negative invariant).
- **Consequences:** Final balances are identical for both orders, `IN_TRANSIT` never dips below zero, and both legs are still traceable in the ledger (`WMS:<event>:<sku>` and `RCPT:<event>:<sku>`). Mismatched shipments are rejected before any movement.

## ADR-021 — One `IdempotencyCache` class, two per-system instances

- **Context:** Both dispatch and store receipt events must replay the exact original success payload when either `event_id` or `idempotency_key` repeats, and failed calls must never be cached.
- **Decision:** `idempotency.py` holds a single `IdempotencyCache`; `SystemState` owns `dispatch_idempotency` and `receipt_idempotency`. The `event_id` → `idempotency_key` lookup precedence and defensive copies now live in one implementation instead of two copies of the same dict pair.
- **Alternatives Considered:** Reusing one cache for both operations (an event id reused across operations would replay the wrong payload), or keeping a hand-rolled pair of dicts inside `SystemState` per operation.
- **Consequences:** Idempotency semantics are shared and testable in isolation, the two event families stay isolated, and `ops/wms` loses its private cache logic.

## ADR-022 — PO transit legs extracted into `po_transit`

- **Context:** The dispatch leg and the receipt leg are posted by `ops/wms` (reserved dispatch, and the pending-receipt branch that executes both) and by `ops/store_receipts`; duplicating the `Transfer` construction and balance guards would let the legs drift apart.
- **Decision:** `po_transit.py` owns `require_dc_reserved`, `require_in_transit`, `post_dispatch_leg`, and `post_receipt_leg`. Operations only decide which legs to call and when.
- **Alternatives Considered:** Keeping the leg construction private in each operation (two near-identical loops), or moving the legs into `ledger.py` (the ledger knows buckets, not POs).
- **Consequences:** One owner for the leg movements and their non-negative guards, movement base ids stay consistent across arrival orders, and operations shrink to status handling.

## ADR-023 — Discrepancy receipts conserve shipped units and close the PO

- **Context:** Damaged and short receipts must not silently create or destroy units: whatever does not land in store on-hand has to land in a loss bucket, and a PO may only be receipted once.
- **Decision:** `ops/discrepancies` validates the request, loads the shipped line quantity from the PO, computes `short_each` and `loss_each = damaged_each + short_each`, and posts one `IN_TRANSIT` movement per non-zero leg (`STORE:<store>:ON_HAND` for good units, `LOSS:UNSELLABLE` for loss) before closing the PO as `DELIVERED_WITH_DISCREPANCY` or `DELIVERED`. Receipt identifiers are kept unique in `DiscrepancyReceiptRepository`.
- **Alternatives Considered:** Posting a zero-quantity movement for an empty leg (noise in the ledger), or leaving the PO `DISPATCHED` (would allow double receipting).
- **Consequences:** `good_each + loss_each == shipped_each` always holds, empty legs never appear in the ledger, and a second receipt against the same PO is rejected by the status guard.

## ADR-024 — RMAs are explicit records with credit reversal on disposal

- **Context:** Reverse logistics moves stock store → quarantine → destination and must report the credit state after the reversal, with duplicate disposal rejected.
- **Decision:** `rma.py` owns the statuses, the frozen `RmaRecord`, and `RmaRepository`. `create_rma` validates identity, entities, quantity/unit, and credit, requires store on-hand coverage, then moves `STORE:<store>:ON_HAND` → `DC:<dc>:QUARANTINE` and stores the record in `IN_QUARANTINE`. `dispose_rma` requires that status, moves quarantine to `DC:<dc>:AVAILABLE` (`RESTOCK`, guarded by `lookups.require_unfrozen_position`) or `VENDOR_CREDIT:<supplier_id>` (`RETURN_TO_VENDOR`), then reverses credit through `SystemState.decrease_credit_used` (floored at zero) and returns the updated record plus `store_credit_used`.
- **Alternatives Considered:** Storing RMAs as plain dicts on `SystemState` (no status guard ownership), or reversing credit inside the operation handler (would duplicate the clamp rule if another reversal path appears).
- **Consequences:** Every RMA transition flows through one repository, the clamp `max(0, used - total_credit)` lives in one method, and a frozen DC position blocks a restock without touching stock, status, or credit.

## ADR-025 — Vendor packs resolved through one policy module

- **Context:** Multiple suppliers can now supply the same SKU with different case and pallet pack sizes, and five operations (`convert_uom`, `submit_po` lines, `receive_lot`, `create_supplier_po`, `receive_supplier_goods`) must agree on which packing factors apply and on which `(sku_id, supplier_id)` pairs are valid.
- **Decision:** `vendor_packs.py` owns pack resolution: `default_pack`, `optional_supplier_id` (omitted or `None` means the SKU default), `is_linked_supplier`/`require_linked_supplier` (default supplier or registered vendor pack), `resolve_pack`, and `convert_quantity`. Packs are stored per `(sku_id, supplier_id)` on `SystemState`; registering a pack for the SKU's default `supplier_id` is rejected because that configuration already exists.
- **Alternatives Considered:** Inlining supplier lookups and conversion in each operation (near-duplicate validation would drift), or copying vendor pack factors onto the SKU entity (leaks into `get_entity` payloads, as in ADR-004).
- **Consequences:** Every operation resolves a supplier's pack through exactly one function, unknown or unlinked pairs fail uniformly with no state or ledger change, and omitting `supplier_id` keeps the pre-existing single-supplier behavior identical.

## ADR-026 — Order rules enforced by alignment at shared points, not per caller

- **Context:** Per-SKU order multiples and per-`(sku_id, supplier_id)` MOQs must apply to store reservation paths (`submit_po`, affinity routing, split fulfilment, `reserve_fefo_po`, `allocate_fair_share`) and supplier PO creation, while defaulting to `1` so existing behavior is unchanged.
- **Decision:** `SystemState` stores the rules with defaults of `1`, and `ordering.py` owns the rules: `require_order_multiple`, `immediate_each` (whole-multiple flooring), `require_minimum_order`, and `require_whole_supplier_cases`. `po.plan_allocation` and `dc_routing.fulfillable_each` both call `ordering.immediate_each`, so split allocation and affinity selection agree on the floored immediate quantity. `ops/allocation` converts the pool and every store request into whole multiples, runs the unchanged pure `fair_share.allocate`, and scales grants back to EACH, leaving any leftover below one multiple in `DC:<dc>:AVAILABLE`.
- **Alternatives Considered:** Adding an order-multiple parameter to the pure `fair_share.allocate` policy (couples it to SKU rules and complicates its unit contract), or flooring stock in each operation (two formulas for split allocation versus affinity comparison could disagree).
- **Consequences:** A single alignment formula governs split fulfilment, affinity comparison, and fair share; all rule checks happen during request parsing before any mutation, keeping rejections atomic; fair-share remains deterministic on whole multiples with the existing weighted-round and `(-tier_weight, store_id)` tie-breaks.

## ADR-027 — Supplier PO receiving rules live in `supplier_po`

- **Context:** `receive_cross_dock` receives against the same supplier POs as `receive_supplier_goods`: same statuses that may be received (`ACKNOWLEDGED`, `PARTIALLY_RECEIVED`), same cumulative over-receipt rule, same resulting status (`RECEIVED` / `PARTIALLY_RECEIVED`), and the same shared GRN identifier space.
- **Decision:** `supplier_po.py` owns the supplier PO status constants, `require_receivable`, and the pure `plan_receipt` (cumulative received EACH plus resulting status). The supplier PO lookup moved into `lookups.require_supplier_po` next to `require_po`, and `atp.py` reuses the same `INBOUND_PO_STATUSES`.
- **Alternatives Considered:** Duplicating the receivable statuses and the over-receipt check inside `ops/cross_dock_ops` (two places to change if the receiving rules evolve), or importing the private `ops/inbound._require_supplier_po` (forbidden cross-module private access).
- **Consequences:** Both receiving paths accept and reject exactly the same supplier PO states and can never disagree on the cumulative quantity; `ops/inbound` loses its local duplicate helper.

## ADR-028 — PO unit prices are kept in `SystemState`, not in the PO dictionary

- **Context:** Cross-docking must charge `quantity_each * target_po.unit_price` and re-cost a partially fulfilled backordered PO, but the public PO dictionary (`get_po`) is a documented payload without a `unit_price` field, and a fully backordered PO has `total_cost = 0`, so the price cannot be recovered from the record.
- **Decision:** `SystemState.save_po(po, unit_price)` records the unit price in a private per-system map, exposed through `po_unit_price(po_id)` (default `0`). Every PO-creating path (`po_fulfillment` reserved/backordered/split paths, `ops/fefo`, `ops/cross_dock_ops`) passes its price at save time.
- **Alternatives Considered:** Adding `unit_price` to the PO dictionary (changes every `submit_po`/`get_po` payload), or deriving the price from `total_cost // quantity` (fails when `total_cost` is `0`, which is exactly the backordered case), or a module-level registry (violates per-instance isolation).
- **Consequences:** PO payloads stay byte-for-byte compatible with earlier tasks, the price is recorded exactly once per PO at creation, and cross-docking can price and re-cost backordered POs deterministically.

## ADR-029 — Cross-docking as a pure policy module plus a two-leg operations module

- **Context:** The cross-dock contract mixes pure rules (which backordered line is fulfilled, the next staged child id, the remaining quantity and cost) with state mutation (ledger legs, supplier PO, credit, staged PO), and `ingest_wms_dispatch` needs the `STAGED` status and the staging source bucket.
- **Decision:** `cross_dock.py` owns the frozen `CrossDockTarget` value object plus the pure helpers (`require_backordered_po`, `require_single_matching_line`, `require_quantity_within_backorder`, `next_staged_po_id`, `staged_po_id_for`, `staged_child_draft`, `reduced_lines`). `ops/cross_dock_ops.py` validates the whole request into a frozen `CrossDockPlan` before the first mutation, then applies both ledger legs, the supplier PO update, the GRN record, the credit charge, and the staged/target PO changes. `po_transit` gained `require_outbound_staging` and `post_staged_dispatch_leg`, sharing its bucket guard and dispatch leg loop with the reserved path. `get_cross_dock_atp` lives in `ops/atp_ops.py` next to `get_atp` and reuses the shared `position_of` synthesis.
- **Alternatives Considered:** Putting the math inside the operation handler (not testable without a system instance, and mixes validation with mutation), or teaching `ingest_wms_dispatch` about two bucket sources inline (duplicated leg construction).
- **Consequences:** A rejected cross-dock leaves zero ledger, credit, supplier PO, or PO changes; staged children reuse `po.PoDraft` so `get_po` and `ingest_wms_dispatch` work on them unchanged; the cross-dock ATP cannot drift from `get_atp` because both read the same position helper. The target PO keeps its documented record shape (`status`, `lines`, `total_cost`) — the contract's `staged_po_id` and `remaining_backorder_each` are reported in the cross-dock response rather than injected as extra PO fields.

## ADR-030 — One release path for cancellation, amendment, and expiry

- **Context:** Cancellation, PO amendment, clock expiry, and allocation release all return committed stock to `DC:<dc>:AVAILABLE` and refund floored store credit. Duplicating the bucket mapping, FEFO lot restoration, and credit math per operation would let the rules drift (and expiry must also restore lots, while amendment must refuse FEFO POs).
- **Decision:** `reservation_release.py` owns the release semantics: `source_bucket_of` maps `RESERVED` → `DC:<dc>:RESERVED`, `STAGED` → `DC:<dc>:OUTBOUND_STAGING`, `BACKORDERED` → nothing; `release_po` posts one movement per line with an action-specific `base_prefix` (`CANCEL:`, `AMEND:`, `EXPIRE:`), restores FEFO lot allocations through `LotRepository.release`, and refunds the PO cost only for `RESERVED` / `STAGED` POs (a `BACKORDERED` PO never charged credit, so it never refunds any); `refund_credit` releases `state.decrease_credit_used` floored at zero and reports the amount actually refunded; `require_releasable_po` / `require_releasable_allocation` are the balance guards every caller runs before the first mutation. `Lot.release` is the symmetric counter move of `Lot.reserve`.
- **Alternatives Considered:** A `release_stock(po)` method on `SystemState` (mixes ledger, lots, repositories, and credit into the state container), or inlining the bucket choice per operation (expiry and cancellation would be two formulas for the same rule).
- **Consequences:** All four operations share one definition of "released", refunds never drive credit negative, FEFO reservations always hand stock back to their lots, and `released_each` / `refunded_credit` totals are comparable across operations.

## ADR-031 — Reservation metadata and split-root roll-up live beside, not inside, the PO record

- **Context:** `ttl_days` requires an expiry date per reservation and expiry/cancellation must restore FEFO lot allocations, but `get_po` and `submit_po` payloads are documented shapes that must not grow fields. Split roots also need their status re-derived whenever a child is cancelled or expires.
- **Decision:** `po_reservations.py` (`state.reservations`) stores an immutable `PoReservation(po_id, expires_at, lot_allocations)` per reserved PO; `PoDraft` / `DraftSpec` carry `expires_at` so the split `-A` child receives the TTL while `-B` and split roots keep `None`. `po_hierarchy.py` owns the parent lookup and the single roll-up rule (`EXPIRED` if all children expired, `CANCELLED` if all children cancelled, else `PARTIALLY_CANCELLED`) for open (`SPLIT` / `PARTIALLY_CANCELLED`) roots; roots already in a final status are never rewritten.
- **Alternatives Considered:** Adding `expires_at` / `lot_allocations` to the public PO dictionary (breaks every existing PO payload assertion), or storing allocation records only in the FEFO response payload (unavailable to cancellation and expiry).
- **Consequences:** Public PO payloads are unchanged, expiry is metadata-driven and never inferred from the clock, and child status changes roll up identically whether caused by cancellation or expiry.

## ADR-032 — Deterministic business clock with two-phase date application

- **Context:** Reservation TTL and optional `as_of_date` defaults need a single "today" that never moves backwards, and `advance_clock` must expire due reservations without leaving a half-applied state when a release guard fails.
- **Decision:** `clock.py` provides the per-system `BusinessClock` (`now`, `require_now`, `validate_forward`, `commit`) plus `resolve_ttl_expiry` (strict int `>= 1`, clock required, `expires_at = clock + ttl_days`) and `resolve_as_of_date` (explicit date wins, else the clock, else optional `None` or a `CLOCK_NOT_SET` rejection). `expiry.py` collects due `RESERVED` POs and `ACTIVE` allocations, sorts them by `(expires_at, identifier)`, pre-validates every release balance, and only then applies the releases and marks them `EXPIRED`. `advance_clock` validates the target date, runs the expiry engine, and commits the new date last, so a failed advance leaves the clock untouched.
- **Alternatives Considered:** Reusing `as_of_date` fallbacks per operation (three copies of the same default rule), or committing the clock before expiring (a rejected release would leave the clock advanced with unexpired reservations).
- **Consequences:** Every date-relative behavior is deterministic and reproducible from the clock, invalid TTLs and backwards clock moves are rejected with zero side effects, expired identifiers are reported in execution order, and `get_atp` keeps its legacy unfiltered behavior when no date and no clock exist.

## ADR-033 — Actor authorization as one guard wrapped around every handler

- **Context:** Permissions apply to every mutating operation, some of them scoped to the `store_id` or `supplier_id` of the request and some to that of a stored record (PO or supplier PO). Checking them inside each operation would duplicate the policy table, risk checking after a mutation, and require touching 30+ modules.
- **Decision:** `permissions.py` owns `resolve_actor` (missing/`None` means `SYSTEM`; malformed shape or unknown type raises `INVALID_ACTOR`), the single table `PERMISSION_RULES` mapping each mutating op to its allowed actor types plus an optional scoped role, `READ_ONLY_OPS`, `authorize`, and `guard`. `creator.py` wraps every registered handler with `guard(state, op, handler)`, so authorization runs before the handler and therefore before any validation-driven or business mutation. Scoped targets resolve through one helper: the request's `store_id`/`supplier_id`, or for `cancel_po`/`amend_po`/`ingest_store_receipt` the stored PO's `store_id`, and for `acknowledge_supplier_po`/`receive_supplier_goods`/`receive_cross_dock` the stored supplier PO's `supplier_id`.
- **Alternatives Considered:** Inline checks at the top of each operation (duplicated policy, easy to add after a mutation or forget on a new op), or dispatching authorization from `SystemFacade` (would need state injected into the routing layer, which is deliberately state-agnostic). A third option — look-up tables per handler in `creator.py` — would scatter the policy across the composition root.
- **Consequences:** Authorization is provably pre-mutation for every operation, adding an operation requires one entry in the permission table (unknown mutating ops fail closed with `PERMISSION_DENIED`), read-only operations stay unrestricted but still reject malformed actors, and requests without `actor` behave exactly as `SYSTEM`, preserving all prior behavior.

## ADR-034 — VMI replenishment capped by trailing seven-day consumption

- **Context:** Vendor-managed replenishment must be bounded by real store demand (trailing seven-day consumption scaled by `cover_days`) and must reuse the existing reservation, freeze, order-multiple, stock, and credit rules rather than inventing parallel ones.
- **Decision:** `vmi.py` owns the frozen `VmiConfig`, the inclusive window helper `window_start`, the pure cap `max_replenish_each(trailing_each, cover_days) = (trailing_each * cover_days) // 7`, and `VmiRepository` (configs keyed by `(supplier_id, store_id, sku_id)`, consumption totals keyed by `(store_id, sku_id, day)`), exposed as `state.vmi`. `ops/vmi_ops.vmi_replenish` validates everything into a frozen `ReplenishPlan` before the first mutation: supplier pack conversion (`vendor_packs.convert_quantity`), cap via `max_replenish_each`, `ordering.require_order_multiple`, `lookups.require_unfrozen_position`, the ledger balance guard on `DC:<dc>:AVAILABLE`, and `po_fulfillment.require_credit_available`. On success it posts one `VMI:<po_id>:<sku>` movement `AVAILABLE` → `RESERVED`, charges credit, and stores the PO through `po.PoDraft` with `save_po(po, unit_price)`.
- **Alternatives Considered:** Storing VMI configs and consumption on `SystemState` as more dict pairs (the state container already carries many record families, see ADR-014), or building the PO dictionary by hand (would drift from the `RESERVED` shape WMS dispatch and cancellation expect, see ADR-018).
- **Consequences:** Consumption math is testable without a system instance, a rejected replenishment leaves zero ledger, credit, or PO changes, the stored PO is indistinguishable from a reserved `submit_po` result so `get_po`/`ingest_wms_dispatch`/`cancel_po` work unchanged, and every reused guard keeps one definition (order multiple, freeze, credit, stock).

## ADR-035 — Store credit enforced per `(store_id, supplier_id)` bucket with exact refunds

- **Context:** Store credit used to be one pool per store (`state._credit_used[store_id]`, guarded by `po_fulfillment.require_credit_available` and refunded by `reservation_release.refund_credit`). Credit must now be scoped to a store *and* supplier: a bucket defaults to the store's registered `credit_limit`, `set_supplier_credit` overrides one bucket only, multi-line POs must aggregate cost per supplier and reject atomically when any touched bucket lacks headroom, and every refund path must return credit to exactly the buckets that were charged.
- **Decision:** `credit.py` owns the whole rule set. `CreditBucket` (frozen) renders the public payload; `CreditTerms` (frozen: supplier, SKU, quantity, unit price) is the single representation of what a line costs and which bucket pays; `CreditBuckets` (exposed as `state.credit`) holds the limit overrides, the committed credit per bucket, the amount still committed per `(po_id, supplier_id)`, and the supplier each PO SKU was charged to. Policy functions wrap it: `resolve_supplier_id` (line `supplier_id` else SKU default), `effective_limit`, `bucket`, `supplier_totals`, `require_headroom` (checks *every* touched bucket before any charge), `charge_credit`, `po_credit_costs`, `charged_supplier`, `refund_credit` (per-bucket floor at `0`, reports the amount actually released), and `store_credit_used`. `po_lines.parse_lines` attributes each aggregated SKU to one supplier and threads it through `PoInput.suppliers`, so `po_fulfillment` charges per supplier for both fulfilment strategies; `ops/fefo`, `ops/vmi_ops`, and `ops/cross_dock_ops` build their single-line terms from the SKU default supplier, the VMI supplier, and the supplier PO supplier respectively. `ops/credit_ops` adds `set_supplier_credit` (ADMIN/SYSTEM) and `get_supplier_credit` (read-only), and `permissions.py` registers them in its existing tables. `state.py` lost `_credit_used`/`credit_used`/`increase_credit_used`/`decrease_credit_used`; `PoInput` lost its now-meaningless `credit_limit`. `ARCHITECTURE.md` and the invariant list describe the bucket model.
- **Alternatives Considered:** Keeping a store-wide pool plus a per-supplier overlay (two sources of truth for the same commits, and refunds would have to guess which bucket to credit). Deriving the charged supplier at refund time from `po["lines"]` and the SKU registry (wrong whenever the original `submit_po` line carried an explicit `supplier_id`, and wrong for cross-docked or VMI POs whose supplier is not the SKU default). Refunding `po["total_cost"]` split proportionally across buckets (the public total cost of a fully cross-docked `BACKORDERED` PO is `0` even though the staged units were charged, so the committed credit would leak). Passing the supplier map as a separate argument through the fulfilment helpers (an extra parameter on every call; `PoInput.suppliers` already travels with the lines).
- **Consequences:** Each bucket is checked and charged atomically and independently, existing behavior is preserved for single-supplier flows because a store's default bucket limit equals the registered `credit_limit`, `get_entity("store", ...)` and every PO payload keep their documented shapes (supplier attribution stays outside the public PO dictionary, exactly like unit prices in ADR-028 and reservation metadata in ADR-031), refunds never drive a bucket negative and never leak, and `dispose_rma` reports the store-wide sum of committed credit as its `store_credit_used` field.

## ADR-036 — One append-only event outbox and a settlement fold over it

- **Context:** Every state- or money-changing transition must be observable as a gap-free, ordered event, consumers need cursor paging plus an acknowledgement cursor, and a per-store settlement summary must reflect exactly what happened. Emitting events from a wrapper around `handle` would double-record replays (the idempotent dispatch/receipt caches return the original payload) and could record a transition that later failed a guard; deriving settlement from a separate money ledger would create a second source of truth for the same amounts.
- **Decision:** `outbox.py` owns the whole read/write surface: `EventOutbox` (exposed as `state.outbox`) is an append-only list whose `append` assigns `seq = len(events) + 1` — the only writer, so sequence numbers are strictly gap-free by construction — plus `page(window)`, `events()`, `last_seq()`, `acked_seq()`, and `acknowledge(seq)`; frozen `EventDraft` (pre-sequencing fields), `OutboxEvent` (sequenced, with `to_dict`), `EventQuantum` (quantity + amount), `PageWindow`, and `SettlementSummary`; the type constants; `record_po_event` with the shared `po_quantum`/`po_sku` field rules; and the pure `summarize_settlement`. Each emitting operation appends at the last line of its success path, after every guard and mutation: `po_fulfillment._store_reserved` (so `submit_po` all-or-nothing, split `-A`, and zero-backorder splits are one site), `ops/fefo`, `ops/vmi_ops`, `ops/cross_dock_ops`, `ops/cancellation._cancel_single` (one event per leaf PO actually cancelled), `ops/amendment`, `expiry._expire_po`, `ops/wms` (one site after `_dispatch`, so cached replays never emit), `ops/store_receipts` (only when the payload status became `DELIVERED`), `ops/discrepancies`, `ops/rma_ops`, and `ops/inbound`. `ops/outbox_ops` adds `get_outbox` (default `after_seq = 0`, `limit = 100`, both strict ints validated only when present) and `ack_outbox` (`ADMIN`/`SYSTEM`: `acked_seq <= seq <= last_seq`) and `get_settlement`; `permissions.py` lists the two reads as read-only and the ack as admin-only.
- **Alternatives Considered:** Wrapping `SystemFacade.handle` in an event interceptor (cannot see the domain meaning of a transition without parsing payloads, records replayed idempotent responses, and would need per-op decoding tables). Emitting inside the request parsers before mutation (would break the gap-free invariant whenever a later guard rejects). Storing settlement totals as their own counters (`settlement_dispatched`, `settlement_rma`…) next to the events (a second source of truth that can drift from the outbox, and it would have to be updated on the same paths anyway). One event per PO line (the contract describes one event per transition, and a cancellation of a leaf PO would then need a synthetic aggregate).
- **Consequences:** Sequence numbers cannot have gaps because the only append site runs after all validation and mutation of a transition; replays of `ingest_wms_dispatch`/`ingest_store_receipt` return their cached payload before any append, and failed calls leave the outbox untouched; `entity_id` always names the aggregate whose state changed — the event-type prefix picks it (PO events name the PO the transition applied to, so a discrepancy receipt reports the PO it closes rather than the receipt id, while `RMA_*` reports the RMA and `SPO_RECEIVED` the supplier PO); multi-line POs report the PO's own totals with `sku_id = None`, so the payload never invents a SKU attribution; settlement is a pure fold of events filtered by `store_id`, so it can never disagree with the recorded history, and each event field is described by one rule set in `ARCHITECTURE.md`.

