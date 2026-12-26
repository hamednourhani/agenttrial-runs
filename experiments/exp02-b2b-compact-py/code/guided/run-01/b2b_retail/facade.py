from __future__ import annotations

from typing import Any, Mapping

from . import (
    affinity,
    allocation,
    atp,
    audit,
    authz,
    batch,
    bins,
    checkpoint,
    clock,
    credit,
    cross_dock,
    cycle_count,
    digest,
    dispatch,
    fx,
    inventory,
    lot_recall,
    lots,
    master_data,
    order_rules,
    ordering,
    outbox,
    po_lifecycle,
    policies,
    query,
    receiving,
    reconciliation,
    region_transfers,
    regions,
    replenishment,
    replenishment_planning,
    rma,
    sku_lifecycle,
    stats,
    store_receipts,
    transfers,
    vmi,
)
from .contract import ERROR_VALIDATION, DomainError, Handler, err, ok
from .dates import optional_iso_date
from .ledger import MovementScope, StockLedger
from .master_data import MasterData


class SystemFacade:
    """Single error boundary and operation dispatcher for one isolated system."""

    def __init__(self, handlers: Mapping[str, Handler], *, scope: MovementScope) -> None:
        self._handlers: dict[str, Handler] = dict(handlers)
        self._scope = scope

    def register(self, op: str, handler: Handler) -> None:
        """Register one more operation from the composition root (once per op)."""
        if op in self._handlers:
            raise ValueError(f"Operation '{op}' is already registered.")
        self._handlers[op] = handler

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return err(ERROR_VALIDATION, "Request must be a dict.")
        op = request.get("op")
        handler = self._handlers.get(op) if type(op) is str else None
        if handler is None:
            return err(ERROR_VALIDATION, f"Unknown op: {op!r}")
        try:
            occurred_at = optional_iso_date(request, "occurred_at")
            with self._scope.request(op=op, occurred_at=occurred_at):
                return ok(handler(request))
        except DomainError as exc:
            return err(exc.code, exc.message)
        except Exception as exc:
            # Defensive: `handle` must never raise, so any unexpected failure is
            # reported as the canonical validation rejection.
            return err(ERROR_VALIDATION, str(exc))


def create_system() -> SystemFacade:
    master = MasterData()
    business_clock = clock.BusinessClock()
    # The bins sub-ledger is the ledger's deduction listener, so it must exist
    # before the ledger that reports every `DC:<dc_id>:AVAILABLE` drain to it.
    bin_sub_ledger = bins.BinSubLedger()
    ledger = StockLedger(clock=business_clock, deduction_listener=bin_sub_ledger)
    # FX rates are resolved against the request's business date, which is exactly
    # what the ledger's ambient movement scope already resolves.
    currency_service = fx.CurrencyService(
        master_data=master, request_date=ledger.scope.occurred_at
    )
    freezes = reconciliation.FreezeRegistry()
    credit_registry = credit.CreditRegistry(master_data=master)
    affinity_registry = affinity.AffinityRegistry(master_data=master)
    region_policy = regions.RegionPolicy(master_data=master)
    order_rules_service = order_rules.OrderRules(master_data=master)
    event_outbox = outbox.EventOutbox()
    lifecycle_registry = sku_lifecycle.SkuLifecycleRegistry(master_data=master)
    lot_registry = lots.LotRegistry()
    inventory_service = inventory.InventoryService(master_data=master, ledger=ledger)
    reconciliation_service = reconciliation.ReconciliationService(
        master_data=master, ledger=ledger, freezes=freezes
    )
    replenishment_service = replenishment.ReplenishmentService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        affinity=affinity_registry,
        order_rules=order_rules_service,
        clock=business_clock,
        credit=credit_registry,
        outbox=event_outbox,
        regions=region_policy,
        lifecycle=lifecycle_registry,
        currency=currency_service,
    )
    receiving_service = receiving.ReceivingService(
        master_data=master,
        ledger=ledger,
        order_rules=order_rules_service,
        outbox=event_outbox,
        lifecycle=lifecycle_registry,
    )
    dispatch_service = dispatch.DispatchService(
        replenishment=replenishment_service,
        ledger=ledger,
        outbox=event_outbox,
        lots=lot_registry,
    )
    cross_dock_service = cross_dock.CrossDockService(
        ledger=ledger,
        freezes=freezes,
        receiving=receiving_service,
        replenishment=replenishment_service,
        credit=credit_registry,
        outbox=event_outbox,
    )
    store_receipt_service = store_receipts.StoreReceiptService(
        replenishment=replenishment_service,
        ledger=ledger,
        outbox=event_outbox,
        lots=lot_registry,
    )
    rma_service = rma.RmaService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        credit=credit_registry,
        outbox=event_outbox,
    )
    transfer_service = transfers.TransferService(
        master_data=master, ledger=ledger, freezes=freezes
    )
    region_transfer_service = region_transfers.RegionTransferService(
        master_data=master, ledger=ledger, freezes=freezes
    )
    vmi_service = vmi.VmiService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        order_rules=order_rules_service,
        replenishment=replenishment_service,
        clock=business_clock,
        credit=credit_registry,
        currency=currency_service,
    )
    allocation_service = allocation.FairShareService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        order_rules=order_rules_service,
        clock=business_clock,
        regions=region_policy,
        consumption=vmi_service.trailing_consumption_each,
    )
    lot_service = lots.LotService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        replenishment=replenishment_service,
        lots=lot_registry,
        order_rules=order_rules_service,
        clock=business_clock,
        credit=credit_registry,
        regions=region_policy,
        lifecycle=lifecycle_registry,
        currency=currency_service,
    )
    lot_recall_service = lot_recall.LotRecallService(
        lots=lot_registry,
        ledger=ledger,
        replenishment=replenishment_service,
        credit=credit_registry,
        rma=rma_service,
        outbox=event_outbox,
        clock=business_clock,
    )
    bin_service = bins.BinService(
        master_data=master,
        ledger=ledger,
        bins=bin_sub_ledger,
        lots=lot_registry,
    )
    substitution_service = sku_lifecycle.SkuSubstitutionService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        lifecycle=lifecycle_registry,
    )
    atp_service = atp.AtpService(
        master_data=master,
        ledger=ledger,
        lots=lot_registry,
        receiving=receiving_service,
        replenishment=replenishment_service,
        transfers=transfer_service,
        clock=business_clock,
    )
    lifecycle_service = po_lifecycle.PoLifecycleService(
        replenishment=replenishment_service,
        ledger=ledger,
        lots=lot_registry,
        master_data=master,
        order_rules=order_rules_service,
        allocations=allocation_service,
        credit=credit_registry,
        outbox=event_outbox,
    )
    clock_service = clock.ClockService(
        clock=business_clock, expiry=lifecycle_service
    )
    cycle_count_service = cycle_count.CycleCountService(
        master_data=master,
        ledger=ledger,
        lots=lot_registry,
        replenishment=replenishment_service,
        credit=credit_registry,
        outbox=event_outbox,
    )
    policy_registry = policies.AllocationPolicyRegistry(master_data=master)
    planning_service = replenishment_planning.ReplenishmentPlanningService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        receiving=receiving_service,
        replenishment=replenishment_service,
        transfers=transfer_service,
        region_transfers=region_transfer_service,
        order_rules=order_rules_service,
        lifecycle=lifecycle_registry,
        currency=currency_service,
        clock=business_clock,
    )
    ordering_service = ordering.OrderingService(
        policies=policy_registry,
        replenishment=replenishment_service,
        lots=lot_service,
    )
    authorizer = authz.Authorizer(
        po_store_id=lambda po_id: replenishment_service.require_order(po_id).store_id,
        spo_supplier_id=lambda spo_id: receiving_service.require_order(spo_id).supplier_id,
    )

    outbox_service = outbox.OutboxService(outbox=event_outbox, master_data=master)
    audit_service = audit.AuditService(ledger=ledger, master_data=master)
    query_service = query.QueryService(
        master_data=master,
        replenishment=replenishment_service,
        ledger=ledger,
        lots=lot_registry,
        transfers=region_transfer_service,
    )
    stats_service = stats.StatsService(
        master_data=master,
        replenishment=replenishment_service,
        ledger=ledger,
        outbox=event_outbox,
    )
    # Checkpoints capture every stateful component of this system; the one
    # stateful service created after the facade (`submit_batch`) is registered
    # right after it exists, so no state stays outside a snapshot.
    checkpoint_service = checkpoint.CheckpointService(
        ledger=ledger, outbox=event_outbox
    )
    checkpoint_service.register_all(
        {
            "master_data": master,
            "clock": business_clock,
            "bins": bin_sub_ledger,
            "ledger": ledger,
            "currency": currency_service,
            "freezes": freezes,
            "credit": credit_registry,
            "affinity": affinity_registry,
            "order_rules": order_rules_service,
            "outbox": event_outbox,
            "sku_lifecycle": lifecycle_registry,
            "lots": lot_registry,
            "replenishment": replenishment_service,
            "receiving": receiving_service,
            "cross_dock": cross_dock_service,
            "dispatch": dispatch_service,
            "store_receipts": store_receipt_service,
            "rma": rma_service,
            "transfers": transfer_service,
            "region_transfers": region_transfer_service,
            "vmi": vmi_service,
            "allocation": allocation_service,
            "cycle_count": cycle_count_service,
            "allocation_policies": policy_registry,
            "replenishment_planning": planning_service,
        }
    )
    digest_service = digest.DigestService(
        ledger=ledger,
        credit=credit_registry,
        replenishment=replenishment_service,
        outbox=event_outbox,
    )

    handlers: dict[str, Handler] = {}
    for group in (
        master_data.handlers(master),
        fx.handlers(currency_service),
        credit.handlers(credit_registry),
        order_rules.handlers(order_rules_service),
        inventory.handlers(inventory_service),
        reconciliation.handlers(reconciliation_service),
        affinity.handlers(affinity_registry),
        regions.handlers(region_policy),
        region_transfers.handlers(region_transfer_service),
        replenishment.handlers(replenishment_service),
        policies.handlers(policy_registry),
        ordering.handlers(ordering_service),
        receiving.handlers(receiving_service),
        cross_dock.handlers(cross_dock_service),
        dispatch.handlers(dispatch_service),
        store_receipts.handlers(store_receipt_service),
        rma.handlers(rma_service),
        transfers.handlers(transfer_service),
        allocation.handlers(allocation_service),
        lots.handlers(lot_service),
        lot_recall.handlers(lot_recall_service),
        atp.handlers(atp_service),
        po_lifecycle.handlers(lifecycle_service),
        cycle_count.handlers(cycle_count_service),
        clock.handlers(clock_service),
        vmi.handlers(vmi_service),
        replenishment_planning.handlers(planning_service),
        outbox.handlers(outbox_service),
        audit.handlers(audit_service),
        query.handlers(query_service),
        stats.handlers(stats_service),
        checkpoint.handlers(checkpoint_service),
        digest.handlers(digest_service),
        sku_lifecycle.handlers(lifecycle_registry, substitution_service),
        bins.handlers(bin_service),
    ):
        handlers.update(group)
    facade = SystemFacade(_guarded_handlers(authorizer, handlers), scope=ledger.scope)
    # `submit_batch` replays inner requests through the facade itself, so it is
    # registered once the single error boundary exists.
    batch_service = batch.BatchService(dispatch=facade.handle)
    for op, handler in batch.handlers(batch_service).items():
        facade.register(op, authorizer.guard(op, handler))
    # `batch_id` history is observable state, so checkpoints must capture it too.
    checkpoint_service.register("batch", batch_service)
    return facade


def _guarded_handlers(
    authorizer: authz.Authorizer, handlers: Mapping[str, Handler]
) -> dict[str, Handler]:
    """Wrap every handler with its actor permission rule, once, at wiring time."""
    return {op: authorizer.guard(op, handler) for op, handler in handlers.items()}
