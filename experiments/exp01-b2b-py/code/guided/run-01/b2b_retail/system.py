"""Composition root: builds a fresh, fully isolated system per call."""

from __future__ import annotations

from b2b_retail.affinity import AffinityService
from b2b_retail.allocation import FairShareService
from b2b_retail.atp import AtpService
from b2b_retail.auth import Authorizer
from b2b_retail.batch import BatchBook, BatchDispatcher, BatchService
from b2b_retail.bins import BinBook, BinService
from b2b_retail.checkpoints import CheckpointService, CheckpointStore
from b2b_retail.clock import BusinessClock, ClockService
from b2b_retail.credit import CreditBook, CreditService
from b2b_retail.cross_dock import CrossDockBook, CrossDockService
from b2b_retail.currency import (
    CurrencyService,
    FxRateBook,
    PriceListBook,
    StoreCurrencyBook,
)
from b2b_retail.cycle_counts import CycleCountBook, CycleCountService
from b2b_retail.discrepancies import (
    DiscrepancyReceiptBook,
    DiscrepancyReceiptService,
)
from b2b_retail.dispatch import (
    DispatchEventBook,
    DispatchService,
    StoreReceiptBook,
    StoreReceiptService,
)
from b2b_retail.digest import StateDigestService
from b2b_retail.expiry import ReservationExpiry
from b2b_retail.facade import SystemFacade
from b2b_retail.handlers import build_handlers
from b2b_retail.inbound import GoodsReceiptBook, InboundService, SupplierPoBook
from b2b_retail.ledger import StockLedger
from b2b_retail.lifecycle import (
    LifecycleService,
    SkuLifecycleBook,
    SubstitutionBook,
)
from b2b_retail.lots import LotBook, LotService
from b2b_retail.master_data import MasterData
from b2b_retail.order_rules import OrderRuleBook, OrderRulesService
from b2b_retail.outbox import EventOutbox, OutboxService
from b2b_retail.po_changes import PoChangeService
from b2b_retail.policies import AllocationPolicyBook
from b2b_retail.queries import QueryService
from b2b_retail.reconciliation import FreezeRegistry, ReconciliationService
from b2b_retail.region_summary import RegionSummaryService
from b2b_retail.region_transfers import RegionTransferBook, RegionTransferService
from b2b_retail.regions import RegionService, StoreRegionBook
from b2b_retail.replenishment import PurchaseOrderBook, ReplenishmentService
from b2b_retail.replenishment_planning import (
    ReplenishmentPlanningService,
    ReplenishmentPolicyBook,
    SupplierLeadTimeBook,
)
from b2b_retail.rma import RmaBook, RmaService
from b2b_retail.stats import SystemStatsService
from b2b_retail.transfers import DcTransferBook, DcTransferService
from b2b_retail.vendor_packs import VendorPackService
from b2b_retail.vmi import ConsumptionBook, VmiConfigBook, VmiService


def create_system() -> SystemFacade:
    """Return a new system instance with empty master data and an empty ledger."""
    master_data = MasterData()
    # One bin book owns every registered bin and the stock parked in it; it is
    # the ledger's available-stock consumer, so every deduction from
    # `DC:<dc>:AVAILABLE` draws the named bins down before the unassigned pool.
    bin_book = BinBook()
    ledger = StockLedger(available_consumer=bin_book)
    purchase_orders = PurchaseOrderBook()
    supplier_orders = SupplierPoBook()
    goods_receipts = GoodsReceiptBook()
    transfers_book = DcTransferBook()
    lot_book = LotBook()
    rma_book = RmaBook()
    freezes = FreezeRegistry()
    credit = CreditBook()
    # One currency service owns every store's order currency, every FX rate and
    # every price list entry, shared by every pricing path and the credit book
    # that holds its amounts in the base currency.
    fx_rates = FxRateBook()
    store_currencies = StoreCurrencyBook()
    price_list = PriceListBook()
    currency = CurrencyService(
        master_data=master_data,
        rates=fx_rates,
        store_currencies=store_currencies,
        prices=price_list,
    )
    # One outbox owns every published event and the acknowledged cursor; every
    # service that owns a state- or money-changing transition appends to it.
    event_outbox = EventOutbox()
    # One credit book owns every `(store, supplier)` bucket and its limit
    # overrides, shared by every reservation, refund and credit-policy query.
    credit_service = CreditService(master_data=master_data, credit=credit)
    # One business clock owns "today" for every time-aware rule: TTL resolution
    # and the default `as_of_date` of date-bound operations.
    clock = BusinessClock()
    # One consumption book owns reported store consumption, shared by the VMI
    # cap and the consumption-weighted fair-share policy that weighs by it.
    consumption = ConsumptionBook()
    # One policy book owns the global allocation policy and the per-DC overrides
    # that `place_order` dispatches on.
    allocation_policies = AllocationPolicyBook(master_data)
    affinity = AffinityService(master_data)
    # One region book owns every store's regional assignment, shared by every
    # operation that has to keep a store's demand inside its own region.
    store_regions = StoreRegionBook()
    regions = RegionService(master_data=master_data, regions=store_regions)
    # One pack service owns every vendor-specific pack size and the resolution
    # rule, shared by every operation that converts a quantity to EACH.
    vendor_packs = VendorPackService(master_data)
    # One order-rules service owns every per-SKU multiple and per-supplier MOQ,
    # shared by every path that has to honour them.
    order_rule_book = OrderRuleBook()
    order_rules = OrderRulesService(
        master_data=master_data,
        vendor_packs=vendor_packs,
        rules=order_rule_book,
    )
    # One lifecycle service owns which SKUs are discontinued, each SKU's
    # substitute priority list and the substitution rule built on both, shared
    # by every operation that must refuse (or substitute) a retired SKU.
    sku_lifecycle = SkuLifecycleBook()
    substitutions = SubstitutionBook()
    lifecycle = LifecycleService(
        master_data=master_data,
        ledger=ledger,
        freezes=freezes,
        status=sku_lifecycle,
        substitutions=substitutions,
        order_rules=order_rules,
    )
    replenishment = ReplenishmentService(
        master_data=master_data,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        freezes=freezes,
        affinity=affinity,
        vendor_packs=vendor_packs,
        order_rules=order_rules,
        clock=clock,
        outbox=event_outbox,
        regions=store_regions,
        lifecycle=lifecycle,
        currency=currency,
    )
    inbound = InboundService(
        master_data=master_data,
        ledger=ledger,
        supplier_orders=supplier_orders,
        receipts=goods_receipts,
        vendor_packs=vendor_packs,
        order_rules=order_rules,
        outbox=event_outbox,
        lifecycle=lifecycle,
    )
    dispatch_events = DispatchEventBook()
    store_receipts_book = StoreReceiptBook()
    dispatch = DispatchService(
        ledger=ledger,
        orders=purchase_orders,
        events=dispatch_events,
        receipts=store_receipts_book,
        outbox=event_outbox,
        lots=lot_book,
    )
    store_receipts = StoreReceiptService(
        ledger=ledger,
        orders=purchase_orders,
        events=dispatch_events,
        receipts=store_receipts_book,
        outbox=event_outbox,
        lots=lot_book,
    )
    reconciliation = ReconciliationService(
        master_data=master_data,
        ledger=ledger,
        freezes=freezes,
    )
    transfers = DcTransferService(
        master_data=master_data,
        ledger=ledger,
        freezes=freezes,
        transfers=transfers_book,
    )
    # Inter-region transfers keep their own book and per-pair transit bucket, so
    # a region summary can total each region's outbound and inbound stock.
    region_transfer_book = RegionTransferBook()
    region_transfers = RegionTransferService(
        master_data=master_data,
        ledger=ledger,
        freezes=freezes,
        transfers=region_transfer_book,
    )
    # Automated replenishment planning reads the very ledger, supplier PO,
    # transfer and freeze state their owners write, so a run can never disagree
    # with what the DC actually holds on order, in transit or staged.
    replenishment_policies = ReplenishmentPolicyBook()
    supplier_lead_times = SupplierLeadTimeBook()
    replenishment_planning = ReplenishmentPlanningService(
        master_data=master_data,
        ledger=ledger,
        policies=replenishment_policies,
        lead_times=supplier_lead_times,
        supplier_orders=supplier_orders,
        purchase_orders=purchase_orders,
        transfers=transfers_book,
        region_transfers=region_transfer_book,
        vendor_packs=vendor_packs,
        order_rules=order_rules,
        currency=currency,
        lifecycle=lifecycle,
        freezes=freezes,
        clock=clock,
    )
    fair_share = FairShareService(
        master_data=master_data,
        ledger=ledger,
        freezes=freezes,
        order_rules=order_rules,
        clock=clock,
        regions=store_regions,
        consumption=consumption,
    )
    lots = LotService(
        master_data=master_data,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        freezes=freezes,
        lots=lot_book,
        vendor_packs=vendor_packs,
        order_rules=order_rules,
        clock=clock,
        outbox=event_outbox,
        regions=store_regions,
        lifecycle=lifecycle,
        rmas=rma_book,
        currency=currency,
    )
    # One bin service owns the bin registry and the sub-ledger split of DC
    # available stock, over the very ledger and lot book their owners write.
    bins = BinService(
        master_data=master_data,
        ledger=ledger,
        lots=lot_book,
        book=bin_book,
    )
    # Cancellation, expiry and amendment share the PO book, ledger, credit and
    # lot book, so they release exactly the state the reserving services wrote.
    po_changes = PoChangeService(
        master_data=master_data,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        lots=lot_book,
        vendor_packs=vendor_packs,
        order_rules=order_rules,
        outbox=event_outbox,
    )
    # A cycle count corrects exactly the stock, lots and reservations those
    # services wrote, so it shares the same ledger, credit book, PO book and
    # lot book and keeps its own count-id book.
    cycle_count_book = CycleCountBook()
    cycle_counts = CycleCountService(
        master_data=master_data,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        lots=lot_book,
        counts=cycle_count_book,
        outbox=event_outbox,
    )
    # The ATP query only reads the books below, so it shares the very instances
    # the owning services write to and never duplicates their state.
    atp = AtpService(
        master_data=master_data,
        ledger=ledger,
        purchase_orders=purchase_orders,
        supplier_orders=supplier_orders,
        transfers=transfers_book,
        lots=lot_book,
        clock=clock,
        lifecycle=lifecycle,
    )
    discrepancy_book = DiscrepancyReceiptBook()
    discrepancies = DiscrepancyReceiptService(
        ledger=ledger,
        orders=purchase_orders,
        receipts=discrepancy_book,
        outbox=event_outbox,
    )
    rma = RmaService(
        master_data=master_data,
        ledger=ledger,
        credit=credit,
        freezes=freezes,
        rmas=rma_book,
        outbox=event_outbox,
    )
    # Cross-docking shares the inbound supplier POs and GRN book (one GRN
    # namespace), the store PO book, the credit book and the freeze registry, so
    # every rule reads the very state the owning services write.
    cross_dock_book = CrossDockBook()
    cross_dock = CrossDockService(
        master_data=master_data,
        ledger=ledger,
        supplier_orders=supplier_orders,
        receipts=goods_receipts,
        purchase_orders=purchase_orders,
        credit=credit,
        freezes=freezes,
        vendor_packs=vendor_packs,
        partials=cross_dock_book,
        outbox=event_outbox,
    )
    # Advancing the clock expires due reservations through the very services
    # that own them, so expiry releases exactly what a cancellation would.
    expiry = ReservationExpiry(
        orders=purchase_orders,
        po_changes=po_changes,
        allocations=fair_share,
    )
    clock_service = ClockService(clock=clock, expiry=expiry)
    # VMI replenishment reserves and charges exactly like a store PO, so it
    # shares the PO book, ledger, credit book, freezes and order rules.
    vmi_configs = VmiConfigBook()
    vmi = VmiService(
        master_data=master_data,
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        freezes=freezes,
        vendor_packs=vendor_packs,
        order_rules=order_rules,
        clock=clock,
        configs=vmi_configs,
        consumption=consumption,
        outbox=event_outbox,
    )
    # One authorizer owns the actor-permission table and reads the store of a PO
    # and the supplier of a supplier PO from the books that own them.
    # The region summary is a pure read over the ledger and the region transfer
    # book, so it shares the very instances their owners write to.
    region_summary = RegionSummaryService(
        master_data=master_data,
        ledger=ledger,
        region_transfers=region_transfer_book,
    )
    # The query surface only reads the books their owners write — the PO book,
    # the ledger, the lot book, the region transfer book and master data — so it
    # shares the very instances and holds no state of its own.
    queries = QueryService(
        master_data=master_data,
        ledger=ledger,
        orders=purchase_orders,
        lots=lot_book,
        region_transfers=region_transfer_book,
    )
    authorizer = Authorizer(
        orders=purchase_orders,
        supplier_orders=supplier_orders,
    )
    # The outbox reads are served by the service that owns the event log, and
    # the store-existence rule reuses the master-data registry.
    outbox = OutboxService(master_data=master_data, outbox=event_outbox)
    # The stats read only counts what each owning book already holds, so it
    # shares the very registry, PO book, ledger and outbox wired above.
    stats = SystemStatsService(
        master_data=master_data,
        orders=purchase_orders,
        ledger=ledger,
        outbox=event_outbox,
    )
    # The state digest reads only the books that own each figure (the ledger's
    # balances and movement count, the credit book's usage buckets, the PO
    # book's statuses and the outbox's event count), so it holds no state.
    digest = StateDigestService(
        ledger=ledger,
        credit=credit,
        orders=purchase_orders,
        outbox=event_outbox,
    )
    # A batch replays its inner requests through this very facade boundary, so
    # the dispatcher is bound to `facade.handle` once the facade exists.
    batch_dispatcher = BatchDispatcher()
    batch_book = BatchBook()
    batch = BatchService(book=batch_book, dispatch=batch_dispatcher)
    # One checkpoint store owns every saved full-state snapshot; the owners it
    # captures are the very books, registries, ledger, clock and state-carrying
    # services wired above, so a restore reinstates exactly the state every
    # service reads and never duplicates it.
    checkpoints = CheckpointService(
        store=CheckpointStore(
            owners=(
                master_data,
                bin_book,
                ledger,
                purchase_orders,
                supplier_orders,
                goods_receipts,
                transfers_book,
                lot_book,
                rma_book,
                freezes,
                credit,
                store_currencies,
                fx_rates,
                price_list,
                currency,
                event_outbox,
                clock,
                consumption,
                allocation_policies,
                affinity,
                store_regions,
                vendor_packs,
                order_rule_book,
                order_rules,
                sku_lifecycle,
                substitutions,
                dispatch_events,
                store_receipts_book,
                region_transfer_book,
                replenishment_policies,
                supplier_lead_times,
                fair_share,
                cycle_count_book,
                discrepancy_book,
                cross_dock_book,
                vmi_configs,
                batch_book,
            )
        ),
        ledger=ledger,
        outbox=event_outbox,
    )
    facade = SystemFacade(
        build_handlers(
            master_data=master_data,
            ledger=ledger,
            replenishment=replenishment,
            replenishment_planning=replenishment_planning,
            inbound=inbound,
            dispatch=dispatch,
            store_receipts=store_receipts,
            reconciliation=reconciliation,
            affinity=affinity,
            bins=bins,
            transfers=transfers,
            regions=regions,
            region_transfers=region_transfers,
            region_summary=region_summary,
            fair_share=fair_share,
            lots=lots,
            atp=atp,
            discrepancies=discrepancies,
            rma=rma,
            cross_dock=cross_dock,
            vendor_packs=vendor_packs,
            order_rules=order_rules,
            po_changes=po_changes,
            clock=clock_service,
            vmi=vmi,
            credit_service=credit_service,
            outbox=outbox,
            cycle_counts=cycle_counts,
            batch=batch,
            lifecycle=lifecycle,
            policies=allocation_policies,
            currency=currency,
            authorizer=authorizer,
            queries=queries,
            checkpoints=checkpoints,
            stats=stats,
            digest=digest,
        )
    )
    batch_dispatcher.bind(facade.handle)
    return facade
