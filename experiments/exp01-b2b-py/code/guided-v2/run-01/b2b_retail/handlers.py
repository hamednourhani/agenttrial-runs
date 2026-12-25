"""Operation handlers: validate request fields, delegate, return ``data``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .affinity import StoreDcAffinityBook, parse_store_dc_affinity
from .allocation_policies import (
    AllocationPolicyService,
    parse_policy_scope,
    parse_policy_update,
)
from .atp import AtpService, parse_atp_query, parse_cross_dock_atp_query
from .batch import BatchService, parse_batch_request
from .bins import (
    BinService,
    parse_bin,
    parse_bin_query,
    parse_dc_bins_query,
    parse_put_away,
)
from .business_clock import BusinessClock
from .checkpoint import CheckpointService, parse_checkpoint_id
from .cross_dock import CrossDockService, parse_cross_dock
from .credit import (
    SupplierCreditService,
    parse_supplier_credit_policy,
    parse_supplier_credit_target,
)
from .currency import parse_fx_rate
from .cycle_counts import CycleCountService, parse_cycle_count
from .dc_transfers import DcTransferService, parse_dc_transfer
from .expiry import ExpiryService
from .fair_share import FairShareService, parse_allocation
from .ledger import (
    EXTERNAL_VENDOR_BUCKET,
    OUTBOUND_CONSUMED_BUCKET,
    StockLedger,
    dc_available_bucket,
)
from .lot_recall import LotRecallService, parse_lot_recall
from .lots import (
    LotService,
    parse_fefo_po_request,
    parse_lot_receipt,
    parse_quarantine_scope,
)
from .master_data import ENTITY_TYPES, MasterDataCatalog
from .models import STORE_TIERS, CauseRef, Dc, Sku, Store, Supplier
from .order_rules import OrderRulesBook, parse_order_rule_update
from .outbox import EventOutbox, parse_outbox_query
from .place_order import PlaceOrderService
from .po_changes import PurchaseOrderChangeService
from .price_lists import (
    PricingService,
    parse_price_list_entry,
    parse_store_currency,
)
from .purchase_orders import (
    PurchaseOrderService,
    parse_po_amendment,
    parse_po_submission,
)
from .read_models import (
    InventorySummaryService,
    LedgerExportService,
    MovementQueryService,
    PurchaseOrderQueryService,
    SystemStatsService,
    parse_inventory_summary_query,
    parse_ledger_export_query,
    parse_movement_query,
    parse_po_query,
)
from .reconciliation import ReconciliationService
from .replenishment import (
    ReplenishmentService,
    parse_replenishment_policy,
    parse_replenishment_run,
    parse_supplier_lead_time,
)
from .region_transfers import RegionTransferService, parse_region_transfer
from .regions import (
    RegionSummaryService,
    StoreRegionBook,
    parse_region_summary_query,
    parse_store_region,
)
from .rma import (
    RmaService,
    parse_rma,
    parse_rma_disposal,
)
from .sku_lifecycle import (
    SkuLifecycleBook,
    SubstitutableAtpService,
    parse_discontinuation,
    parse_sku_substitutions,
    parse_substitutable_atp_query,
)
from .state_digest import StateDigestService
from .store_discrepancies import (
    StoreDiscrepancyService,
    parse_store_discrepancy,
)
from .store_receipts import StoreReceiptService, parse_store_receipt
from .supplier_receiving import (
    SupplierReceivingService,
    parse_goods_receipt,
    parse_supplier_po,
)
from .uom import BASE_UNIT, UOM_UNITS, convert_to_each
from .validation import (
    optional_iso_date,
    require_choice,
    require_int,
    require_iso_date,
    require_non_empty_str,
    require_non_zero_int,
)
from .vendor_packs import (
    VendorPackBook,
    parse_vendor_pack,
    request_supplier_id,
)
from .vmi import (
    VmiService,
    parse_consumption_report,
    parse_vmi_config,
    parse_vmi_replenish,
)
from .wms_dispatch import WmsDispatchService, parse_wms_dispatch


def register_supplier(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    supplier = Supplier(
        supplier_id=require_non_empty_str(request, "supplier_id"),
        name=require_non_empty_str(request, "name"),
    )
    return catalog.add_supplier(supplier).as_dict()


def register_dc(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    dc = Dc(
        dc_id=require_non_empty_str(request, "dc_id"),
        name=require_non_empty_str(request, "name"),
        region=require_non_empty_str(request, "region"),
    )
    return catalog.add_dc(dc).as_dict()


def register_store(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    store = Store(
        store_id=require_non_empty_str(request, "store_id"),
        name=require_non_empty_str(request, "name"),
        tier=require_choice(request, "tier", STORE_TIERS),
        credit_limit=require_int(request, "credit_limit", minimum=0),
    )
    return catalog.add_store(store).as_dict()


def register_sku(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    sku = Sku(
        sku_id=require_non_empty_str(request, "sku_id"),
        name=require_non_empty_str(request, "name"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
        units_per_case=require_int(request, "units_per_case", minimum=1),
        cases_per_pallet=require_int(request, "cases_per_pallet", minimum=1),
    )
    catalog.get_supplier(sku.supplier_id)
    return catalog.add_sku(sku).as_dict()


def register_vendor_pack(
    packs: VendorPackBook,
    catalog: MasterDataCatalog,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Register one supplier's pack configuration for a SKU."""
    return packs.register(parse_vendor_pack(request), catalog).as_dict()


def convert_uom(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    request: dict[str, Any],
) -> dict[str, Any]:
    sku_id = require_non_empty_str(request, "sku_id")
    unit = require_choice(request, "unit", UOM_UNITS)
    quantity = require_int(request, "quantity", minimum=1)
    sku = catalog.get_sku(sku_id)
    pack = packs.resolve(sku, request_supplier_id(request))
    return {
        "sku_id": sku.sku_id,
        "quantity_each": convert_to_each(pack, quantity, unit),
        "unit": BASE_UNIT,
    }


def get_entity(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    entity_type = require_choice(request, "entity_type", ENTITY_TYPES)
    entity_id = require_non_empty_str(request, "id")
    return catalog.fetch_entity(entity_type, entity_id).as_dict()


@dataclass(frozen=True)
class _StockMovementRequest:
    """Validated stock-in/stock-out request, with the quantity converted to EACH."""

    movement_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    occurred_at: str | None


def _parse_stock_movement(
    catalog: MasterDataCatalog, clock: BusinessClock, request: dict[str, Any]
) -> _StockMovementRequest:
    """Validate the fields shared by ``stock_in`` and ``stock_out``."""
    movement_id = require_non_empty_str(request, "movement_id")
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    quantity = require_int(request, "quantity", minimum=1)
    unit = require_choice(request, "unit", UOM_UNITS)
    occurred_at = clock.date_or_clock(optional_iso_date(request, "occurred_at"))
    catalog.get_dc(dc_id)
    sku = catalog.get_sku(sku_id)
    return _StockMovementRequest(
        movement_id=movement_id,
        dc_id=dc_id,
        sku_id=sku.sku_id,
        quantity_each=convert_to_each(sku, quantity, unit),
        occurred_at=occurred_at,
    )


def stock_in(
    ledger: StockLedger,
    catalog: MasterDataCatalog,
    clock: BusinessClock,
    request: dict[str, Any],
) -> dict[str, Any]:
    parsed = _parse_stock_movement(catalog, clock, request)
    movement = ledger.record(
        movement_id=parsed.movement_id,
        from_bucket=EXTERNAL_VENDOR_BUCKET,
        to_bucket=dc_available_bucket(parsed.dc_id),
        sku_id=parsed.sku_id,
        quantity_each=parsed.quantity_each,
        occurred_at=parsed.occurred_at,
        cause_ref=CauseRef(op="stock_in", id=parsed.movement_id),
    )
    return movement.as_dict()


def stock_out(
    ledger: StockLedger,
    catalog: MasterDataCatalog,
    clock: BusinessClock,
    request: dict[str, Any],
) -> dict[str, Any]:
    parsed = _parse_stock_movement(catalog, clock, request)
    movement = ledger.record(
        movement_id=parsed.movement_id,
        from_bucket=dc_available_bucket(parsed.dc_id),
        to_bucket=OUTBOUND_CONSUMED_BUCKET,
        sku_id=parsed.sku_id,
        quantity_each=parsed.quantity_each,
        occurred_at=parsed.occurred_at,
        cause_ref=CauseRef(op="stock_out", id=parsed.movement_id),
    )
    return movement.as_dict()


def get_balance(
    ledger: StockLedger, catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    bucket = require_non_empty_str(request, "bucket")
    sku_id = require_non_empty_str(request, "sku_id")
    sku = catalog.get_sku(sku_id)
    return {
        "bucket": bucket,
        "sku_id": sku.sku_id,
        "quantity_each": ledger.balance(bucket, sku.sku_id),
    }


def export_ledger(
    ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    return {"movements": ledger.export_movements()}


def get_movement_meta(
    ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one movement's business time and causal lineage metadata."""
    movement = ledger.movement(require_non_empty_str(request, "movement_id"))
    return movement.meta_dict()


def get_balance_as_of(
    ledger: StockLedger, catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    """Report the business-time balance of ``(bucket, sku)`` as of a date."""
    bucket = require_non_empty_str(request, "bucket")
    sku_id = require_non_empty_str(request, "sku_id")
    as_of_date = require_iso_date(request, "as_of_date")
    sku = catalog.get_sku(sku_id)
    return {
        "bucket": bucket,
        "sku_id": sku.sku_id,
        "as_of_date": as_of_date,
        "quantity_each": ledger.balance_as_of(bucket, sku.sku_id, as_of_date),
    }


def trace_movement(
    ledger: StockLedger, request: dict[str, Any]
) -> dict[str, Any]:
    """Report every movement sharing one cause, up to and including a movement."""
    movement = ledger.movement(require_non_empty_str(request, "movement_id"))
    return {
        "movement_id": movement.movement_id,
        "entity_id": movement.cause_ref.id,
        "chain": [
            link.lineage_entry() for link in ledger.cause_chain(movement)
        ],
    }


def set_clock(clock: BusinessClock, request: dict[str, Any]) -> dict[str, Any]:
    """Set the business clock, or move it forward (never backwards)."""
    return {"now": clock.set_to(require_iso_date(request, "now"))}


def get_clock(clock: BusinessClock) -> dict[str, Any]:
    """Report the current business date, or ``None`` while the clock is unset."""
    return {"now": clock.now()}


def advance_clock(
    service: ExpiryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Move the business clock forward and expire every lapsed reservation."""
    return service.advance_to(
        require_iso_date(request, "to"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    ).as_dict()


def inject_balance_drift(
    ledger: StockLedger, catalog: MasterDataCatalog, request: dict[str, Any]
) -> dict[str, Any]:
    """Corrupt a materialized balance only; the ledger stays untouched."""
    bucket = require_non_empty_str(request, "bucket")
    sku_id = require_non_empty_str(request, "sku_id")
    delta_each = require_non_zero_int(request, "delta_each")
    sku = catalog.get_sku(sku_id)
    materialized = ledger.adjust_materialized(bucket, sku.sku_id, delta_each)
    return {
        "bucket": bucket,
        "sku_id": sku.sku_id,
        "materialized_each": materialized,
    }


def reconcile_sku(
    service: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.reconcile(service.parse_scope(request)).as_dict()


def rebuild_projection(
    service: ReconciliationService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.rebuild(service.parse_scope(request)).as_dict()


def set_store_dc_affinity(
    affinity: StoreDcAffinityBook,
    catalog: MasterDataCatalog,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Replace a store's DC routing priority list."""
    return affinity.set(parse_store_dc_affinity(catalog, request)).as_dict()


def set_store_region(
    catalog: MasterDataCatalog,
    regions: StoreRegionBook,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Assign the region a store's replenishment is restricted to."""
    return regions.set(parse_store_region(catalog, request)).as_dict()


def set_sku_order_rules(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    rules: OrderRulesBook,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Set a SKU's order multiple and/or one supplier's minimum order quantity."""
    return rules.apply(parse_order_rule_update(catalog, packs, request)).as_dict()


def submit_po(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    service: PurchaseOrderService,
    request: dict[str, Any],
) -> dict[str, Any]:
    submission = parse_po_submission(catalog, packs, request)
    return service.submit(submission).as_dict()


def get_po(service: PurchaseOrderService, request: dict[str, Any]) -> dict[str, Any]:
    return service.get(require_non_empty_str(request, "po_id")).as_dict()


def get_po_pricing(
    service: PurchaseOrderService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one purchase order's currency, original cost and locked FX rate."""
    order = service.get(require_non_empty_str(request, "po_id"))
    return {"po_id": order.po_id, **order.pricing.as_dict()}


def set_store_currency(
    service: PricingService, request: dict[str, Any]
) -> dict[str, Any]:
    """Set the currency one registered store trades in."""
    return service.set_store_currency(parse_store_currency(request)).as_dict()


def set_fx_rate(
    service: PricingService, request: dict[str, Any]
) -> dict[str, Any]:
    """Register an exchange rate in parts per million, effective from a date."""
    return service.register_fx_rate(parse_fx_rate(request)).as_dict()


def register_price_list(
    service: PricingService, request: dict[str, Any]
) -> dict[str, Any]:
    """Register the unit price of one ``(sku, supplier)`` pair in one currency."""
    return service.register_price(parse_price_list_entry(request)).as_dict()


def discontinue_sku(
    catalog: MasterDataCatalog,
    lifecycle: SkuLifecycleBook,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Retire a SKU from new orders, optionally naming its replacement."""
    return lifecycle.discontinue(
        parse_discontinuation(catalog, request)
    ).as_dict()


def set_substitution(
    catalog: MasterDataCatalog,
    lifecycle: SkuLifecycleBook,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Replace a SKU's ordered substitute priority list."""
    return lifecycle.set_substitutions(
        parse_sku_substitutions(catalog, lifecycle, request)
    ).as_dict()


def get_substitutable_atp(
    catalog: MasterDataCatalog,
    service: SubstitutableAtpService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Report substitute-inclusive availability for one ``(dc_id, sku_id)`` pair."""
    return service.query(
        parse_substitutable_atp_query(catalog, request)
    ).as_dict()


def place_order(
    service: PlaceOrderService, request: dict[str, Any]
) -> dict[str, Any]:
    """Place one order under the allocation policy resolved for it."""
    return service.place(request)


def set_allocation_policy(
    catalog: MasterDataCatalog,
    service: AllocationPolicyService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Configure the allocation policy of ``GLOBAL`` or one ``DC:<dc_id>``."""
    return service.set_policy(parse_policy_update(catalog, request)).as_dict()


def get_allocation_policy(
    catalog: MasterDataCatalog,
    service: AllocationPolicyService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Report the allocation policy one scope resolves to."""
    return service.get_policy(parse_policy_scope(catalog, request)).as_dict()


def set_supplier_credit(
    service: SupplierCreditService, request: dict[str, Any]
) -> dict[str, Any]:
    """Override one supplier's credit limit for a store."""
    return service.set_limit(parse_supplier_credit_policy(request)).as_dict()


def get_supplier_credit(
    service: SupplierCreditService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one ``(store, supplier)`` credit limit, its usage and headroom."""
    return service.get(parse_supplier_credit_target(request)).as_dict()


def cancel_po(
    service: PurchaseOrderChangeService, request: dict[str, Any]
) -> dict[str, Any]:
    """Cancel a pre-dispatch purchase order, releasing its stock and credit."""
    po_id = require_non_empty_str(request, "po_id")
    require_non_empty_str(request, "reason")
    return service.cancel(
        po_id, occurred_at=optional_iso_date(request, "occurred_at")
    ).as_dict()


def amend_po(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    service: PurchaseOrderChangeService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Decrease a reserved purchase order's quantities, releasing the difference."""
    return service.amend(parse_po_amendment(catalog, packs, request)).as_dict()


def create_supplier_po(
    service: SupplierReceivingService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.create(parse_supplier_po(request)).as_dict()


def acknowledge_supplier_po(
    service: SupplierReceivingService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.acknowledge(require_non_empty_str(request, "spo_id")).as_dict()


def receive_supplier_goods(
    service: SupplierReceivingService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.receive(parse_goods_receipt(request)).as_dict()


def ingest_wms_dispatch(
    service: WmsDispatchService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.ingest(parse_wms_dispatch(request)).as_dict()


def ingest_store_receipt(
    service: StoreReceiptService, request: dict[str, Any]
) -> dict[str, Any]:
    """Book a store receipt, deferring it when its dispatch has not arrived yet."""
    return service.ingest(parse_store_receipt(request)).as_dict()


def initiate_dc_transfer(
    service: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.initiate(parse_dc_transfer(request)).as_dict()


def initiate_region_transfer(
    service: RegionTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    """Park a source DC's stock for a destination DC in another region."""
    return service.initiate(parse_region_transfer(request)).as_dict()


def complete_region_transfer(
    service: RegionTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    """Land an in-transit region transfer in the destination DC."""
    return service.complete(
        require_non_empty_str(request, "transfer_id"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    ).as_dict()


def get_region_summary(
    catalog: MasterDataCatalog,
    service: RegionSummaryService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Report one region's available, reserved and in-transit stock of one SKU."""
    return service.summary(parse_region_summary_query(catalog, request)).as_dict()


def record_store_discrepancy_receipt(
    service: StoreDiscrepancyService, request: dict[str, Any]
) -> dict[str, Any]:
    """Book a counted store receipt that reports damaged or short units."""
    return service.record(parse_store_discrepancy(request)).as_dict()


def create_rma(service: RmaService, request: dict[str, Any]) -> dict[str, Any]:
    """Quarantine returned store stock at a DC and record its credit."""
    return service.create(parse_rma(request)).as_dict()


def dispose_rma(service: RmaService, request: dict[str, Any]) -> dict[str, Any]:
    """Restock a quarantined RMA or return it to its vendor for credit."""
    return service.dispose(parse_rma_disposal(request)).as_dict()


def complete_dc_transfer(
    service: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.complete(
        require_non_empty_str(request, "transfer_id"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    ).as_dict()


def get_transfer(
    service: DcTransferService, request: dict[str, Any]
) -> dict[str, Any]:
    return service.get(require_non_empty_str(request, "transfer_id")).as_dict()


def allocate_fair_share(
    catalog: MasterDataCatalog,
    service: FairShareService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Ration scarce DC stock of one SKU across competing stores by tier priority."""
    return service.allocate(parse_allocation(catalog, request)).as_dict()


def release_allocation(
    service: FairShareService, request: dict[str, Any]
) -> dict[str, Any]:
    """Give an active fair-share allocation's reserved stock back to its DC."""
    allocation_id = require_non_empty_str(request, "allocation_id")
    return service.release(
        allocation_id, occurred_at=optional_iso_date(request, "occurred_at")
    ).as_dict()


def receive_lot(
    catalog: MasterDataCatalog,
    packs: VendorPackBook,
    service: LotService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Book a new expiry-dated lot into a DC's available bucket."""
    return service.receive(parse_lot_receipt(catalog, packs, request)).as_dict()


def reserve_fefo_po(
    catalog: MasterDataCatalog,
    service: LotService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Reserve a store PO from eligible lots, earliest expiry first."""
    return service.reserve_fefo(parse_fefo_po_request(catalog, request)).as_dict()


def quarantine_expired_lots(
    catalog: MasterDataCatalog,
    service: LotService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Write expired on-hand lots off to the ``LOSS:EXPIRED`` bucket."""
    return service.quarantine_expired(parse_quarantine_scope(catalog, request)).as_dict()


def get_lot_trace(
    service: LotRecallService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one lot's current location breakdown across the whole lifecycle."""
    return service.trace(require_non_empty_str(request, "lot_id")).as_dict()


def recall_lot(
    service: LotRecallService, request: dict[str, Any]
) -> dict[str, Any]:
    """Recall one lot: quarantine its stock and settle the POs holding it."""
    return service.recall(parse_lot_recall(request)).as_dict()


def get_atp(
    catalog: MasterDataCatalog,
    service: AtpService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Report available-to-promise for one ``(dc_id, sku_id)`` across echelons."""
    return service.query(parse_atp_query(catalog, request)).as_dict()


def receive_cross_dock(
    service: CrossDockService, request: dict[str, Any]
) -> dict[str, Any]:
    """Cross-dock an inbound supplier receipt onto a backordered store PO."""
    return service.receive(parse_cross_dock(request)).as_dict()


def get_cross_dock_atp(
    catalog: MasterDataCatalog,
    service: AtpService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Report cross-dock availability-to-promise for one ``(dc_id, sku_id)``."""
    return service.query_cross_dock(
        parse_cross_dock_atp_query(catalog, request)
    ).as_dict()


def set_vmi_config(
    service: VmiService, request: dict[str, Any]
) -> dict[str, Any]:
    """Create or replace one supplier/store/SKU vendor-managed inventory config."""
    return service.set_config(parse_vmi_config(request)).as_dict()


def report_store_consumption(
    service: VmiService, request: dict[str, Any]
) -> dict[str, Any]:
    """Accumulate one day of a store's consumption of one SKU."""
    return service.report_consumption(parse_consumption_report(request)).as_dict()


def vmi_replenish(
    service: VmiService, request: dict[str, Any]
) -> dict[str, Any]:
    """Reserve a VMI purchase order capped by trailing store consumption."""
    return service.replenish(parse_vmi_replenish(request)).as_dict()


def submit_cycle_count(
    service: CycleCountService, request: dict[str, Any]
) -> dict[str, Any]:
    """Reconcile a physical cycle count against a DC's available and reserved stock."""
    return service.submit(parse_cycle_count(request)).as_dict()


def submit_batch(batch_service: BatchService, request: dict[str, Any]) -> dict[str, Any]:
    """Execute a seeded batch of inner requests, recording each one's envelope."""
    return batch_service.submit(parse_batch_request(request)).as_dict()


def get_outbox(outbox: EventOutbox, request: dict[str, Any]) -> dict[str, Any]:
    """Return one page of outbox events plus the outbox cursor positions."""
    return outbox.page(parse_outbox_query(request)).as_dict()


def ack_outbox(outbox: EventOutbox, request: dict[str, Any]) -> dict[str, Any]:
    """Advance the outbox acknowledgement cursor to one recorded event."""
    return {"acked_seq": outbox.ack(require_int(request, "seq", minimum=0))}


def get_settlement(
    catalog: MasterDataCatalog, outbox: EventOutbox, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one registered store's settlement, derived from its own events."""
    store = catalog.get_store(require_non_empty_str(request, "store_id"))
    return outbox.settlement(store.store_id).as_dict()


def register_bin(service: BinService, request: dict[str, Any]) -> dict[str, Any]:
    """Register one named storage bin of a DC."""
    return service.register(parse_bin(request))


def put_away(service: BinService, request: dict[str, Any]) -> dict[str, Any]:
    """Assign a DC's UNASSIGNED available stock of one SKU to one of its bins."""
    return service.put_away(parse_put_away(request))


def get_bin_balance(
    service: BinService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report one bin's EACH of one SKU and the capacity it has left."""
    return service.balance(parse_bin_query(request))


def get_dc_bins_summary(
    service: BinService, request: dict[str, Any]
) -> dict[str, Any]:
    """Report how a DC's available stock of one SKU splits into UNASSIGNED and bins."""
    return service.summary(parse_dc_bins_query(request))


def set_replenishment_policy(
    service: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    """Configure one ``(dc_id, sku_id)`` replenishment policy."""
    return service.set_policy(parse_replenishment_policy(request)).as_dict()


def set_supplier_lead_time(
    service: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    """Configure the contracted lead time of one ``(supplier_id, sku_id)`` pair."""
    return service.set_lead_time(parse_supplier_lead_time(request)).as_dict()


def run_replenishment(
    service: ReplenishmentService, request: dict[str, Any]
) -> dict[str, Any]:
    """Plan and raise the replenishment supplier POs of one DC."""
    return service.run(parse_replenishment_run(request)).as_dict()


def query_pos(
    service: PurchaseOrderQueryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Return one keyset-paginated page of the stored purchase orders."""
    return service.query(parse_po_query(request)).as_dict()


def query_movements(
    service: MovementQueryService, request: dict[str, Any]
) -> dict[str, Any]:
    """Return one keyset-paginated page of the ledger's movements."""
    return service.query(parse_movement_query(request)).as_dict()


def inventory_summary(
    catalog: MasterDataCatalog,
    service: InventorySummaryService,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Aggregate stock by DC, region, SKU or lot."""
    return service.summary(parse_inventory_summary_query(catalog, request))


def export_ledger_paged(
    service: LedgerExportService, request: dict[str, Any]
) -> dict[str, Any]:
    """Return one sequence-ordered page of the ledger's movements."""
    return service.page(parse_ledger_export_query(request)).as_dict()


def get_system_stats(service: SystemStatsService) -> dict[str, Any]:
    """Report the system's entity and log counts."""
    return service.snapshot().as_dict()


def get_state_digest(service: StateDigestService) -> dict[str, Any]:
    """Report the canonical digest of balances, credit, PO statuses and logs."""
    return service.digest().as_dict()


def create_checkpoint(
    service: CheckpointService, request: dict[str, Any]
) -> dict[str, Any]:
    """Capture all system state under one checkpoint id."""
    return service.create(parse_checkpoint_id(request)).as_dict()


def restore_checkpoint(
    service: CheckpointService, request: dict[str, Any]
) -> dict[str, Any]:
    """Replace all live system state with a fresh copy of one checkpoint."""
    return service.restore(parse_checkpoint_id(request)).as_dict()
