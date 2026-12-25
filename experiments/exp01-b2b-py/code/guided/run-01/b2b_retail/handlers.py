"""Operation handlers: validate the request, then delegate to owning modules."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any

from b2b_retail.affinity import AffinityService
from b2b_retail.allocation import (
    DEFAULT_FAIR_SHARE_POLICY,
    FAIR_SHARE_POLICIES,
    FairShareDraft,
    FairShareService,
    StoreRequest,
)
from b2b_retail.atp import (
    AtpQueryDraft,
    AtpService,
    CrossDockAtpQueryDraft,
    SubstitutableAtpDraft,
)
from b2b_retail.auth import Authorizer
from b2b_retail.batch import BatchDraft, BatchService, require_batch_requests
from b2b_retail.bins import BinDraft, BinService, PutAwayDraft
from b2b_retail.checkpoints import CheckpointService
from b2b_retail.clock import ClockService
from b2b_retail.credit import CreditService
from b2b_retail.cross_dock import CrossDockDraft, CrossDockService
from b2b_retail.currency import CurrencyService
from b2b_retail.cycle_counts import CycleCountDraft, CycleCountService
from b2b_retail.discrepancies import (
    DiscrepancyReceiptDraft,
    DiscrepancyReceiptService,
)
from b2b_retail.dispatch import (
    DispatchService,
    ShipmentEventDraft,
    StoreReceiptService,
)
from b2b_retail.digest import StateDigestService
from b2b_retail.errors import invalid_request, not_found
from b2b_retail.facade import Handler
from b2b_retail.inbound import GrnDraft, InboundService, SupplierPoDraft
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.lifecycle import (
    DiscontinueSkuDraft,
    LifecycleService,
    SetSubstitutionDraft,
    Substitute,
)
from b2b_retail.lots import (
    ExpiryQuarantineDraft,
    FefoPoDraft,
    LotReceiptDraft,
    LotRecallDraft,
    LotService,
)
from b2b_retail.master_data import ENTITY_TYPES, Dc, MasterData, Sku, Store, Supplier
from b2b_retail.order_rules import OrderRulesService, SkuOrderRulesDraft
from b2b_retail.outbox import DEFAULT_AFTER_SEQ, DEFAULT_LIMIT, OutboxService
from b2b_retail.po_changes import (
    AmendPoDraft,
    CancelPoDraft,
    PoChangeService,
)
from b2b_retail.policies import (
    ALLOCATION_POLICIES,
    POLICY_FEFO_STRICT,
    POLICY_SPLIT_ALLOWED,
    AllocationPolicyBook,
)
from b2b_retail.queries import (
    DEFAULT_QUERY_LIMIT,
    PO_SORT_KEYS,
    PO_SORT_PO_ID,
    SUMMARY_GROUP_BY_KEYS,
    MovementQueryDraft,
    PoQueryDraft,
    QueryService,
)
from b2b_retail.reconciliation import DriftInjection, ReconciliationService
from b2b_retail.region_summary import RegionSummaryService
from b2b_retail.region_transfers import RegionTransferDraft, RegionTransferService
from b2b_retail.regions import RegionService
from b2b_retail.replenishment import PoDraft, ReplenishmentService, RequestedLine
from b2b_retail.replenishment_planning import (
    ReplenishmentPlanningService,
    ReplenishmentPolicyDraft,
    ReplenishmentRunDraft,
    SupplierLeadTimeDraft,
)
from b2b_retail.rma import ALLOWED_DISPOSITIONS, RmaDraft, RmaService
from b2b_retail.stats import SystemStatsService
from b2b_retail.tiers import STORE_TIERS
from b2b_retail.transfers import DcTransferDraft, DcTransferService
from b2b_retail.uom import UOM_UNITS, convert_to_each, sku_pack
from b2b_retail.validation import (
    optional_bool,
    optional_choice,
    optional_iso_date,
    optional_non_negative_int,
    optional_positive_int,
    optional_text,
    require_choice,
    require_field,
    require_int,
    require_iso_date,
    require_non_negative_int,
    require_non_zero_int,
    require_positive_int,
    require_text,
    require_text_list,
)
from b2b_retail.vendor_packs import VendorPackDraft, VendorPackService
from b2b_retail.vmi import (
    ConsumptionDraft,
    VmiConfigDraft,
    VmiReplenishDraft,
    VmiService,
)


@dataclass(frozen=True)
class StockCommand:
    """A validated stock movement request expressed in EACH units."""

    movement_id: str
    dc_id: str
    sku_id: str
    quantity_each: int


def build_handlers(
    *,
    master_data: MasterData,
    ledger: StockLedger,
    replenishment: ReplenishmentService,
    replenishment_planning: ReplenishmentPlanningService,
    inbound: InboundService,
    dispatch: DispatchService,
    store_receipts: StoreReceiptService,
    reconciliation: ReconciliationService,
    affinity: AffinityService,
    bins: BinService,
    transfers: DcTransferService,
    regions: RegionService,
    region_transfers: RegionTransferService,
    region_summary: RegionSummaryService,
    fair_share: FairShareService,
    lots: LotService,
    atp: AtpService,
    discrepancies: DiscrepancyReceiptService,
    rma: RmaService,
    cross_dock: CrossDockService,
    vendor_packs: VendorPackService,
    order_rules: OrderRulesService,
    po_changes: PoChangeService,
    clock: ClockService,
    vmi: VmiService,
    credit_service: CreditService,
    outbox: OutboxService,
    cycle_counts: CycleCountService,
    batch: BatchService,
    lifecycle: LifecycleService,
    policies: AllocationPolicyBook,
    currency: CurrencyService,
    authorizer: Authorizer,
    queries: QueryService,
    checkpoints: CheckpointService,
    stats: SystemStatsService,
    digest: StateDigestService,
) -> dict[str, Handler]:
    """Bind every operation to its collaborators, then guard the mutating ones."""
    handlers: dict[str, Handler] = {
        "register_supplier": partial(register_supplier, master_data),
        "register_dc": partial(register_dc, master_data),
        "register_store": partial(register_store, master_data),
        "register_sku": partial(register_sku, master_data),
        "register_vendor_pack": partial(register_vendor_pack, vendor_packs),
        "register_bin": partial(register_bin, bins),
        "put_away": partial(put_away, bins),
        "get_bin_balance": partial(get_bin_balance, bins),
        "get_dc_bins_summary": partial(get_dc_bins_summary, bins),
        "convert_uom": partial(convert_uom, master_data, vendor_packs),
        "get_entity": partial(get_entity, master_data),
        "set_store_dc_affinity": partial(set_store_dc_affinity, affinity),
        "set_store_region": partial(set_store_region, regions),
        "stock_in": partial(stock_in, master_data, ledger, clock),
        "stock_out": partial(stock_out, master_data, ledger, clock),
        "get_balance": partial(get_balance, master_data, ledger),
        "get_balance_as_of": partial(get_balance_as_of, master_data, ledger),
        "export_ledger": partial(export_ledger, ledger),
        "export_ledger_paged": partial(export_ledger_paged, queries),
        "get_movement_meta": partial(get_movement_meta, ledger),
        "trace_movement": partial(trace_movement, ledger),
        "submit_po": partial(submit_po, replenishment, clock),
        "place_order": partial(place_order, policies, replenishment, lots, clock),
        "set_allocation_policy": partial(set_allocation_policy, policies),
        "get_allocation_policy": partial(get_allocation_policy, policies),
        "get_po": partial(get_po, replenishment),
        "get_po_pricing": partial(get_po_pricing, replenishment),
        "set_store_currency": partial(set_store_currency, currency),
        "set_fx_rate": partial(set_fx_rate, currency),
        "register_price_list": partial(register_price_list, currency),
        "cancel_po": partial(cancel_po, po_changes, clock),
        "amend_po": partial(amend_po, po_changes, clock),
        "create_supplier_po": partial(create_supplier_po, inbound),
        "acknowledge_supplier_po": partial(acknowledge_supplier_po, inbound),
        "receive_supplier_goods": partial(receive_supplier_goods, inbound, clock),
        "receive_cross_dock": partial(receive_cross_dock, cross_dock, clock),
        "get_cross_dock_atp": partial(get_cross_dock_atp, atp),
        "ingest_wms_dispatch": partial(ingest_wms_dispatch, dispatch, clock),
        "ingest_store_receipt": partial(ingest_store_receipt, store_receipts, clock),
        "inject_balance_drift": partial(inject_balance_drift, reconciliation),
        "reconcile_sku": partial(reconcile_sku, reconciliation),
        "rebuild_projection": partial(rebuild_projection, reconciliation),
        "initiate_dc_transfer": partial(initiate_dc_transfer, transfers, clock),
        "complete_dc_transfer": partial(complete_dc_transfer, transfers, clock),
        "get_transfer": partial(get_transfer, transfers),
        "initiate_region_transfer": partial(
            initiate_region_transfer, region_transfers, clock
        ),
        "complete_region_transfer": partial(
            complete_region_transfer, region_transfers, clock
        ),
        "get_region_summary": partial(get_region_summary, region_summary),
        "allocate_fair_share": partial(allocate_fair_share, fair_share, clock),
        "release_allocation": partial(release_allocation, fair_share, clock),
        "receive_lot": partial(receive_lot, lots, clock),
        "reserve_fefo_po": partial(reserve_fefo_po, lots, clock),
        "quarantine_expired_lots": partial(quarantine_expired_lots, lots, clock),
        "get_lot_trace": partial(get_lot_trace, lots),
        "recall_lot": partial(recall_lot, lots, clock),
        "get_atp": partial(get_atp, atp),
        "record_store_discrepancy_receipt": partial(
            record_store_discrepancy_receipt, discrepancies, clock
        ),
        "create_rma": partial(create_rma, rma, clock),
        "dispose_rma": partial(dispose_rma, rma, clock),
        "set_sku_order_rules": partial(set_sku_order_rules, order_rules),
        "set_clock": partial(set_clock, clock),
        "get_clock": partial(get_clock, clock),
        "advance_clock": partial(advance_clock, clock),
        "set_vmi_config": partial(set_vmi_config, vmi),
        "report_store_consumption": partial(report_store_consumption, vmi),
        "vmi_replenish": partial(vmi_replenish, vmi, clock),
        "set_supplier_credit": partial(set_supplier_credit, credit_service),
        "get_supplier_credit": partial(get_supplier_credit, credit_service),
        "get_outbox": partial(get_outbox, outbox),
        "ack_outbox": partial(ack_outbox, outbox),
        "get_settlement": partial(get_settlement, outbox),
        "submit_cycle_count": partial(submit_cycle_count, cycle_counts, clock),
        "submit_batch": partial(submit_batch, batch),
        "discontinue_sku": partial(discontinue_sku, lifecycle),
        "set_substitution": partial(set_substitution, lifecycle),
        "get_substitutable_atp": partial(get_substitutable_atp, atp),
        "set_replenishment_policy": partial(
            set_replenishment_policy, replenishment_planning
        ),
        "set_supplier_lead_time": partial(
            set_supplier_lead_time, replenishment_planning
        ),
        "run_replenishment": partial(run_replenishment, replenishment_planning),
        "query_pos": partial(query_pos, queries),
        "query_movements": partial(query_movements, queries),
        "inventory_summary": partial(inventory_summary, queries),
        "create_checkpoint": partial(create_checkpoint, checkpoints),
        "restore_checkpoint": partial(restore_checkpoint, checkpoints),
        "get_system_stats": partial(get_system_stats, stats),
        "get_state_digest": partial(get_state_digest, digest),
    }
    return authorizer.guard_all(handlers)


def register_supplier(master_data: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    supplier = Supplier(
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        name=require_text(require_field(request, "name"), "name"),
    )
    return master_data.add_supplier(supplier).to_dict()


def register_dc(master_data: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    dc = Dc(
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        name=require_text(require_field(request, "name"), "name"),
        region=require_text(require_field(request, "region"), "region"),
    )
    return master_data.add_dc(dc).to_dict()


def register_store(master_data: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    store = Store(
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        name=require_text(require_field(request, "name"), "name"),
        tier=require_choice(require_field(request, "tier"), "tier", STORE_TIERS),
        credit_limit=require_non_negative_int(
            require_field(request, "credit_limit"), "credit_limit"
        ),
    )
    return master_data.add_store(store).to_dict()


def register_sku(master_data: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    sku = Sku(
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        name=require_text(require_field(request, "name"), "name"),
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        units_per_case=require_positive_int(
            require_field(request, "units_per_case"), "units_per_case"
        ),
        cases_per_pallet=require_positive_int(
            require_field(request, "cases_per_pallet"), "cases_per_pallet"
        ),
    )
    if not master_data.supplier_exists(sku.supplier_id):
        raise not_found("supplier", sku.supplier_id)
    return master_data.add_sku(sku).to_dict()


def register_vendor_pack(
    vendor_packs: VendorPackService, request: dict[str, Any]
) -> dict[str, Any]:
    return vendor_packs.register(_require_vendor_pack_draft(request)).to_dict()


def register_bin(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    """Register one named storage bin; the uniqueness rule lives in the service."""
    return bins.register(_require_bin_draft(request)).to_dict()


def put_away(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    """Park unassigned available stock in one bin; the rules live in the service."""
    return bins.put_away(_require_put_away_draft(request)).to_dict()


def get_bin_balance(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    """Read one bin's holding of one SKU and its remaining capacity."""
    return bins.get_balance(
        require_text(require_field(request, "dc_id"), "dc_id"),
        require_text(require_field(request, "bin_id"), "bin_id"),
        require_text(require_field(request, "sku_id"), "sku_id"),
    ).to_dict()


def get_dc_bins_summary(bins: BinService, request: dict[str, Any]) -> dict[str, Any]:
    """Read one SKU's assigned/unassigned split at a DC and its occupied bins."""
    return bins.get_summary(
        require_text(require_field(request, "dc_id"), "dc_id"),
        require_text(require_field(request, "sku_id"), "sku_id"),
    ).to_dict()


def convert_uom(
    master_data: MasterData,
    vendor_packs: VendorPackService,
    request: dict[str, Any],
) -> dict[str, Any]:
    sku_id = require_text(require_field(request, "sku_id"), "sku_id")
    quantity = require_positive_int(require_field(request, "quantity"), "quantity")
    unit = require_choice(require_field(request, "unit"), "unit", UOM_UNITS)
    supplier_id = optional_text(request, "supplier_id")
    sku = master_data.require_sku(sku_id)
    pack = vendor_packs.resolve(sku, supplier_id)
    return {
        "sku_id": sku.sku_id,
        "quantity_each": convert_to_each(pack, quantity, unit),
        "unit": "EACH",
    }


def get_entity(master_data: MasterData, request: dict[str, Any]) -> dict[str, Any]:
    entity_type = require_choice(
        require_field(request, "entity_type"), "entity_type", ENTITY_TYPES
    )
    entity_id = require_text(require_field(request, "id"), "id")
    return master_data.require_entity(entity_type, entity_id).to_dict()


def set_supplier_credit(
    credit_service: CreditService, request: dict[str, Any]
) -> dict[str, Any]:
    """Override one `(store, supplier)` credit limit; rules live in the service."""
    return credit_service.set_limit(
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        credit_limit=require_non_negative_int(
            require_field(request, "credit_limit"), "credit_limit"
        ),
    ).to_dict()


def get_supplier_credit(
    credit_service: CreditService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one `(store, supplier)` bucket's effective limit, usage and headroom."""
    return credit_service.get(
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
    ).to_dict()


def set_store_dc_affinity(
    affinity: AffinityService, request: dict[str, Any]
) -> dict[str, Any]:
    store_id = require_text(require_field(request, "store_id"), "store_id")
    dc_priority = require_text_list(
        require_field(request, "dc_priority"), "dc_priority"
    )
    return affinity.set(store_id, dc_priority).to_dict()


def set_store_region(
    regions: RegionService, request: dict[str, Any]
) -> dict[str, Any]:
    """Assign a region to a registered store; the assignment book owns the state."""
    return regions.set_store_region(
        require_text(require_field(request, "store_id"), "store_id"),
        require_text(require_field(request, "region"), "region"),
    ).to_dict()


def set_sku_order_rules(
    order_rules: OrderRulesService, request: dict[str, Any]
) -> dict[str, Any]:
    return order_rules.set(_require_sku_order_rules_draft(request)).to_dict()


def set_clock(clock: ClockService, request: dict[str, Any]) -> dict[str, Any]:
    """Set the business clock, or move it forward; no reservation expires here."""
    now = require_iso_date(require_field(request, "now"), "now")
    return clock.set_clock(now).to_dict()


def get_clock(clock: ClockService, request: dict[str, Any]) -> dict[str, Any]:
    del request  # the clock reading takes no parameters
    return clock.get_clock().to_dict()


def advance_clock(clock: ClockService, request: dict[str, Any]) -> dict[str, Any]:
    """Move the business clock forward and expire everything then due."""
    to = require_iso_date(require_field(request, "to"), "to")
    stamp = _movement_stamp(clock, request, "advance_clock")
    return clock.advance_clock(to, stamp=stamp).to_dict()


def set_vmi_config(vmi: VmiService, request: dict[str, Any]) -> dict[str, Any]:
    return vmi.set_config(_require_vmi_config_draft(request)).to_dict()


def report_store_consumption(
    vmi: VmiService, request: dict[str, Any]
) -> dict[str, Any]:
    return vmi.report_consumption(_require_consumption_draft(request)).to_dict()


def vmi_replenish(
    vmi: VmiService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "vmi_replenish")
    return vmi.replenish(_require_vmi_replenish_draft(request), stamp=stamp).to_dict()


def stock_in(
    master_data: MasterData,
    ledger: StockLedger,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    command = _require_stock_command(master_data, request)
    stamp = _movement_stamp(clock, request, "stock_in")
    movement = ledger.record_stock_in(
        command.movement_id,
        command.dc_id,
        command.sku_id,
        command.quantity_each,
        meta=stamp.for_entity(command.movement_id),
    )
    return movement.to_dict()


def stock_out(
    master_data: MasterData,
    ledger: StockLedger,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    command = _require_stock_command(master_data, request)
    stamp = _movement_stamp(clock, request, "stock_out")
    movement = ledger.record_stock_out(
        command.movement_id,
        command.dc_id,
        command.sku_id,
        command.quantity_each,
        meta=stamp.for_entity(command.movement_id),
    )
    return movement.to_dict()


def get_balance(
    master_data: MasterData, ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    bucket = require_text(require_field(request, "bucket"), "bucket")
    sku_id = require_text(require_field(request, "sku_id"), "sku_id")
    master_data.require_sku(sku_id)
    return {
        "bucket": bucket,
        "sku_id": sku_id,
        "quantity_each": ledger.balance(bucket, sku_id),
    }


def get_balance_as_of(
    master_data: MasterData, ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    """Report a bucket's balance as it stood on a business date."""
    bucket = require_text(require_field(request, "bucket"), "bucket")
    sku_id = require_text(require_field(request, "sku_id"), "sku_id")
    as_of_date = require_iso_date(require_field(request, "as_of_date"), "as_of_date")
    master_data.require_sku(sku_id)
    return {
        "bucket": bucket,
        "sku_id": sku_id,
        "as_of_date": as_of_date,
        "quantity_each": ledger.as_of_balance(bucket, sku_id, as_of_date),
    }


def export_ledger(ledger: StockLedger, request: dict[str, Any]) -> dict[str, Any]:
    del request  # the ledger export takes no parameters
    return {"movements": ledger.movements()}


def export_ledger_paged(
    queries: QueryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Export one page of the ledger; the seq-cursor rule lives in `queries`."""
    limit = require_positive_int(require_field(request, "limit"), "limit")
    cursor = optional_text(request, "cursor")
    return queries.export_ledger_paged(limit, cursor).to_dict()


def get_system_stats(
    stats: SystemStatsService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report the current entity and log counts; the read takes no parameters."""
    del request
    return stats.get().to_dict()


def get_state_digest(
    digest: StateDigestService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report the canonical state digest; the read takes no parameters."""
    del request
    return digest.get().to_dict()


def get_movement_meta(ledger: StockLedger, request: dict[str, Any]) -> dict[str, Any]:
    """Report one movement's transfer fields plus its timestamp and cause."""
    movement_id = require_text(require_field(request, "movement_id"), "movement_id")
    return ledger.require(movement_id).meta_dict()


def trace_movement(ledger: StockLedger, request: dict[str, Any]) -> dict[str, Any]:
    """Report every movement of one entity up to and including this movement."""
    movement_id = require_text(require_field(request, "movement_id"), "movement_id")
    return ledger.lineage(movement_id).to_dict()


def submit_po(
    replenishment: ReplenishmentService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "submit_po")
    return replenishment.submit(_require_po_draft(request), stamp=stamp).to_dict()


def place_order(
    policies: AllocationPolicyBook,
    replenishment: ReplenishmentService,
    lots: LotService,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Reserve one store PO under the policy its request or DC resolves to."""
    policy = _resolve_place_order_policy(policies, request)
    stamp = _movement_stamp(clock, request, "place_order")
    if policy == POLICY_FEFO_STRICT:
        sku_id, quantity, unit = _require_fefo_line(request)
        reservation = lots.reserve_fefo_po(
            _fefo_po_draft(request, sku_id=sku_id, quantity=quantity, unit=unit),
            stamp=stamp,
        )
        data = reservation.to_dict()
    else:
        data = replenishment.submit(
            _require_po_draft(request, allow_split=policy == POLICY_SPLIT_ALLOWED),
            stamp=stamp,
        ).to_dict()
    return {**data, "policy_applied": policy}


def set_allocation_policy(
    policies: AllocationPolicyBook, request: dict[str, Any]
) -> dict[str, Any]:
    """Store one scope's allocation policy; the scope rule lives in `policies`."""
    return policies.set_policy(
        require_field(request, "scope"),
        require_choice(
            require_field(request, "policy"), "policy", ALLOCATION_POLICIES
        ),
    ).to_dict()


def get_allocation_policy(
    policies: AllocationPolicyBook, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one scope's effective allocation policy."""
    return policies.get_policy(require_field(request, "scope")).to_dict()


def get_po(
    replenishment: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    po_id = require_text(require_field(request, "po_id"), "po_id")
    return replenishment.get(po_id).to_dict()


def get_po_pricing(
    replenishment: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report the currency and FX lock a PO was priced under."""
    po_id = require_text(require_field(request, "po_id"), "po_id")
    return replenishment.get(po_id).pricing_dict()


def set_store_currency(
    currency: CurrencyService, request: dict[str, Any]
) -> dict[str, Any]:
    """Price one store's future orders in `currency`; rules live in `currency`."""
    return currency.set_store_currency(
        require_text(require_field(request, "store_id"), "store_id"),
        require_text(require_field(request, "currency"), "currency"),
    ).to_dict()


def set_fx_rate(
    currency: CurrencyService, request: dict[str, Any]
) -> dict[str, Any]:
    """Register one PPM exchange rate effective from `effective_date`."""
    return currency.set_fx_rate(
        from_currency=require_text(
            require_field(request, "from_currency"), "from_currency"
        ),
        to_currency=require_text(
            require_field(request, "to_currency"), "to_currency"
        ),
        rate_ppm=require_positive_int(
            require_field(request, "rate_ppm"), "rate_ppm"
        ),
        effective_date=require_iso_date(
            require_field(request, "effective_date"), "effective_date"
        ),
    ).to_dict()


def register_price_list(
    currency: CurrencyService, request: dict[str, Any]
) -> dict[str, Any]:
    """Register one `(sku, supplier, currency)` unit price; rules live in `currency`."""
    return currency.register_price_list(
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        supplier_id=require_text(
            require_field(request, "supplier_id"), "supplier_id"
        ),
        currency=require_text(require_field(request, "currency"), "currency"),
        unit_price=require_non_negative_int(
            require_field(request, "unit_price"), "unit_price"
        ),
    ).to_dict()


def cancel_po(
    po_changes: PoChangeService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "cancel_po")
    return po_changes.cancel(_require_cancel_draft(request), stamp=stamp).to_dict()


def amend_po(
    po_changes: PoChangeService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "amend_po")
    return po_changes.amend(_require_amend_draft(request), stamp=stamp).to_dict()


def create_supplier_po(inbound: InboundService, request: dict[str, Any]) -> dict[str, Any]:
    return inbound.create(_require_supplier_po_draft(request)).to_dict()


def acknowledge_supplier_po(
    inbound: InboundService, request: dict[str, Any]
) -> dict[str, Any]:
    spo_id = require_text(require_field(request, "spo_id"), "spo_id")
    return inbound.acknowledge(spo_id).to_dict()


def receive_supplier_goods(
    inbound: InboundService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "receive_supplier_goods")
    return inbound.receive(_require_grn_draft(request), stamp=stamp).to_dict()


def receive_cross_dock(
    cross_dock: CrossDockService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "receive_cross_dock")
    return cross_dock.receive(_require_cross_dock_draft(request), stamp=stamp).to_dict()


def get_cross_dock_atp(
    atp: AtpService, request: dict[str, Any]
) -> dict[str, Any]:
    return atp.get_cross_dock(_require_cross_dock_atp_query(request)).to_dict()


def ingest_wms_dispatch(
    dispatch: DispatchService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "ingest_wms_dispatch")
    return dispatch.ingest(
        _require_shipment_event_draft(request), stamp=stamp
    ).to_dict()


def ingest_store_receipt(
    store_receipts: StoreReceiptService,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "ingest_store_receipt")
    return store_receipts.ingest(
        _require_shipment_event_draft(request), stamp=stamp
    ).to_dict()


def inject_balance_drift(
    reconciliation: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    return reconciliation.inject_drift(_require_drift_injection(request)).to_dict()


def reconcile_sku(
    reconciliation: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    dc_id, sku_id = _require_dc_sku_refs(request)
    return reconciliation.reconcile(dc_id, sku_id).to_dict()


def rebuild_projection(
    reconciliation: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    dc_id, sku_id = _require_dc_sku_refs(request)
    return reconciliation.rebuild(dc_id, sku_id).to_dict()


def initiate_dc_transfer(
    transfers: DcTransferService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "initiate_dc_transfer")
    return transfers.initiate(
        _require_dc_transfer_draft(request), stamp=stamp
    ).to_dict()


def complete_dc_transfer(
    transfers: DcTransferService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "complete_dc_transfer")
    return transfers.complete(_require_transfer_id(request), stamp=stamp).to_dict()


def get_transfer(
    transfers: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return transfers.get(_require_transfer_id(request)).to_dict()


def initiate_region_transfer(
    region_transfers: RegionTransferService,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Move stock into inter-region transit; the checks live in the service."""
    stamp = _movement_stamp(clock, request, "initiate_region_transfer")
    return region_transfers.initiate(
        _require_region_transfer_draft(request), stamp=stamp
    ).to_dict()


def complete_region_transfer(
    region_transfers: RegionTransferService,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Land an in-transit region transfer in its destination DC."""
    stamp = _movement_stamp(clock, request, "complete_region_transfer")
    return region_transfers.complete(
        _require_transfer_id(request), stamp=stamp
    ).to_dict()


def get_region_summary(
    region_summary: RegionSummaryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Read one region's stock and in-transit totals for one SKU."""
    return region_summary.get(
        require_text(require_field(request, "region"), "region"),
        require_text(require_field(request, "sku_id"), "sku_id"),
    ).to_dict()


def query_pos(queries: QueryService, request: dict[str, Any]) -> dict[str, Any]:
    """Page stored POs; the filters, sorting and keyset rules live in `queries`."""
    return queries.query_pos(_require_po_query(request)).to_dict()


def query_movements(queries: QueryService, request: dict[str, Any]) -> dict[str, Any]:
    """Page ledger movements; the filters and keyset rules live in `queries`."""
    return queries.query_movements(_require_movement_query(request)).to_dict()


def inventory_summary(
    queries: QueryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Roll stock up by one grouping key; the roll-up rules live in `queries`."""
    return queries.inventory_summary(
        require_choice(
            require_field(request, "group_by"), "group_by", SUMMARY_GROUP_BY_KEYS
        ),
        optional_text(request, "sku_id"),
    ).to_dict()


def allocate_fair_share(
    fair_share: FairShareService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "allocate_fair_share")
    return fair_share.allocate(
        _require_fair_share_draft(request), stamp=stamp
    ).to_dict()


def release_allocation(
    fair_share: FairShareService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "release_allocation")
    return fair_share.release(_require_allocation_id(request), stamp=stamp).to_dict()


def receive_lot(
    lots: LotService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "receive_lot")
    return lots.receive(_require_lot_receipt_draft(request), stamp=stamp).to_dict()


def reserve_fefo_po(
    lots: LotService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "reserve_fefo_po")
    return lots.reserve_fefo_po(_require_fefo_po_draft(request), stamp=stamp).to_dict()


def quarantine_expired_lots(
    lots: LotService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "quarantine_expired_lots")
    return lots.quarantine_expired_lots(
        _require_quarantine_draft(request), stamp=stamp
    ).to_dict()


def get_lot_trace(lots: LotService, request: dict[str, Any]) -> dict[str, Any]:
    """Report a lot's current location breakdown; the rule lives in `lots`."""
    return lots.get_trace(
        require_text(require_field(request, "lot_id"), "lot_id")
    ).to_dict()


def recall_lot(
    lots: LotService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    """Recall one lot; the recall rules live in `lots.LotService.recall_lot`."""
    stamp = _movement_stamp(clock, request, "recall_lot")
    return lots.recall_lot(_require_recall_draft(request), stamp=stamp).to_dict()


def submit_cycle_count(
    cycle_counts: CycleCountService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    """Reconcile a physical count; the short-pick rules live in the service."""
    stamp = _movement_stamp(clock, request, "submit_cycle_count")
    return cycle_counts.submit(
        _require_cycle_count_draft(request), stamp=stamp
    ).to_dict()


def submit_batch(batch: BatchService, request: dict[str, Any]) -> dict[str, Any]:
    """Run a batch in seeded order; the permutation and claim live in `batch`."""
    return batch.submit(_require_batch_draft(request)).to_dict()


def discontinue_sku(
    lifecycle: LifecycleService, request: dict[str, Any]
) -> dict[str, Any]:
    """Retire one SKU; the lifecycle rules live in `lifecycle`."""
    return lifecycle.discontinue(_require_discontinue_draft(request)).to_dict()


def set_substitution(
    lifecycle: LifecycleService, request: dict[str, Any]
) -> dict[str, Any]:
    """Replace one SKU's substitute priority list; the rules live in `lifecycle`."""
    return lifecycle.set_substitution(_require_substitution_draft(request)).to_dict()


def get_substitutable_atp(atp: AtpService, request: dict[str, Any]) -> dict[str, Any]:
    """Read a SKU's direct plus substitute-equivalent availability at one DC."""
    return atp.get_substitutable(_require_substitutable_atp_query(request)).to_dict()


def set_replenishment_policy(
    planning: ReplenishmentPlanningService, request: dict[str, Any]
) -> dict[str, Any]:
    """Configure one `(dc_id, sku_id)` pair's replenishment parameters."""
    return planning.set_policy(_require_replenishment_policy_draft(request)).to_dict()


def set_supplier_lead_time(
    planning: ReplenishmentPlanningService, request: dict[str, Any]
) -> dict[str, Any]:
    """Configure one `(supplier_id, sku_id)` pair's contracted lead time."""
    return planning.set_lead_time(
        _require_supplier_lead_time_draft(request)
    ).to_dict()


def run_replenishment(
    planning: ReplenishmentPlanningService, request: dict[str, Any]
) -> dict[str, Any]:
    """Raise one supplier PO per short SKU at one DC on one date."""
    return planning.run(_require_replenishment_run_draft(request)).to_dict()


def get_atp(atp: AtpService, request: dict[str, Any]) -> dict[str, Any]:
    return atp.get(_require_atp_query(request)).to_dict()


def record_store_discrepancy_receipt(
    discrepancies: DiscrepancyReceiptService,
    clock: ClockService,
    request: dict[str, Any],
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "record_store_discrepancy_receipt")
    return discrepancies.record(
        _require_discrepancy_draft(request), stamp=stamp
    ).to_dict()


def create_rma(
    rma: RmaService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    stamp = _movement_stamp(clock, request, "create_rma")
    return rma.create(_require_rma_draft(request), stamp=stamp).to_dict()


def dispose_rma(
    rma: RmaService, clock: ClockService, request: dict[str, Any]
) -> dict[str, Any]:
    rma_id = require_text(require_field(request, "rma_id"), "rma_id")
    disposition = require_choice(
        require_field(request, "disposition"), "disposition", ALLOWED_DISPOSITIONS
    )
    stamp = _movement_stamp(clock, request, "dispose_rma")
    return rma.dispose(rma_id, disposition, stamp=stamp).to_dict()


def get_outbox(outbox: OutboxService, request: dict[str, Any]) -> dict[str, Any]:
    """Page the event outbox; an omitted page field falls back to its default."""
    after_seq = DEFAULT_AFTER_SEQ
    if "after_seq" in request:
        after_seq = require_non_negative_int(request["after_seq"], "after_seq")
    limit = DEFAULT_LIMIT
    if "limit" in request:
        limit = require_positive_int(request["limit"], "limit")
    return outbox.get_outbox(after_seq, limit).to_dict()


def ack_outbox(outbox: OutboxService, request: dict[str, Any]) -> dict[str, Any]:
    """Advance the acknowledged cursor to `seq`; the range rule is the outbox's."""
    seq = require_int(require_field(request, "seq"), "seq")
    return {"acked_seq": outbox.ack_outbox(seq)}


def get_settlement(outbox: OutboxService, request: dict[str, Any]) -> dict[str, Any]:
    """Read a registered store's settlement summary derived from the outbox."""
    return outbox.get_settlement(
        require_text(require_field(request, "store_id"), "store_id")
    ).to_dict()


def create_checkpoint(
    checkpoints: CheckpointService, request: dict[str, Any]
) -> dict[str, Any]:
    """Snapshot all observable system state under one checkpoint id."""
    return checkpoints.create(_require_checkpoint_id(request)).to_dict()


def restore_checkpoint(
    checkpoints: CheckpointService, request: dict[str, Any]
) -> dict[str, Any]:
    """Reinstate the state one saved checkpoint captured."""
    return checkpoints.restore(_require_checkpoint_id(request)).to_dict()


def _require_checkpoint_id(request: dict[str, Any]) -> str:
    return require_text(require_field(request, "checkpoint_id"), "checkpoint_id")


def _movement_stamp(
    clock: ClockService, request: dict[str, Any], op: str
) -> MovementStamp:
    """Resolve the stamp a request puts on every ledger movement it causes.

    The occurred_at is the request's own strict ISO date when it carries one,
    else the business clock's date, else None; the op is the operation name, and
    the entity id is named at the ledger call site that knows it.
    """
    return MovementStamp(
        op=op,
        occurred_at=clock.resolve_occurred_at(
            optional_iso_date(request, "occurred_at")
        ),
    )


def _require_po_query(request: dict[str, Any]) -> PoQueryDraft:
    """Validate the filter and paging shape of a `query_pos` request.

    Business rules (the sort keys and the keyset cursor) live in `queries`.
    """
    sort_by = optional_choice(request, "sort_by", PO_SORT_KEYS)
    return PoQueryDraft(
        store_id=optional_text(request, "store_id"),
        dc_id=optional_text(request, "dc_id"),
        status=optional_text(request, "status"),
        sort_by=PO_SORT_PO_ID if sort_by is None else sort_by,
        limit=_page_limit(request),
        cursor=optional_text(request, "cursor"),
    )


def _require_movement_query(request: dict[str, Any]) -> MovementQueryDraft:
    """Validate the filter and paging shape of a `query_movements` request.

    The movement-cause filter is read from `cause_op`, because `op` names the
    operation being run; the paging rules live in `queries`.
    """
    return MovementQueryDraft(
        sku_id=optional_text(request, "sku_id"),
        bucket=optional_text(request, "bucket"),
        op=optional_text(request, "cause_op"),
        from_date=optional_iso_date(request, "from_date"),
        to_date=optional_iso_date(request, "to_date"),
        limit=_page_limit(request),
        cursor=optional_text(request, "cursor"),
    )


def _page_limit(request: dict[str, Any]) -> int:
    """Resolve a page size: the strict positive int asked for, else the default."""
    limit = optional_positive_int(request, "limit")
    return DEFAULT_QUERY_LIMIT if limit is None else limit


def _require_vendor_pack_draft(request: dict[str, Any]) -> VendorPackDraft:
    """Validate the shape of a `register_vendor_pack` request; rules in the service."""
    return VendorPackDraft(
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        units_per_case=require_positive_int(
            require_field(request, "units_per_case"), "units_per_case"
        ),
        cases_per_pallet=require_positive_int(
            require_field(request, "cases_per_pallet"), "cases_per_pallet"
        ),
    )


def _require_bin_draft(request: dict[str, Any]) -> BinDraft:
    """Validate the shape of a `register_bin` request; rules live in the service."""
    return BinDraft(
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        bin_id=require_text(require_field(request, "bin_id"), "bin_id"),
        zone=require_text(require_field(request, "zone"), "zone"),
        capacity_each=require_positive_int(
            require_field(request, "capacity_each"), "capacity_each"
        ),
    )


def _require_put_away_draft(request: dict[str, Any]) -> PutAwayDraft:
    """Validate the shape of a `put_away` request; rules live in the service."""
    return PutAwayDraft(
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        bin_id=require_text(require_field(request, "bin_id"), "bin_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity_each=require_positive_int(
            require_field(request, "quantity_each"), "quantity_each"
        ),
        lot_id=optional_text(request, "lot_id"),
    )


def _require_sku_order_rules_draft(request: dict[str, Any]) -> SkuOrderRulesDraft:
    """Validate the shape of a `set_sku_order_rules` request; rules in the service."""
    return SkuOrderRulesDraft(
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        order_multiple_each=_optional_present_positive_int(
            request, "order_multiple_each"
        ),
        supplier_id=_optional_present_text(request, "supplier_id"),
        moq_each=_optional_present_positive_int(request, "moq_each"),
    )


def _optional_present_text(request: dict[str, Any], key: str) -> str | None:
    """Return a validated text field when its key is present, else None."""
    if key not in request:
        return None
    return require_text(request[key], key)


def _optional_present_positive_int(request: dict[str, Any], key: str) -> int | None:
    """Return a strict `int >= 1` field when its key is present, else None."""
    if key not in request:
        return None
    return require_positive_int(request[key], key)


def _require_discrepancy_draft(request: dict[str, Any]) -> DiscrepancyReceiptDraft:
    """Validate the shape of a `record_store_discrepancy_receipt` request."""
    return DiscrepancyReceiptDraft(
        receipt_id=require_text(require_field(request, "receipt_id"), "receipt_id"),
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        good_each=require_non_negative_int(
            require_field(request, "good_each"), "good_each"
        ),
        damaged_each=require_non_negative_int(
            require_field(request, "damaged_each"), "damaged_each"
        ),
    )


def _require_rma_draft(request: dict[str, Any]) -> RmaDraft:
    """Validate the shape of a `create_rma` request; rules live in the service."""
    return RmaDraft(
        rma_id=require_text(require_field(request, "rma_id"), "rma_id"),
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
        unit_credit=require_non_negative_int(
            require_field(request, "unit_credit"), "unit_credit"
        ),
        reason=require_text(require_field(request, "reason"), "reason"),
    )


def _require_lot_receipt_draft(request: dict[str, Any]) -> LotReceiptDraft:
    """Validate the shape of a `receive_lot` request; rules live in the service."""
    return LotReceiptDraft(
        lot_id=require_text(require_field(request, "lot_id"), "lot_id"),
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
        supplier_id=optional_text(request, "supplier_id"),
        expiry_date=require_iso_date(
            require_field(request, "expiry_date"), "expiry_date"
        ),
    )


def _resolve_place_order_policy(
    policies: AllocationPolicyBook, request: dict[str, Any]
) -> str:
    """Resolve the policy a `place_order` runs under.

    The request's own `policy` wins; otherwise the policy of the DC the request
    names applies, which falls back to the global policy (and to it directly
    when the request leaves DC selection to the store's affinity).
    """
    override = optional_choice(request, "policy", ALLOCATION_POLICIES)
    if override is not None:
        return override
    return policies.policy_for_dc(optional_text(request, "dc_id"))


def _require_fefo_line(request: dict[str, Any]) -> tuple[str, int, str]:
    """Read the one `(sku_id, quantity, unit)` a FEFO order reserves.

    A FEFO reservation covers exactly one SKU, so a `lines` entry must be a
    single-line list; direct `sku_id`/`quantity`/`unit` fields are accepted too.
    """
    if "sku_id" in request:
        return (
            require_text(request["sku_id"], "sku_id"),
            require_positive_int(require_field(request, "quantity"), "quantity"),
            require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
        )
    lines = _require_po_lines(request)
    if len(lines) != 1:
        raise invalid_request(
            f"{POLICY_FEFO_STRICT} requires exactly one line; got {len(lines)}."
        )
    line = lines[0]
    return line.sku_id, line.quantity, line.unit


def _fefo_po_draft(
    request: dict[str, Any], *, sku_id: str, quantity: int, unit: str
) -> FefoPoDraft:
    """Build a FEFO PO draft from the request's shared fields and its SKU line."""
    return FefoPoDraft(
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        sku_id=sku_id,
        quantity=quantity,
        unit=unit,
        unit_price=optional_non_negative_int(request, "unit_price"),
        as_of_date=optional_iso_date(request, "as_of_date"),
        ttl_days=optional_positive_int(request, "ttl_days"),
        allow_cross_region=optional_bool(request, "allow_cross_region"),
    )


def _require_fefo_po_draft(request: dict[str, Any]) -> FefoPoDraft:
    """Validate the shape of a `reserve_fefo_po` request; rules live in the service."""
    return _fefo_po_draft(
        request,
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
    )


def _require_quarantine_draft(request: dict[str, Any]) -> ExpiryQuarantineDraft:
    """Validate the shape of a `quarantine_expired_lots` request.

    Business rules live in `lots.LotService.quarantine_expired_lots`.
    """
    dc_id, sku_id = _require_dc_sku_refs(request)
    return ExpiryQuarantineDraft(
        dc_id=dc_id,
        sku_id=sku_id,
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _require_recall_draft(request: dict[str, Any]) -> LotRecallDraft:
    """Validate the shape of a `recall_lot` request; rules live in the service.

    A missing `lot_id` names no lot at all, so it fails as `NOT_FOUND` exactly
    like an unknown one; an empty or missing `reason` is malformed input.
    """
    raw_lot_id = request.get("lot_id")
    if raw_lot_id is None:
        raise not_found("lot", "unknown")
    return LotRecallDraft(
        lot_id=require_text(raw_lot_id, "lot_id"),
        reason=require_text(require_field(request, "reason"), "reason"),
    )


def _require_cycle_count_draft(request: dict[str, Any]) -> CycleCountDraft:
    """Validate the shape of a `submit_cycle_count` request; rules in the service."""
    dc_id, sku_id = _require_dc_sku_refs(request)
    return CycleCountDraft(
        count_id=require_text(require_field(request, "count_id"), "count_id"),
        dc_id=dc_id,
        sku_id=sku_id,
        counted_each=require_non_negative_int(
            require_field(request, "counted_each"), "counted_each"
        ),
    )


def _require_atp_query(request: dict[str, Any]) -> AtpQueryDraft:
    """Validate the shape of a `get_atp` request; rules live in the ATP service."""
    dc_id, sku_id = _require_dc_sku_refs(request)
    return AtpQueryDraft(
        dc_id=dc_id,
        sku_id=sku_id,
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _require_fair_share_draft(request: dict[str, Any]) -> FairShareDraft:
    """Validate the shape of an `allocate_fair_share` request; rules live in the service."""
    return FairShareDraft(
        allocation_id=_require_allocation_id(request),
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        requests=_require_store_requests(request),
        ttl_days=optional_positive_int(request, "ttl_days"),
        allow_cross_region=optional_bool(request, "allow_cross_region"),
        policy=(
            optional_choice(request, "policy", FAIR_SHARE_POLICIES)
            or DEFAULT_FAIR_SHARE_POLICY
        ),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _require_allocation_id(request: dict[str, Any]) -> str:
    """Validate the `allocation_id` shared by allocation and release operations."""
    return require_text(require_field(request, "allocation_id"), "allocation_id")


def _require_store_requests(request: dict[str, Any]) -> tuple[StoreRequest, ...]:
    raw_requests = require_field(request, "requests")
    if not isinstance(raw_requests, list):
        raise invalid_request("requests must be a list.")
    if not raw_requests:
        raise invalid_request("requests must contain at least one entry.")
    return tuple(
        _require_store_request(index, entry)
        for index, entry in enumerate(raw_requests)
    )


def _require_store_request(index: int, entry: Any) -> StoreRequest:
    if not isinstance(entry, dict):
        raise invalid_request(f"requests[{index}] must be a dict.")
    return StoreRequest(
        store_id=require_text(
            require_field(entry, "store_id"), f"requests[{index}].store_id"
        ),
        quantity=require_positive_int(
            require_field(entry, "quantity"), f"requests[{index}].quantity"
        ),
        unit=require_choice(
            require_field(entry, "unit"), f"requests[{index}].unit", UOM_UNITS
        ),
    )


def _require_drift_injection(request: dict[str, Any]) -> DriftInjection:
    """Validate the shape of an `inject_balance_drift` request; rules live in the service."""
    return DriftInjection(
        bucket=require_text(require_field(request, "bucket"), "bucket"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        delta_each=require_non_zero_int(
            require_field(request, "delta_each"), "delta_each"
        ),
    )


def _require_transfer_id(request: dict[str, Any]) -> str:
    """Validate the `transfer_id` shared by the transfer lookup/completion operations."""
    return require_text(require_field(request, "transfer_id"), "transfer_id")


def _require_region_transfer_draft(request: dict[str, Any]) -> RegionTransferDraft:
    """Validate the shape of an `initiate_region_transfer` request.

    Business rules live in `region_transfers.RegionTransferService.initiate`.
    """
    return RegionTransferDraft(
        transfer_id=_require_transfer_id(request),
        from_dc_id=require_text(require_field(request, "from_dc_id"), "from_dc_id"),
        to_dc_id=require_text(require_field(request, "to_dc_id"), "to_dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
    )


def _require_dc_transfer_draft(request: dict[str, Any]) -> DcTransferDraft:
    """Validate the shape of an `initiate_dc_transfer` request; rules live in the service."""
    return DcTransferDraft(
        transfer_id=_require_transfer_id(request),
        from_dc_id=require_text(require_field(request, "from_dc_id"), "from_dc_id"),
        to_dc_id=require_text(require_field(request, "to_dc_id"), "to_dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
    )


def _require_dc_sku_refs(request: dict[str, Any]) -> tuple[str, str]:
    """Validate the `(dc_id, sku_id)` pair shared by the reconciliation and ATP ops."""
    return (
        require_text(require_field(request, "dc_id"), "dc_id"),
        require_text(require_field(request, "sku_id"), "sku_id"),
    )


def _require_shipment_event_draft(request: dict[str, Any]) -> ShipmentEventDraft:
    """Validate the event fields shared by the dispatch and store-receipt ops.

    Business rules live in `dispatch.DispatchService.ingest` and
    `dispatch.StoreReceiptService.ingest`.
    """
    return ShipmentEventDraft(
        event_id=require_text(require_field(request, "event_id"), "event_id"),
        idempotency_key=require_text(
            require_field(request, "idempotency_key"), "idempotency_key"
        ),
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        shipment_id=require_text(require_field(request, "shipment_id"), "shipment_id"),
    )


def _require_supplier_po_draft(request: dict[str, Any]) -> SupplierPoDraft:
    """Validate the shape of a `create_supplier_po` request; rules live in the service."""
    return SupplierPoDraft(
        spo_id=require_text(require_field(request, "spo_id"), "spo_id"),
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
    )


def _require_grn_draft(request: dict[str, Any]) -> GrnDraft:
    """Validate the shape of a `receive_supplier_goods` request; rules live in the service."""
    return GrnDraft(
        grn_id=require_text(require_field(request, "grn_id"), "grn_id"),
        spo_id=require_text(require_field(request, "spo_id"), "spo_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
    )


def _require_cross_dock_draft(request: dict[str, Any]) -> CrossDockDraft:
    """Validate the shape of a `receive_cross_dock` request; rules live in the service."""
    return CrossDockDraft(
        grn_id=require_text(require_field(request, "grn_id"), "grn_id"),
        spo_id=require_text(require_field(request, "spo_id"), "spo_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
        target_po_id=require_text(
            require_field(request, "target_po_id"), "target_po_id"
        ),
    )


def _require_cross_dock_atp_query(request: dict[str, Any]) -> CrossDockAtpQueryDraft:
    """Validate the shape of a `get_cross_dock_atp` request; rules live in ATP."""
    dc_id, sku_id = _require_dc_sku_refs(request)
    return CrossDockAtpQueryDraft(
        dc_id=dc_id,
        sku_id=sku_id,
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _require_batch_draft(request: dict[str, Any]) -> BatchDraft:
    """Validate the shape of a `submit_batch` request; rules live in `batch`."""
    return BatchDraft(
        batch_id=require_text(require_field(request, "batch_id"), "batch_id"),
        requests=require_batch_requests(require_field(request, "requests")),
        seed=require_int(require_field(request, "seed"), "seed"),
    )


def _require_po_draft(
    request: dict[str, Any], *, allow_split: bool | None = None
) -> PoDraft:
    """Validate the shape of a `submit_po` request; business rules live in the service.

    `allow_split` overrides the request's own optional field when a caller
    (`place_order`) decides splitting from the allocation policy instead.
    """
    return PoDraft(
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        dc_id=optional_text(request, "dc_id"),
        unit_price=optional_non_negative_int(request, "unit_price"),
        lines=_require_po_lines(request),
        allow_split=(
            optional_bool(request, "allow_split") if allow_split is None else allow_split
        ),
        ttl_days=optional_positive_int(request, "ttl_days"),
        allow_cross_region=optional_bool(request, "allow_cross_region"),
        allow_substitution=optional_bool(request, "allow_substitution"),
    )


def _require_cancel_draft(request: dict[str, Any]) -> CancelPoDraft:
    """Validate the shape of a `cancel_po` request; rules live in `po_changes`."""
    return CancelPoDraft(
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        reason=require_text(require_field(request, "reason"), "reason"),
    )


def _require_discontinue_draft(request: dict[str, Any]) -> DiscontinueSkuDraft:
    """Validate the shape of a `discontinue_sku` request; rules live in `lifecycle`."""
    return DiscontinueSkuDraft(
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        replacement_sku_id=optional_text(request, "replacement_sku_id"),
    )


def _require_substitution_draft(request: dict[str, Any]) -> SetSubstitutionDraft:
    """Validate the shape of a `set_substitution`; rules live in `lifecycle`."""
    return SetSubstitutionDraft(
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        substitutes=_require_substitutes(request),
    )


def _require_substitutes(request: dict[str, Any]) -> tuple[Substitute, ...]:
    """Validate the substitute priority list shape (non-empty, strict ratios)."""
    raw_substitutes = require_field(request, "substitutes")
    if not isinstance(raw_substitutes, list):
        raise invalid_request("substitutes must be a list.")
    if not raw_substitutes:
        raise invalid_request("substitutes must contain at least one entry.")
    return tuple(
        _require_substitute(index, entry)
        for index, entry in enumerate(raw_substitutes)
    )


def _require_substitute(index: int, entry: Any) -> Substitute:
    if not isinstance(entry, dict):
        raise invalid_request(f"substitutes[{index}] must be a dict.")
    return Substitute(
        sku_id=require_text(
            require_field(entry, "sku_id"), f"substitutes[{index}].sku_id"
        ),
        ratio=require_positive_int(
            require_field(entry, "ratio"), f"substitutes[{index}].ratio"
        ),
    )


def _require_substitutable_atp_query(
    request: dict[str, Any],
) -> SubstitutableAtpDraft:
    """Validate the shape of a `get_substitutable_atp` query; rules live in ATP."""
    dc_id, sku_id = _require_dc_sku_refs(request)
    return SubstitutableAtpDraft(dc_id=dc_id, sku_id=sku_id)


def _require_replenishment_policy_draft(
    request: dict[str, Any],
) -> ReplenishmentPolicyDraft:
    """Validate the shape of a `set_replenishment_policy`; rules in the service."""
    return ReplenishmentPolicyDraft(
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        min_each=require_non_negative_int(
            require_field(request, "min_each"), "min_each"
        ),
        max_each=require_non_negative_int(
            require_field(request, "max_each"), "max_each"
        ),
        safety_stock_each=require_non_negative_int(
            require_field(request, "safety_stock_each"), "safety_stock_each"
        ),
    )


def _require_supplier_lead_time_draft(
    request: dict[str, Any],
) -> SupplierLeadTimeDraft:
    """Validate the shape of a `set_supplier_lead_time`; rules in the service."""
    return SupplierLeadTimeDraft(
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        lead_time_days=require_positive_int(
            require_field(request, "lead_time_days"), "lead_time_days"
        ),
    )


def _require_replenishment_run_draft(
    request: dict[str, Any],
) -> ReplenishmentRunDraft:
    """Validate the shape of a `run_replenishment`; the date rule is the clock's."""
    return ReplenishmentRunDraft(
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _require_amend_draft(request: dict[str, Any]) -> AmendPoDraft:
    """Validate the shape of an `amend_po` request; rules live in `po_changes`."""
    return AmendPoDraft(
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        lines=_require_po_lines(request),
    )


def _require_po_lines(request: dict[str, Any]) -> tuple[RequestedLine, ...]:
    raw_lines = require_field(request, "lines")
    if not isinstance(raw_lines, list):
        raise invalid_request("lines must be a list.")
    if not raw_lines:
        raise invalid_request("lines must contain at least one line.")
    return tuple(
        _require_po_line(index, entry) for index, entry in enumerate(raw_lines)
    )


def _require_po_line(index: int, entry: Any) -> RequestedLine:
    if not isinstance(entry, dict):
        raise invalid_request(f"lines[{index}] must be a dict.")
    return RequestedLine(
        sku_id=require_text(require_field(entry, "sku_id"), f"lines[{index}].sku_id"),
        quantity=require_positive_int(
            require_field(entry, "quantity"), f"lines[{index}].quantity"
        ),
        unit=require_choice(
            require_field(entry, "unit"), f"lines[{index}].unit", UOM_UNITS
        ),
        supplier_id=optional_text(entry, "supplier_id"),
    )


def _require_vmi_config_draft(request: dict[str, Any]) -> VmiConfigDraft:
    """Validate the shape of a `set_vmi_config` request; rules live in the service."""
    return VmiConfigDraft(
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        dc_id=require_text(require_field(request, "dc_id"), "dc_id"),
        cover_days=require_positive_int(
            require_field(request, "cover_days"), "cover_days"
        ),
        unit_price=require_non_negative_int(
            require_field(request, "unit_price"), "unit_price"
        ),
    )


def _require_consumption_draft(request: dict[str, Any]) -> ConsumptionDraft:
    """Validate the shape of a `report_store_consumption` request."""
    return ConsumptionDraft(
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        consumed_each=require_positive_int(
            require_field(request, "consumed_each"), "consumed_each"
        ),
        day=require_iso_date(require_field(request, "day"), "day"),
    )


def _require_vmi_replenish_draft(request: dict[str, Any]) -> VmiReplenishDraft:
    """Validate the shape of a `vmi_replenish` request; rules live in the service."""
    return VmiReplenishDraft(
        po_id=require_text(require_field(request, "po_id"), "po_id"),
        supplier_id=require_text(require_field(request, "supplier_id"), "supplier_id"),
        store_id=require_text(require_field(request, "store_id"), "store_id"),
        sku_id=require_text(require_field(request, "sku_id"), "sku_id"),
        quantity=require_positive_int(require_field(request, "quantity"), "quantity"),
        unit=require_choice(require_field(request, "unit"), "unit", UOM_UNITS),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def _require_stock_command(master_data: MasterData, request: dict[str, Any]) -> StockCommand:
    """Validate the shared stock_in/stock_out fields and convert to EACH units."""
    movement_id = require_text(require_field(request, "movement_id"), "movement_id")
    dc_id = require_text(require_field(request, "dc_id"), "dc_id")
    sku_id = require_text(require_field(request, "sku_id"), "sku_id")
    quantity = require_positive_int(require_field(request, "quantity"), "quantity")
    unit = require_choice(require_field(request, "unit"), "unit", UOM_UNITS)
    master_data.require_dc(dc_id)
    sku = master_data.require_sku(sku_id)
    return StockCommand(
        movement_id=movement_id,
        dc_id=dc_id,
        sku_id=sku_id,
        quantity_each=convert_to_each(sku_pack(sku), quantity, unit),
    )
