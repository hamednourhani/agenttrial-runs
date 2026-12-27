from __future__ import annotations

from typing import Any, Mapping

from . import (
    affinity,
    allocation,
    atp,
    audit,
    authz,
    batch,
    clock,
    credit,
    cross_dock,
    cycle_count,
    dispatch,
    inventory,
    lots,
    master_data,
    order_rules,
    ordering,
    outbox,
    po_lifecycle,
    policies,
    pricing,
    recall,
    receiving,
    reconciliation,
    region_transfers,
    regions,
    replenishment,
    rma,
    sku_lifecycle,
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
    ledger = StockLedger(clock=business_clock)
    freezes = reconciliation.FreezeRegistry()
    credit_registry = credit.CreditRegistry(master_data=master)
    affinity_registry = affinity.AffinityRegistry(master_data=master)
    region_policy = regions.RegionPolicy(master_data=master)
    order_rules_service = order_rules.OrderRules(master_data=master)
    event_outbox = outbox.EventOutbox()
    lifecycle_registry = sku_lifecycle.SkuLifecycleRegistry(master_data=master)
    pricing_service = pricing.PricingService(
        scope=ledger.scope,
        currencies=pricing.StoreCurrencies(master_data=master),
        fx=pricing.FxRegistry(),
        price_lists=pricing.PriceListRegistry(master_data=master),
    )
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
        pricing=pricing_service,
    )
    receiving_service = receiving.ReceivingService(
        master_data=master,
        ledger=ledger,
        order_rules=order_rules_service,
        outbox=event_outbox,
        lifecycle=lifecycle_registry,
    )
    lot_registry = lots.LotRegistry()
    dispatch_service = dispatch.DispatchService(
        replenishment=replenishment_service,
        ledger=ledger,
        lots=lot_registry,
        outbox=event_outbox,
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
        lots=lot_registry,
        outbox=event_outbox,
    )
    rma_service = rma.RmaService(
        master_data=master,
        ledger=ledger,
        freezes=freezes,
        credit=credit_registry,
        outbox=event_outbox,
    )
    recall_service = recall.RecallService(
        ledger=ledger,
        lots=lot_registry,
        replenishment=replenishment_service,
        credit=credit_registry,
        rma=rma_service,
        outbox=event_outbox,
        clock=business_clock,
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

    handlers: dict[str, Handler] = {}
    for group in (
        master_data.handlers(master),
        credit.handlers(credit_registry),
        order_rules.handlers(order_rules_service),
        pricing.handlers(pricing_service),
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
        recall.handlers(recall_service),
        atp.handlers(atp_service),
        po_lifecycle.handlers(lifecycle_service),
        cycle_count.handlers(cycle_count_service),
        clock.handlers(clock_service),
        vmi.handlers(vmi_service),
        outbox.handlers(outbox_service),
        audit.handlers(audit_service),
        sku_lifecycle.handlers(lifecycle_registry, substitution_service),
    ):
        handlers.update(group)
    facade = SystemFacade(_guarded_handlers(authorizer, handlers), scope=ledger.scope)
    # `submit_batch` replays inner requests through the facade itself, so it is
    # registered once the single error boundary exists.
    batch_service = batch.BatchService(dispatch=facade.handle)
    for op, handler in batch.handlers(batch_service).items():
        facade.register(op, authorizer.guard(op, handler))
    return facade


def _guarded_handlers(
    authorizer: authz.Authorizer, handlers: Mapping[str, Handler]
) -> dict[str, Handler]:
    """Wrap every handler with its actor permission rule, once, at wiring time."""
    return {op: authorizer.guard(op, handler) for op, handler in handlers.items()}
