"""Composition root: wire collaborators and register every operation once."""

from __future__ import annotations

from . import handlers
from .affinity import StoreDcAffinityBook
from .allocation_policies import (
    AllocationPolicyBook,
    AllocationPolicyService,
)
from .atp import AtpService
from .batch import BatchService, SubmittedBatchBook
from .bins import BinBook, BinService
from .business_clock import BusinessClock
from .checkpoint import CheckpointService, StateRoot, StateSnapshotter
from .credit import CreditBook, SupplierCreditService
from .cross_dock import CrossDockService
from .currency import FxRateBook, StoreCurrencyBook
from .cycle_counts import CycleCountBook, CycleCountService
from .dc_transfers import DcTransferBook, DcTransferService
from .envelope import Handler, SystemFacade
from .expiry import ExpiryService
from .fair_share import AllocationBook, FairShareService
from .idempotency import IdempotencyRegistry
from .ledger import StockLedger
from .lot_recall import LotRecallService
from .lots import LotBook, LotService
from .master_data import MasterDataCatalog
from .order_rules import OrderRulesBook
from .outbox import EventOutbox
from .permissions import Authorizer, build_policies
from .place_order import PlaceOrderService
from .po_changes import PurchaseOrderChangeService
from .price_lists import PriceListBook, PricingService
from .purchase_orders import PurchaseOrderBook, PurchaseOrderService
from .read_models import (
    InventorySummaryService,
    LedgerExportService,
    MovementQueryService,
    PurchaseOrderQueryService,
    SystemStatsService,
)
from .reconciliation import FreezeBook, ReconciliationService
from .region_transfers import RegionTransferBook, RegionTransferService
from .regions import RegionSummaryService, StoreRegionBook
from .replenishment import (
    ReplenishmentPolicyBook,
    ReplenishmentService,
    SupplierLeadTimeBook,
)
from .rma import RmaBook, RmaService
from .sku_lifecycle import (
    SkuLifecycleBook,
    SubstitutableAtpService,
)
from .state_digest import StateDigestService
from .store_discrepancies import (
    DiscrepancyReceiptBook,
    StoreDiscrepancyService,
)
from .store_receipts import StoreReceiptService
from .supplier_receiving import (
    GoodsReceiptBook,
    SupplierPoBook,
    SupplierReceivingService,
)
from .vendor_packs import VendorPackBook
from .vmi import VmiBook, VmiService
from .wms_dispatch import WmsDispatchService


def create_system() -> SystemFacade:
    """Return a fresh, fully isolated system instance."""
    catalog = MasterDataCatalog()
    bins = BinBook()
    ledger = StockLedger(on_available_debit=bins.deduct_available)
    credit = CreditBook()
    purchase_orders = PurchaseOrderBook()
    freezes = FreezeBook()
    store_affinity = StoreDcAffinityBook()
    store_regions = StoreRegionBook()
    supplier_orders = SupplierPoBook()
    goods_receipts = GoodsReceiptBook()
    transfers = DcTransferBook()
    region_transfers = RegionTransferBook()
    lots = LotBook()
    vendor_packs = VendorPackBook()
    order_rules = OrderRulesBook()
    allocations = AllocationBook()
    policy_book = AllocationPolicyBook()
    vmi_book = VmiBook()
    lifecycle_book = SkuLifecycleBook()
    clock = BusinessClock()
    outbox = EventOutbox()
    credit_service = SupplierCreditService(catalog=catalog, credit=credit)
    store_currencies = StoreCurrencyBook()
    fx_rates = FxRateBook()
    price_list = PriceListBook()
    pricing_service = PricingService(
        catalog=catalog,
        currencies=store_currencies,
        fx_rates=fx_rates,
        price_list=price_list,
        clock=clock,
    )
    po_service = PurchaseOrderService(
        catalog=catalog,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        freezes=freezes,
        affinity=store_affinity,
        regions=store_regions,
        rules=order_rules,
        lifecycle=lifecycle_book,
        clock=clock,
        outbox=outbox,
        pricing=pricing_service,
    )
    po_change_service = PurchaseOrderChangeService(
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        lots=lots,
        rules=order_rules,
        clock=clock,
        outbox=outbox,
    )
    reconciliation_service = ReconciliationService(
        catalog=catalog,
        ledger=ledger,
        freezes=freezes,
    )
    receiving_service = SupplierReceivingService(
        catalog=catalog,
        ledger=ledger,
        orders=supplier_orders,
        receipts=goods_receipts,
        packs=vendor_packs,
        rules=order_rules,
        lifecycle=lifecycle_book,
        clock=clock,
        outbox=outbox,
    )
    cross_dock_service = CrossDockService(
        catalog=catalog,
        ledger=ledger,
        credit=credit,
        supplier_orders=supplier_orders,
        receipts=goods_receipts,
        orders=purchase_orders,
        freezes=freezes,
        packs=vendor_packs,
        clock=clock,
        outbox=outbox,
    )
    dispatch_events = IdempotencyRegistry("Dispatch event")
    receipt_events = IdempotencyRegistry("Store receipt event")
    discrepancy_receipts = DiscrepancyReceiptBook()
    dispatch_service = WmsDispatchService(
        ledger=ledger,
        orders=purchase_orders,
        lots=lots,
        events=dispatch_events,
        clock=clock,
        outbox=outbox,
    )
    receipt_service = StoreReceiptService(
        ledger=ledger,
        orders=purchase_orders,
        lots=lots,
        events=receipt_events,
        clock=clock,
        outbox=outbox,
    )
    discrepancy_service = StoreDiscrepancyService(
        ledger=ledger,
        orders=purchase_orders,
        receipts=discrepancy_receipts,
        clock=clock,
        outbox=outbox,
    )
    rmas = RmaBook()
    rma_service = RmaService(
        catalog=catalog,
        ledger=ledger,
        freezes=freezes,
        credit=credit,
        rmas=rmas,
        clock=clock,
        outbox=outbox,
    )
    transfer_service = DcTransferService(
        catalog=catalog,
        ledger=ledger,
        freezes=freezes,
        transfers=transfers,
        clock=clock,
    )
    region_transfer_service = RegionTransferService(
        catalog=catalog,
        ledger=ledger,
        freezes=freezes,
        transfers=region_transfers,
        clock=clock,
    )
    fair_share_service = FairShareService(
        catalog=catalog,
        ledger=ledger,
        freezes=freezes,
        allocations=allocations,
        regions=store_regions,
        rules=order_rules,
        clock=clock,
        consumption=vmi_book,
    )
    lot_service = LotService(
        catalog=catalog,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        freezes=freezes,
        lots=lots,
        regions=store_regions,
        rules=order_rules,
        lifecycle=lifecycle_book,
        clock=clock,
        outbox=outbox,
        pricing=pricing_service,
    )
    lot_recall_service = LotRecallService(
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        lots=lots,
        rmas=rmas,
        clock=clock,
        outbox=outbox,
    )
    region_summary_service = RegionSummaryService(
        catalog=catalog,
        ledger=ledger,
        transfers=region_transfers,
    )
    atp_service = AtpService(
        ledger=ledger,
        supplier_orders=supplier_orders,
        purchase_orders=purchase_orders,
        transfers=transfers,
        lots=lots,
        clock=clock,
    )
    vmi_service = VmiService(
        catalog=catalog,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        freezes=freezes,
        packs=vendor_packs,
        rules=order_rules,
        clock=clock,
        book=vmi_book,
        outbox=outbox,
        pricing=pricing_service,
    )
    policy_service = AllocationPolicyService(book=policy_book)
    substitutable_atp_service = SubstitutableAtpService(
        ledger=ledger,
        freezes=freezes,
        lifecycle=lifecycle_book,
    )
    place_order_service = PlaceOrderService(
        catalog=catalog,
        packs=vendor_packs,
        purchase_orders=po_service,
        lots=lot_service,
        policies=policy_service,
    )
    expiry_service = ExpiryService(
        clock=clock,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        lots=lots,
        allocations=allocations,
        outbox=outbox,
    )
    cycle_count_book = CycleCountBook()
    cycle_count_service = CycleCountService(
        catalog=catalog,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        lots=lots,
        book=cycle_count_book,
        clock=clock,
        outbox=outbox,
    )
    bin_service = BinService(
        catalog=catalog,
        ledger=ledger,
        bins=bins,
        lots=lots,
    )
    replenishment_policies = ReplenishmentPolicyBook()
    supplier_lead_times = SupplierLeadTimeBook()
    replenishment_service = ReplenishmentService(
        catalog=catalog,
        ledger=ledger,
        policies=replenishment_policies,
        lead_times=supplier_lead_times,
        supplier_orders=supplier_orders,
        purchase_orders=purchase_orders,
        dc_transfers=transfers,
        region_transfers=region_transfers,
        freezes=freezes,
        lifecycle=lifecycle_book,
        rules=order_rules,
        packs=vendor_packs,
        pricing=pricing_service,
        clock=clock,
    )
    po_query_service = PurchaseOrderQueryService(purchase_orders)
    movement_query_service = MovementQueryService(ledger)
    ledger_export_service = LedgerExportService(ledger)
    system_stats_service = SystemStatsService(
        catalog=catalog,
        orders=purchase_orders,
        ledger=ledger,
        outbox=outbox,
    )
    inventory_summary_service = InventorySummaryService(
        catalog=catalog,
        ledger=ledger,
        lots=lots,
        region_transfers=region_transfers,
    )
    state_digest_service = StateDigestService(
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        outbox=outbox,
    )
    submitted_batches = SubmittedBatchBook()
    checkpoint_service = CheckpointService(
        state=StateSnapshotter(
            roots=(
                StateRoot(catalog, wiring=frozenset({"_entity_getters"})),
                StateRoot(ledger, wiring=frozenset({"_on_available_debit"})),
                *(
                    StateRoot(book)
                    for book in (
                        bins,
                        credit,
                        purchase_orders,
                        freezes,
                        store_affinity,
                        store_regions,
                        supplier_orders,
                        goods_receipts,
                        transfers,
                        region_transfers,
                        lots,
                        vendor_packs,
                        order_rules,
                        allocations,
                        policy_book,
                        vmi_book,
                        lifecycle_book,
                        clock,
                        outbox,
                        store_currencies,
                        fx_rates,
                        price_list,
                        dispatch_events,
                        receipt_events,
                        discrepancy_receipts,
                        rmas,
                        cycle_count_book,
                        replenishment_policies,
                        supplier_lead_times,
                        submitted_batches,
                    )
                ),
            )
        ),
        ledger=ledger,
        outbox=outbox,
    )
    registry: dict[str, Handler] = {
        "set_clock": lambda req: handlers.set_clock(clock, req),
        "get_clock": lambda req: handlers.get_clock(clock),
        "advance_clock": lambda req: handlers.advance_clock(expiry_service, req),
        "register_supplier": lambda req: handlers.register_supplier(catalog, req),
        "register_dc": lambda req: handlers.register_dc(catalog, req),
        "register_store": lambda req: handlers.register_store(catalog, req),
        "register_sku": lambda req: handlers.register_sku(catalog, req),
        "register_vendor_pack": lambda req: handlers.register_vendor_pack(
            vendor_packs, catalog, req
        ),
        "convert_uom": lambda req: handlers.convert_uom(catalog, vendor_packs, req),
        "get_entity": lambda req: handlers.get_entity(catalog, req),
        "stock_in": lambda req: handlers.stock_in(ledger, catalog, clock, req),
        "stock_out": lambda req: handlers.stock_out(ledger, catalog, clock, req),
        "get_balance": lambda req: handlers.get_balance(ledger, catalog, req),
        "export_ledger": lambda req: handlers.export_ledger(ledger, req),
        "get_movement_meta": lambda req: handlers.get_movement_meta(ledger, req),
        "get_balance_as_of": lambda req: handlers.get_balance_as_of(
            ledger, catalog, req
        ),
        "trace_movement": lambda req: handlers.trace_movement(ledger, req),
        "set_store_dc_affinity": lambda req: handlers.set_store_dc_affinity(
            store_affinity, catalog, req
        ),
        "set_store_region": lambda req: handlers.set_store_region(
            catalog, store_regions, req
        ),
        "set_sku_order_rules": lambda req: handlers.set_sku_order_rules(
            catalog, vendor_packs, order_rules, req
        ),
        "submit_po": lambda req: handlers.submit_po(
            catalog, vendor_packs, po_service, req
        ),
        "get_po": lambda req: handlers.get_po(po_service, req),
        "get_po_pricing": lambda req: handlers.get_po_pricing(po_service, req),
        "set_store_currency": lambda req: handlers.set_store_currency(
            pricing_service, req
        ),
        "set_fx_rate": lambda req: handlers.set_fx_rate(pricing_service, req),
        "register_price_list": lambda req: handlers.register_price_list(
            pricing_service, req
        ),
        "place_order": lambda req: handlers.place_order(
            place_order_service, req
        ),
        "set_allocation_policy": lambda req: handlers.set_allocation_policy(
            catalog, policy_service, req
        ),
        "get_allocation_policy": lambda req: handlers.get_allocation_policy(
            catalog, policy_service, req
        ),
        "set_supplier_credit": lambda req: handlers.set_supplier_credit(
            credit_service, req
        ),
        "get_supplier_credit": lambda req: handlers.get_supplier_credit(
            credit_service, req
        ),
        "cancel_po": lambda req: handlers.cancel_po(po_change_service, req),
        "amend_po": lambda req: handlers.amend_po(
            catalog, vendor_packs, po_change_service, req
        ),
        "create_supplier_po": lambda req: handlers.create_supplier_po(
            receiving_service, req
        ),
        "acknowledge_supplier_po": lambda req: handlers.acknowledge_supplier_po(
            receiving_service, req
        ),
        "receive_supplier_goods": lambda req: handlers.receive_supplier_goods(
            receiving_service, req
        ),
        "ingest_wms_dispatch": lambda req: handlers.ingest_wms_dispatch(
            dispatch_service, req
        ),
        "ingest_store_receipt": lambda req: handlers.ingest_store_receipt(
            receipt_service, req
        ),
        "record_store_discrepancy_receipt": lambda req: (
            handlers.record_store_discrepancy_receipt(discrepancy_service, req)
        ),
        "create_rma": lambda req: handlers.create_rma(rma_service, req),
        "dispose_rma": lambda req: handlers.dispose_rma(rma_service, req),
        "inject_balance_drift": lambda req: handlers.inject_balance_drift(
            ledger, catalog, req
        ),
        "reconcile_sku": lambda req: handlers.reconcile_sku(
            reconciliation_service, req
        ),
        "rebuild_projection": lambda req: handlers.rebuild_projection(
            reconciliation_service, req
        ),
        "initiate_dc_transfer": lambda req: handlers.initiate_dc_transfer(
            transfer_service, req
        ),
        "complete_dc_transfer": lambda req: handlers.complete_dc_transfer(
            transfer_service, req
        ),
        "get_transfer": lambda req: handlers.get_transfer(transfer_service, req),
        "initiate_region_transfer": lambda req: handlers.initiate_region_transfer(
            region_transfer_service, req
        ),
        "complete_region_transfer": lambda req: handlers.complete_region_transfer(
            region_transfer_service, req
        ),
        "get_region_summary": lambda req: handlers.get_region_summary(
            catalog, region_summary_service, req
        ),
        "allocate_fair_share": lambda req: handlers.allocate_fair_share(
            catalog, fair_share_service, req
        ),
        "release_allocation": lambda req: handlers.release_allocation(
            fair_share_service, req
        ),
        "receive_lot": lambda req: handlers.receive_lot(
            catalog, vendor_packs, lot_service, req
        ),
        "reserve_fefo_po": lambda req: handlers.reserve_fefo_po(
            catalog, lot_service, req
        ),
        "quarantine_expired_lots": lambda req: handlers.quarantine_expired_lots(
            catalog, lot_service, req
        ),
        "get_lot_trace": lambda req: handlers.get_lot_trace(
            lot_recall_service, req
        ),
        "recall_lot": lambda req: handlers.recall_lot(
            lot_recall_service, req
        ),
        "get_atp": lambda req: handlers.get_atp(catalog, atp_service, req),
        "receive_cross_dock": lambda req: handlers.receive_cross_dock(
            cross_dock_service, req
        ),
        "get_cross_dock_atp": lambda req: handlers.get_cross_dock_atp(
            catalog, atp_service, req
        ),
        "set_vmi_config": lambda req: handlers.set_vmi_config(vmi_service, req),
        "report_store_consumption": lambda req: (
            handlers.report_store_consumption(vmi_service, req)
        ),
        "vmi_replenish": lambda req: handlers.vmi_replenish(vmi_service, req),
        "submit_cycle_count": lambda req: handlers.submit_cycle_count(
            cycle_count_service, req
        ),
        "get_outbox": lambda req: handlers.get_outbox(outbox, req),
        "ack_outbox": lambda req: handlers.ack_outbox(outbox, req),
        "get_settlement": lambda req: handlers.get_settlement(
            catalog, outbox, req
        ),
        "discontinue_sku": lambda req: handlers.discontinue_sku(
            catalog, lifecycle_book, req
        ),
        "set_substitution": lambda req: handlers.set_substitution(
            catalog, lifecycle_book, req
        ),
        "get_substitutable_atp": lambda req: handlers.get_substitutable_atp(
            catalog, substitutable_atp_service, req
        ),
        "register_bin": lambda req: handlers.register_bin(bin_service, req),
        "put_away": lambda req: handlers.put_away(bin_service, req),
        "get_bin_balance": lambda req: handlers.get_bin_balance(
            bin_service, req
        ),
        "get_dc_bins_summary": lambda req: handlers.get_dc_bins_summary(
            bin_service, req
        ),
        "set_replenishment_policy": lambda req: handlers.set_replenishment_policy(
            replenishment_service, req
        ),
        "set_supplier_lead_time": lambda req: handlers.set_supplier_lead_time(
            replenishment_service, req
        ),
        "run_replenishment": lambda req: handlers.run_replenishment(
            replenishment_service, req
        ),
        "query_pos": lambda req: handlers.query_pos(po_query_service, req),
        "query_movements": lambda req: handlers.query_movements(
            movement_query_service, req
        ),
        "inventory_summary": lambda req: handlers.inventory_summary(
            catalog, inventory_summary_service, req
        ),
        "export_ledger_paged": lambda req: handlers.export_ledger_paged(
            ledger_export_service, req
        ),
        "get_system_stats": lambda req: handlers.get_system_stats(
            system_stats_service
        ),
        "get_state_digest": lambda req: handlers.get_state_digest(
            state_digest_service
        ),
        "create_checkpoint": lambda req: handlers.create_checkpoint(
            checkpoint_service, req
        ),
        "restore_checkpoint": lambda req: handlers.restore_checkpoint(
            checkpoint_service, req
        ),
    }
    authorizer = Authorizer(build_policies(purchase_orders, supplier_orders))
    facade = SystemFacade(registry, authorizer)
    batch_service = BatchService(
        book=submitted_batches, executor=facade.handle
    )
    facade.register(
        "submit_batch", lambda req: handlers.submit_batch(batch_service, req)
    )
    return facade
